"""Read native automation channel envelopes and rewrite bounded copies of bound clips."""

from __future__ import annotations

import hashlib
import itertools
import math
import struct
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .arrangement import ProjectFile, _clip, _playlists, _varint, publish_copy

ROW = struct.Struct("<ddfI")
Curve = Literal["linear", "exponential", "s", "step", "pulse", "periodic"]


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    position: float = Field(ge=0, le=1, description="Fraction of original envelope span")
    value: float = Field(ge=0, le=1)
    tension: float = Field(default=0, ge=-1, le=1)
    mode: Literal["single", "hold"] = "single"


class EnvelopeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel_id: int = Field(ge=0, le=65535)
    points: list[Point] = Field(min_length=2, max_length=8192)

    @model_validator(mode="after")
    def validate_span(self):
        xs = [p.position for p in self.points]
        if xs[0] != 0 or xs[-1] != 1 or any(x >= y for x, y in itertools.pairwise(xs)):
            raise ValueError("Positions must increase strictly from 0 to 1")
        return self


def generate_curve(
    shape: Curve, start_value: float, end_value: float, count: int = 33, cycles: int = 1
) -> list[dict]:
    """Generate editable control points. Pulse/periodic use the two values as extrema."""
    if shape not in ("linear", "exponential", "s", "step", "pulse", "periodic"):
        raise ValueError("Unknown shape")
    if not 2 <= count <= 8192 or not 1 <= cycles <= 1024:
        raise ValueError("Invalid resolution or cycles")
    if shape in ("periodic", "pulse") and count < cycles * 4 + 1:
        raise ValueError("Use at least four intervals per cycle")
    if not 0 <= start_value <= 1 or not 0 <= end_value <= 1:
        raise ValueError("Curve values must be in [0,1]")
    points = []
    for i in range(count):
        x = i / (count - 1)
        if shape == "s":
            y = x * x * (3 - 2 * x)
        elif shape == "exponential":
            y = math.expm1(4 * x) / math.expm1(4)
        elif shape == "pulse":
            y = float(int(2 * x * cycles) % 2)
        elif shape == "periodic":
            y = (1 - math.cos(2 * math.pi * x * cycles)) / 2
        else:
            y = x
        points.append(
            Point(
                position=x,
                value=start_value + (end_value - start_value) * y,
                mode="hold" if shape in ("step", "pulse") else "single",
            ).model_dump()
        )
    return points


def _envelopes(project):
    channel = kind = None
    name = ""
    for index, e in enumerate(project.events):
        if e.key == 64:
            channel = int.from_bytes(e.data, "little")
            kind, name = None, ""
        elif e.key == 21:
            kind = e.data[0]
        elif e.key == 203:
            name = e.data.decode("utf-16-le", errors="replace").rstrip("\0")
        elif e.key == 234:
            if kind != 5 or channel is None or len(e.data) < 21:
                raise ValueError("Unsupported automation channel header")
            count = struct.unpack_from("<I", e.data, 17)[0]
            end = 21 + count * ROW.size
            if end > len(e.data) or count > 131072:
                raise ValueError("Invalid automation point count")
            points = []
            position = 0.0
            for dx, value, tension, flags in ROW.iter_unpack(e.data[21:end]):
                if not all(math.isfinite(v) for v in (dx, value, tension)) or dx < 0:
                    raise ValueError("Invalid saved curve")
                position += dx
                points.append(
                    {
                        "native_position": position,
                        "value": value,
                        "tension": tension,
                        "mode_code": flags & 65535,
                    }
                )
            for p in points:
                p["position"] = p["native_position"] / position if position else 0.0
            yield (
                {"channel_id": channel, "name": name, "points": points, "native_span": position},
                index,
                end,
            )


def _links(project):
    links = []
    channels = {e["channel_id"] for e, _, _ in _envelopes(project)}
    for i, e in enumerate(project.events):
        if e.key != 227 or len(e.data) not in (20, 21) or e.data[:2] != b"\0\0":
            continue
        owner = struct.unpack_from("<I", e.data, 2)[0]
        if owner in channels:
            address = struct.unpack_from("<I", e.data, 8)[0]
            links.append(
                ({"link_index": len(links), "channel_id": owner, "target_address": address}, i)
            )
    return links


def inspect_automation(source: Path) -> dict:
    project = ProjectFile.read(source)
    return {
        "source": "saved_flp",
        "sha256": project.digest,
        "version": project.version,
        "ppq": project.ppq,
        "target_links": [link for link, _ in _links(project)],
        "clips": [e for e, _, _ in _envelopes(project)],
    }


def _point_payload(original, end, points, span):
    body = bytearray(original[:17] + struct.pack("<I", len(points)))
    previous = 0
    for i, p in enumerate(points):
        position = p.position * span
        sign = 255 if p.tension < 0 else 1 if p.tension > 0 else 2
        mode = (2 if p.mode == "hold" else 0) | ((sign if i else 0) << 24)
        body.extend(ROW.pack(position - previous, p.value, p.tension, mode))
        previous = position
    return bytes(body) + original[end:]


def rewrite_automation(
    source: Path,
    destination: Path,
    expected_sha256: str,
    edits: list[EnvelopeEdit],
    dry_run: bool = True,
) -> dict:
    """Replace point arrays together, retaining envelope span, placement and target link events."""
    project = ProjectFile.read(source)
    if project.digest != expected_sha256 or not 1 <= len(edits) <= 128:
        raise ValueError("Stale project snapshot or invalid batch length")
    clips = {}
    for envelope, index, end in _envelopes(project):
        cid = envelope["channel_id"]
        if cid in clips:
            raise ValueError("Ambiguous automation channel")
        clips[cid] = envelope, index, end
    replacements, requested = {}, {}
    for raw in edits:
        edit = EnvelopeEdit.model_validate(raw)
        if edit.channel_id not in clips or edit.channel_id in requested:
            raise ValueError("Unknown or repeated automation channel ID")
        clip, index, end = clips[edit.channel_id]
        span = clip["native_span"]
        if not span or clip["points"][0]["native_position"] != 0:
            raise ValueError("This envelope has no supported time span")
        original = project.events[index].data
        replacements[index] = _point_payload(original, end, edit.points, span)
        requested[edit.channel_id] = edit.points
    output = project.rewrite(replacements)
    verified = []
    for saved, _, _ in _envelopes(ProjectFile(output)):
        cid = saved["channel_id"]
        if cid not in requested:
            continue
        expected = requested[cid]
        if len(expected) != len(saved["points"]) or any(
            abs(a.position - b["position"]) > 1e-9
            or a.value != b["value"]
            or abs(a.tension - b["tension"]) > 1e-6
            or (2 if a.mode == "hold" else 0) != b["mode_code"]
            for a, b in zip(expected, saved["points"])
        ):
            raise ValueError("Automation point readback mismatch")
        verified.append(cid)
    if set(verified) != requested.keys():
        raise ValueError("Missing automation channels after serialization")
    if not dry_run:
        publish_copy(source, destination, output, project.digest)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "edited_channels": verified,
        "sha256": hashlib.sha256(output).hexdigest(),
        "output": None if dry_run else str(destination),
        "verification": "FLP point-array readback",
        "host_reopened": False,
    }


def _move_link(project, link_index, new_channel):
    links = _links(project)
    if not 0 <= link_index < len(links):
        raise ValueError("Choose an existing link_index from inspect_automation")
    link, i = links[link_index]
    payload = bytearray(project.events[i].data)
    struct.pack_into("<I", payload, 2, new_channel)
    return link, i, bytes(payload)


def link_automation_target(
    source: Path,
    destination: Path,
    expected_sha256: str,
    channel_id: int,
    link_index: int,
    dry_run: bool = True,
) -> dict:
    """Move an observed target's existing link to a different existing envelope."""
    project = ProjectFile.read(source)
    if project.digest != expected_sha256 or channel_id not in {
        c["channel_id"] for c, _, _ in _envelopes(project)
    }:
        raise ValueError("Stale FLP or unknown automation channel")
    previous, i, payload = _move_link(project, link_index, channel_id)
    encoded = project.rewrite({i: payload})
    observed, _ = _links(ProjectFile(encoded))[link_index]
    if (
        observed["channel_id"] != channel_id
        or observed["target_address"] != previous["target_address"]
    ):
        raise ValueError("Saved target binding differs from request")
    if not dry_run:
        publish_copy(source, destination, encoded, project.digest)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "previous": previous,
        "binding": observed,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "output": None if dry_run else str(destination),
    }


def remove_point(
    source: Path,
    destination: Path,
    expected_sha256: str,
    channel_id: int,
    point_index: int,
    dry_run: bool = True,
) -> dict:
    """Remove one interior point. Preserve all other modes, metadata and absolute positions."""
    project = ProjectFile.read(source)
    if project.digest != expected_sha256:
        raise ValueError("Stale source FLP")
    matches = [(c, i, end) for c, i, end in _envelopes(project) if c["channel_id"] == channel_id]
    if len(matches) != 1:
        raise ValueError("Unknown or ambiguous envelope")
    before, i, _end = matches[0]
    points = before["points"]
    if not 0 < point_index < len(points) - 1:
        raise ValueError("Only an interior point can be removed while retaining the clip span")
    data = bytearray(project.events[i].data)
    offset = 21 + ROW.size * point_index
    combined = (
        struct.unpack_from("<d", data, offset)[0]
        + struct.unpack_from("<d", data, offset + ROW.size)[0]
    )
    del data[offset : offset + ROW.size]
    struct.pack_into("<d", data, offset, combined)
    struct.pack_into("<I", data, 17, len(points) - 1)
    encoded = project.rewrite({i: bytes(data)})
    after = next(
        c["points"] for c, _, _ in _envelopes(ProjectFile(encoded)) if c["channel_id"] == channel_id
    )
    expected = points[:point_index] + points[point_index + 1 :]
    if len(after) != len(expected) or any(
        not math.isclose(a["native_position"], b["native_position"], rel_tol=1e-10, abs_tol=1e-10)
        or any(a[k] != b[k] for k in ("value", "tension", "mode_code"))
        for a, b in zip(after, expected)
    ):
        raise ValueError("Point deletion readback mismatch")
    if not dry_run:
        publish_copy(source, destination, encoded, project.digest)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "channel_id": channel_id,
        "points": len(after),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "output": None if dry_run else str(destination),
    }


def create_automation_clip(
    source: Path,
    destination: Path,
    expected_sha256: str,
    prototype_channel: int,
    link_index: int,
    arrangement_id: int,
    track: int,
    start: int,
    duration: int,
    name: str,
    points: list[Point],
    dry_run: bool = True,
) -> dict:
    """Clone a native channel, place it in ticks, and transfer one already observed binding."""
    project = ProjectFile.read(source)
    if project.digest != expected_sha256 or project.version != "24.2.99.4720":
        raise ValueError("Use the inspected supported factory-derived FLP revision (24.2.99.4720)")
    if not 1 <= track <= 500 or not 0 <= start < 2**31 or not 1 <= duration < 2**31 - start:
        raise ValueError("Invalid Playlist lane or tick range")
    if not name.strip() or len(name) > 100 or "\x00" in name:
        raise ValueError("Invalid automation channel name")
    curves = {c["channel_id"]: (idx, end) for c, idx, end in _envelopes(project)}
    if prototype_channel not in curves:
        raise ValueError("Choose an existing automation prototype")
    wanted = EnvelopeEdit(channel_id=prototype_channel, points=points).points
    rack = [int.from_bytes(e.data, "little") for e in project.events if e.key == 64]
    new_id = max(rack) + 1
    if (
        new_id >= 20480
        or len(set(rack)) != len(rack)
        or len(rack) != struct.unpack_from("<H", project.header, 10)[0]
    ):
        raise ValueError("Unrecognized channel rack numbering")
    envelope_i, end = curves[prototype_channel]
    a = max(i for i in range(envelope_i) if project.events[i].key == 64)
    b = next(
        (
            i
            for i in range(envelope_i + 1, len(project.events))
            if project.events[i].key in (64, 65, 99)
        ),
        None,
    )
    block = project.events[a:b]
    if not block or block[-1].key != 20 or sum(e.key == 234 for e in block) != 1:
        raise ValueError("Unrecognized automation channel layout")
    lists = list(_playlists(project))
    matches = [(idx, rows) for aid, idx, rows in lists if aid == arrangement_id]
    if len(matches) != 1:
        raise ValueError("Arrangement unavailable or ambiguous")
    playlist_i, rows = matches[0]
    placements = [
        row
        for row in rows
        if _clip(row)["kind"] == "channel" and _clip(row)["source_id"] == prototype_channel
    ]
    if not placements or len(placements[0]) != 80:
        raise ValueError(
            "The prototype must have an existing 80-byte placement in this arrangement"
        )
    serial = max(struct.unpack_from("<I", r, 32)[0] for _, _, items in lists for r in items)
    row = bytearray(placements[0])
    struct.pack_into("<IHHIHH", row, 0, start, 20480, new_id, duration, 500 - track, 0)
    span = duration / project.ppq
    struct.pack_into("<ffI", row, 24, 0, span, serial + 1)
    previous, link_i, link_payload = _move_link(project, link_index, new_id)

    def variable(key, data):
        return bytes([key]) + _varint(len(data)) + data

    clone = []
    for e in block:
        if e.key == 64:
            clone.append(bytes([64]) + struct.pack("<H", new_id))
        elif e.key == 203:
            clone.append(variable(203, (name + "\0").encode("utf-16-le")))
        elif e.key == 234:
            clone.append(variable(234, _point_payload(e.data, end, wanted, span)))
        else:
            clone.append(e.encoded)
    parts = [e.encoded for e in project.events]
    parts[playlist_i] = variable(233, b"".join(rows + [row]))
    parts[link_i] = variable(227, link_payload)
    parts[b:b] = clone
    body = b"".join(parts)
    header = bytearray(project.header)
    struct.pack_into("<H", header, 10, len(rack) + 1)
    encoded = bytes(header) + struct.pack("<I", len(body)) + body
    verified = ProjectFile(encoded)
    envelope = next(c for c, _, _ in _envelopes(verified) if c["channel_id"] == new_id)
    binding = _links(verified)[link_index][0]
    checked_rows = next(items for aid, _, items in _playlists(verified) if aid == arrangement_id)
    if (
        envelope["name"] != name
        or abs(envelope["native_span"] - span) > 1e-8
        or len(envelope["points"]) != len(wanted)
        or any(
            abs(actual["position"] - p.position) > 1e-8
            or actual["value"] != p.value
            or abs(actual["tension"] - p.tension) > 1e-6
            or actual["mode_code"] != (2 if p.mode == "hold" else 0)
            for actual, p in zip(envelope["points"], wanted)
        )
        or checked_rows[-1] != row
        or binding["channel_id"] != new_id
        or binding["target_address"] != previous["target_address"]
    ):
        raise ValueError("Generated automation channel, placement or target readback failed")
    if not dry_run:
        publish_copy(source, destination, encoded, project.digest)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "channel_id": new_id,
        "placement": _clip(row),
        "previous_binding": previous,
        "binding": binding,
        "points": len(wanted),
        "host_reopened": False,
        "sha256": verified.digest,
        "output": None if dry_run else str(destination),
    }
