"""Lossless event-container edits on a new FLP copy. Unknown payloads stay opaque."""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def _varint(n):
    prefix = bytearray()
    while n >= 128:
        prefix.append(128 | (n & 127))
        n >>= 7
    return bytes(prefix) + bytes([n])


@dataclass(frozen=True)
class Event:
    key: int
    data: bytes
    encoded: bytes


class ProjectFile:
    """FLhd / FLdt with one project data chunk and bounded length-prefixed events."""

    def __init__(self, raw: bytes):
        if (
            len(raw) < 22
            or raw[:10] != b"FLhd\x06\x00\x00\x00\x00\x00"
            or raw[14:18] != b"FLdt"
            or struct.unpack_from("<I", raw, 18)[0] != len(raw) - 22
        ):
            raise ValueError("Unsupported FLP container or invalid declared length")
        self.header = raw[:18]
        self.digest = hashlib.sha256(raw).hexdigest()
        self.ppq = struct.unpack_from("<H", raw, 12)[0]
        self.events = []
        pos = 22
        while pos < len(raw):
            start = pos
            key = raw[pos]
            pos += 1
            if key < 192:
                size = 1 << (key // 64)
            else:
                size = 0
                for shift in range(0, 35, 7):
                    if pos == len(raw):
                        raise ValueError("Truncated FLP length")
                    b = raw[pos]
                    pos += 1
                    size |= (b & 127) << shift
                    if b < 128:
                        break
                else:
                    raise ValueError("Invalid FLP length")
            end = pos + size
            if end > len(raw):
                raise ValueError("Truncated FLP event")
            self.events.append(Event(key, raw[pos:end], raw[start:end]))
            pos = end
        self.version = next(
            (e.data.rstrip(b"\0").decode("ascii") for e in self.events if e.key == 199), ""
        )

    @classmethod
    def read(cls, source):
        path = Path(source)
        if path.suffix.lower() != ".flp" or path.stat().st_size > 256 * 1024 * 1024:
            raise ValueError("Expected an FLP file up to 256 MiB")
        return cls(path.read_bytes())

    def rewrite(self, replacements: dict[int, bytes]) -> bytes:
        parts = []
        for index, event in enumerate(self.events):
            if index in replacements:
                if event.key < 192:
                    raise ValueError("Only variable-length event rewrites are supported")
                payload = replacements[index]
                parts.append(bytes([event.key]) + _varint(len(payload)) + payload)
            else:
                parts.append(event.encoded)
        body = b"".join(parts)
        return self.header + struct.pack("<I", len(body)) + body


def publish_copy(source: Path, destination: Path, raw: bytes, expected: str):
    """Publish complete bytes without overwriting an existing file, including a racing writer."""
    source, destination = Path(source).resolve(strict=True), Path(destination).resolve()
    if destination == source or destination.suffix.lower() != ".flp":
        raise ValueError("Choose a new FLP filename")
    if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
        raise ValueError("Source FLP changed since inspection")
    if destination.exists():
        raise FileExistsError("Destination already exists")
    fd, tmp = tempfile.mkstemp(dir=destination.parent, suffix=".flp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
        if ProjectFile.read(tmp).digest != hashlib.sha256(raw).hexdigest():
            raise OSError("Output verification failed")
        if os.name == "nt":
            os.rename(tmp, destination)
        else:
            os.link(tmp, destination)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _rows(payload: bytes):
    if not payload:
        return []
    candidates = [
        size
        for size in (32, 60, 80)
        if len(payload) % size == 0
        and all(
            payload[offset + 4 : offset + 6] == b"\x00P"
            and struct.unpack_from("<H", payload, offset + 12)[0] <= 499
            for offset in range(0, len(payload), size)
        )
    ]
    if len(candidates) != 1:
        raise ValueError("Unrecognized or ambiguous Playlist record layout")
    size = candidates[0]
    return [payload[i : i + size] for i in range(0, len(payload), size)]


def _playlists(project):
    if not project.version or int(project.version.split(".")[0]) < 20:
        raise ValueError("Only the 500-track Playlist layout (FL 20 and later) is supported")
    arrangement = None
    for i, event in enumerate(project.events):
        if event.key == 99:
            arrangement = int.from_bytes(event.data, "little")
        elif event.key == 233 and arrangement is not None:
            yield arrangement, i, _rows(event.data)


def _clip(row):
    start, base, index, duration, reverse = struct.unpack_from("<IHHIH", row)
    return {
        "start": start,
        "duration": duration,
        "track": 500 - reverse,
        "kind": "pattern" if index > base else "channel",
        "source_id": index - base if index > base else index,
    }


def inspect_playlist(source: Path) -> dict:
    project = ProjectFile.read(source)
    items = [
        {
            "arrangement_id": aid,
            "clips": [dict(index=i, **_clip(row)) for i, row in enumerate(rows)],
        }
        for aid, _, rows in _playlists(project)
    ]
    return {
        "source": "saved_flp",
        "sha256": project.digest,
        "ppq": project.ppq,
        "version": project.version,
        "unit": "ticks",
        "arrangements": items,
    }


class ClipEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    op: Literal["move", "duplicate", "trim_end", "place_pattern"]
    index: int = Field(ge=0)
    start: int | None = Field(default=None, ge=0, le=2**31 - 1)
    track: int | None = Field(default=None, ge=1, le=500)
    duration: int | None = Field(default=None, ge=1, le=2**31 - 1)
    pattern_id: int | None = Field(default=None, ge=1, le=20480)


def edit_playlist(
    source: Path,
    destination: Path,
    expected_sha256: str,
    arrangement_id: int,
    edits: list[ClipEdit],
    dry_run: bool = True,
) -> dict:
    """Edit existing records; place_pattern clones a pattern record as placement prototype."""
    project = ProjectFile.read(source)
    if project.digest != expected_sha256 or not 1 <= len(edits) <= 4096:
        raise ValueError("Stale project or invalid number of edits")
    playlists = list(_playlists(project))
    matches = [(i, rows) for aid, i, rows in playlists if aid == arrangement_id]
    if len(matches) != 1:
        raise ValueError("Arrangement not found or ambiguous")
    index, rows = matches[0]
    serial = max(
        (
            struct.unpack_from("<I", r, 32)[0]
            for _, _, items in playlists
            for r in items
            if len(r) >= 60
        ),
        default=0,
    )
    patterns = {int.from_bytes(e.data, "little") for e in project.events if e.key == 65}
    for item in edits:
        edit = ClipEdit.model_validate(item)
        if edit.index >= len(rows):
            raise ValueError("Clip index out of range")
        row = bytearray(rows[edit.index])
        old = _clip(row)
        if edit.op == "trim_end":
            if (
                edit.duration is None
                or edit.duration > old["duration"]
                or any(v is not None for v in (edit.start, edit.track, edit.pattern_id))
            ):
                raise ValueError("trim_end takes only a shorter duration")
            struct.pack_into("<I", row, 8, edit.duration)
            if old["kind"] != "pattern":
                raise ValueError("Only pattern clip end trimming has a verified offset layout")
            begin, end = struct.unpack_from("<ii", row, 24)
            if begin < 0 or end - begin != old["duration"]:
                raise ValueError(
                    "Only explicit unstretched pattern offsets are supported for trimming"
                )
            struct.pack_into("<i", row, 28, begin + edit.duration)
        else:
            if edit.duration is not None or (edit.start is None and edit.track is None):
                raise ValueError("Provide new start and/or track for this placement")
            if edit.op == "place_pattern":
                if edit.pattern_id not in patterns or old["kind"] != "pattern":
                    raise ValueError("Select an existing pattern and a pattern clip prototype")
                struct.pack_into("<H", row, 6, 20480 + edit.pattern_id)
            elif edit.pattern_id is not None:
                raise ValueError("pattern_id is only used by place_pattern")
            if edit.start is not None:
                struct.pack_into("<I", row, 0, edit.start)
            if edit.track is not None:
                struct.pack_into("<H", row, 12, 500 - edit.track)
        if edit.op in ("duplicate", "place_pattern"):
            if len(row) >= 60:
                serial += 1
                struct.pack_into("<I", row, 32, serial)
            rows.append(row)
        else:
            rows[edit.index] = row
    encoded = project.rewrite({index: b"".join(rows)})
    checked = {aid: r for aid, _, r in _playlists(ProjectFile(encoded))}
    if checked[arrangement_id] != rows:
        raise ValueError("Playlist readback mismatch")
    if not dry_run:
        publish_copy(source, destination, encoded, project.digest)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "clips": len(rows),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "output": None if dry_run else str(destination),
    }
