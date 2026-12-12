"""Read live mixer scenes, review routing and journal guarded, reversible batches."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .bridge import BridgeError
from .projects import local
from .workflow import checkpoint

Index = Annotated[int, Field(ge=0)]
Unit = Annotated[float, Field(ge=0, le=1)]


class Edit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class StripEdit(Edit):
    track: Index
    control: Literal["volume", "pan", "stereo", "mute", "name", "color", "effects"]
    value: float | bool | int | str


class SendEdit(Edit):
    track: Annotated[int, Field(ge=1)]
    control: Literal["send"]
    destination: Index
    value: Unit | None = Field(description="null disconnects. 0 preserves a sidechain. Otherwise 0..1.")


class SlotEdit(Edit):
    track: Index
    control: Literal["slot_mix"]
    slot: Annotated[int, Field(ge=0, le=9)]
    value: Unit


class ChannelEdit(Edit):
    channel: Index
    control: Literal["channel"]
    value: Index = Field(description="Destination mixer track, Master = 0.")


Change = StripEdit | SendEdit | SlotEdit | ChannelEdit
Changes = Annotated[list[Change], Field(min_length=1, max_length=32)]
Tracks = Annotated[list[Index], Field(min_length=1, max_length=512)]


def _path(key, kind):
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Use the 64-character ID returned by the mixer tool")
    return local(f"runs/mixer/{key}.{kind}.json", existing=False)


def _store(kind, data):
    raw = json.dumps(dict(data, captured_utc=datetime.now(timezone.utc).isoformat()),
                     sort_keys=True, allow_nan=False).encode("utf-8")
    key = hashlib.sha256(raw).hexdigest()
    path = _path(key, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    return key


def _load(key, kind):
    raw = _path(key, kind).read_bytes()
    if hashlib.sha256(raw).hexdigest() != key:
        raise ValueError("Mixer record changed on disk. Capture a fresh one.")
    return json.loads(raw)


def routing_review(strips):
    findings = []
    for strip in strips:
        track = strip["index"]
        sends = strip["sends"]
        audible = [s["destination"] for s in sends if s["level"] > 0]
        flags = []
        if strip["solo"]:
            flags.append("solo")
        if strip["mute"]:
            flags.append("muted")
        if strip["armed"]:
            flags.append("armed")
        if strip["slots"] and not strip["effects"]:
            flags.append("effects_bypassed")
        if track and not audible and (strip["channels"] or strip["slots"] or sends):
            flags.append("sidechain_only" if sends else "no_mixer_send")
        if 0 in audible and len(audible) > 1:
            flags.append("master_and_parallel_send")
        if flags:
            findings.append({"track": track, "name": strip["name"], "observations": flags})
    return findings


def capture(bridge, tracks=None, expected_project=None):
    if tracks is not None and (not tracks or len(set(tracks)) != len(tracks)):
        raise ValueError("Specify distinct mixer tracks")
    if expected_project is not None and not expected_project:
        raise ValueError("Provide a nonempty project token or omit expected_project")
    state = bridge.call("get_project_state", {"expected_project": expected_project} if expected_project else {})
    token = state["project_token"]
    if expected_project is not None and token != expected_project:
        raise BridgeError("STALE_PROJECT", "The requested mixer belongs to another project or session")
    top = state["mixer_insert_count"]
    selected = list(range(top + 1)) if tracks is None else sorted(tracks)
    if any(type(t) is not int or not 0 <= t <= top for t in selected):
        raise ValueError(f"Valid mixer tracks are 0..{top}")

    def page(op, **arguments):
        reply = bridge.call(op, dict(arguments, expected_project=token))
        if reply["project_token"] != token:
            raise BridgeError("STALE_PROJECT", "The project changed during the mixer scan")
        return reply

    def read_strips(indices):
        try:
            result = page("get_mixer_snapshot", tracks=indices)
        except BridgeError as exc:
            if exc.code != "REPLY_TOO_LARGE" or len(indices) == 1:
                raise
            mid = len(indices) // 2
            return read_strips(indices[:mid]) + read_strips(indices[mid:])
        if result["insert_count"] != top or [s["index"] for s in result["items"]] != indices:
            raise BridgeError("MIXER_CHANGED", "The mixer layout changed during capture")
        return result["items"]

    assigned = {i: [] for i in selected}
    offset = 0
    while offset < state["channel_count"]:
        result = page("get_channels", offset=offset, limit=24)
        if result["scan_size"] != state["channel_count"] or not result["items"]:
            raise BridgeError("MIXER_CHANGED", "The channel rack changed during capture")
        for channel in result["items"]:
            if channel["track"] in assigned:
                assigned[channel["track"]].append({"channel": channel["index"], "name": channel["name"]})
        offset += len(result["items"])
    strips = []
    for start in range(0, len(selected), 8):
        for strip in read_strips(selected[start:start + 8]):
            strips.append(dict(strip, channels=assigned[strip["index"]]))
    scene = {"project_token": token, "tracks": strips, "complete": len(selected) == top + 1}
    return dict(scene, source="live", snapshot_id=_store("snapshot", scene), review=routing_review(strips),
                scope="Paged observations. Sends include all destinations. Hardware outputs and plugin internals omitted.")


def compare(before_id, after_id):
    before, after = (_load(key, "snapshot") for key in (before_id, after_id))
    if before["project_token"] != after["project_token"]:
        raise ValueError("Compare observations from the same project and controller session")
    if [s["index"] for s in before["tracks"]] != [s["index"] for s in after["tracks"]]:
        raise ValueError("Capture the same set of tracks for both snapshots")
    changes = []
    for old, new in zip(before["tracks"], after["tracks"]):
        for field in sorted(old):
            if old[field] != new[field]:
                changes.append({"track": old["index"], "field": field, "before": old[field], "after": new[field]})
    return {"source": "saved_mixer_snapshots", "project_token": before["project_token"],
            "count": len(changes), "changes": changes}


def preview(bridge, changes, project):
    if not project:
        raise ValueError("Provide the observed project token")
    reply = bridge.call("get_mixer_plan", {"changes": changes, "expected_project": project})
    if reply["project_token"] != project:
        raise BridgeError("STALE_PROJECT", "Project changed during preview")
    plan = {"project_token": project, "edits": reply["edits"]}
    return dict(plan, status="preview", source="live", plan_id=_store("plan", plan))


def apply_plan(bridge, plan_id, project, dry_run=True):
    plan = _load(plan_id, "plan")
    if not project or plan["project_token"] != project:
        raise ValueError("The plan belongs to a different project or controller session")
    args = {"changes": [row["change"] for row in plan["edits"]], "expected_project": project}
    journal = _path(plan_id, "receipt")
    if journal.exists():
        previous = json.loads(journal.read_bytes())
        if previous["status"] == "verified":
            return dict(previous, source="cached_receipt")
        raise BridgeError("PLAN_ALREADY_ATTEMPTED", "Inspect the live mixer and the receipt before planning again",
                          details=previous)
    if dry_run:
        observation = bridge.call("get_mixer_plan", args)
        if observation["edits"] != plan["edits"]:
            raise BridgeError("STALE_MIXER", "A target changed. Generate a new preview.")
        return dict(plan, status="preview", source="live", plan_id=plan_id)
    # Reserve before dispatch, even across multiple stdio servers. Never retry a lost acknowledgement.
    receipt = {"plan_id": plan_id, "project_token": project, "status": "outcome_unknown"}
    with journal.open("x", encoding="utf-8") as out:
        json.dump(receipt, out)
        out.flush()
        os.fsync(out.fileno())
    try:
        reply = bridge.call("set_mixer_batch", dict(args, expected=plan["edits"]), request_id="mix-" + plan_id)
        if reply.get("status") != "verified" or reply.get("project_token") != project:
            raise BridgeError("INVALID_REPLY", "Mixer acknowledgement is incomplete")
        undo = _store("plan", {"project_token": project, "edits": reply["inverse"]})
        receipt.update(status="verified", changed=reply["changed"], undo_plan_id=undo)
    except BridgeError as exc:
        receipt.update(error_code=exc.code, details=exc.details)
        if exc.code in ("STALE_MIXER", "STALE_PROJECT", "HOST_BUSY", "ROUTING_CYCLE", "MIXER_EDIT_FAILED"):
            receipt["status"] = "stopped"
        checkpoint(journal, receipt)
        raise
    checkpoint(journal, receipt)
    return dict(receipt, source=reply["source"])


def register(tool, get_bridge):
    @tool
    def capture_mixer_snapshot(tracks: Tracks | None = None, expected_project: str | None = None):
        """Save live strips, assigned channels, ten FX slots, wet levels and all sends. Omit tracks for the full mixer.
        Master = 0. Review flags describe routing and bypass states, not inferred mix faults. No playback changes.
        """
        return capture(get_bridge(), tracks, expected_project)

    @tool
    def compare_mixer_snapshots(before_id: str, after_id: str):
        """Diff two saved mixer snapshots of the same tracks, even when FL is offline."""
        return compare(before_id, after_id)

    @tool
    def preview_mixer_edits(changes: Changes, expected_project: str):
        """Read 1..32 current targets and create a plan. No writes to FL.
        Track controls: volume 0..1, pan/stereo -1..1, mute/effects booleans, color (FL integer), name.
        slot_mix: track, slot 0..9, value 0..1. channel: channel, value = target insert.
        send: track, destination, value 0..1 (0 keeps sidechain) or null to disconnect. Master = 0.
        """
        return preview(get_bridge(), [edit.model_dump() for edit in changes], expected_project)

    @tool
    def apply_mixer_edits(plan_id: str, expected_project: str, dry_run: bool = True):
        """Recheck a preview or undo plan. Set dry_run=false to apply once and verify the complete batch.
        Use the returned undo_plan_id here to reverse just these edits. Moved targets invalidate the plan.
        """
        return apply_plan(get_bridge(), plan_id, expected_project, dry_run)
