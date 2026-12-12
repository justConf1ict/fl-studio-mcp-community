"""Checkpointed live operations. A missing acknowledgement requires observation."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .projects import identifier, local
from .bridge import BridgeError

Operation = Literal[
    "set_tempo",
    "set_transport",
    "set_mixer_track",
    "assign_channel",
    "set_route",
    "set_plugin_parameters_batch",
    "create_pattern",
    "clone_pattern",
    "clear_pattern",
    "rename_pattern",
    "select_score",
]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Operation
    args: dict[str, object]

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler):
        schema = handler.resolve_ref_schema(handler(core_schema))
        choices = []
        for operation, model in _ARGUMENTS.items():
            args_schema = handler.resolve_ref_schema(handler(model.__pydantic_core_schema__))
            # Keep the submitted arguments intact for existing recipe fingerprints.
            properties = dict(args_schema["properties"], expected_project={"type": "string"})
            choices.append({
                "properties": {
                    "operation": {"const": operation},
                    "args": dict(args_schema, properties=properties),
                },
            })
        schema["oneOf"] = choices
        return schema


Index = Annotated[int, Field(ge=0)]
Pattern = Annotated[int, Field(ge=1)]
Unit = Annotated[float, Field(ge=0, le=1)]
Label = Annotated[str, Field(min_length=1, max_length=256, pattern=r"\S")]


class ControllerArgs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class TempoArgs(ControllerArgs):
    bpm: float = Field(ge=10, le=522)


class TransportArgs(ControllerArgs):
    action: Literal["play", "pause", "stop"]


class MixerArgs(ControllerArgs):
    track: Index
    control: Literal["volume", "pan", "stereo", "mute", "solo"]
    value: bool | float

    @model_validator(mode="after")
    def check_value(self):
        if self.control in ("mute", "solo"):
            if type(self.value) is not bool:
                raise ValueError("Mute and solo require a boolean value")
        else:
            low = 0 if self.control == "volume" else -1
            if type(self.value) is bool or not low <= self.value <= 1:
                raise ValueError(f"{self.control} requires a number in [{low}, 1]")
        return self


class AssignArgs(ControllerArgs):
    channel: Index
    track: Index


class RouteArgs(ControllerArgs):
    source: int = Field(ge=1)
    destination: Index
    enabled: bool
    level: Unit | None = None

    @model_validator(mode="after")
    def check_route(self):
        if self.source == self.destination:
            raise ValueError("A mixer insert cannot route to itself")
        if "level" in self.model_fields_set and (self.level is None or not self.enabled):
            raise ValueError("A level must be numeric and the route enabled")
        return self


class ParameterChange(ControllerArgs):
    index: Index
    name: Label
    value: Unit
    expected_value: Unit | None = None

    @field_validator("expected_value")
    @classmethod
    def expected_is_numeric(cls, value):
        if value is None:
            raise ValueError("Omit expected_value or supply a normalized number")
        return value


class PluginArgs(ControllerArgs):
    index: Index
    slot: int = Field(default=-1, ge=-1, le=9)
    plugin_name: Label
    changes: list[ParameterChange] = Field(min_length=1, max_length=32)

    @field_validator("changes")
    @classmethod
    def distinct_indices(cls, changes):
        if len({change.index for change in changes}) != len(changes):
            raise ValueError("Duplicate plugin parameter index")
        return changes


class NameArgs(ControllerArgs):
    pattern: Pattern
    name: Label


class CloneArgs(ControllerArgs):
    pattern: Pattern
    destination: Pattern

    @model_validator(mode="after")
    def distinct_patterns(self):
        if self.pattern == self.destination:
            raise ValueError("Clone destination must differ from its source")
        return self


class ClearArgs(ControllerArgs):
    pattern: Pattern
    expected_name: Label


class ScoreArgs(ControllerArgs):
    pattern: Pattern
    channel: Index


_ARGUMENTS = {
    "set_tempo": TempoArgs, "set_transport": TransportArgs, "set_mixer_track": MixerArgs,
    "assign_channel": AssignArgs, "set_route": RouteArgs, "set_plugin_parameters_batch": PluginArgs,
    "create_pattern": NameArgs, "rename_pattern": NameArgs, "clone_pattern": CloneArgs,
    "clear_pattern": ClearArgs, "select_score": ScoreArgs,
}


def _validate_recipe(recipe, project):
    for i, step in enumerate(recipe):
        args = dict(step["args"])
        if args.pop("expected_project", project) != project:
            raise ValueError(f"Step {i+1} expected_project differs from the workflow's project token")
        try:
            _ARGUMENTS[step["operation"]].model_validate(args)
        except ValidationError as exc:
            raise ValueError(f"Step {i+1} ({step['operation']}): {exc}") from exc


def _never_dispatched(exc):
    if not isinstance(exc, BridgeError):
        return False
    if exc.code in {"MIDI_PORT_UNAVAILABLE", "MIDI_BACKEND_UNAVAILABLE", "QUEUE_FULL", "QUEUE_TIMEOUT"}:
        return True
    # The bridge obtains a separate heartbeat before it sends a mutation.
    return exc.code == "MIDI_TIMEOUT" and exc.details.get("operation") == "ping"


_lock = threading.Lock()


def checkpoint(path, data):
    temp = path.with_name(uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def run_workflow(bridge, steps: list[Step], project: str, run_id: str, dry_run=True):
    if not project or not 1 <= len(steps) <= 128:
        raise ValueError("Specify the observed project_token and 1..128 steps")
    run_id = identifier(run_id)
    recipe = [s.model_dump() for s in steps]
    _validate_recipe(recipe, project)
    fingerprint = hashlib.sha256(
        json.dumps([recipe, project], sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    if dry_run:
        return {
            "status": "preview",
            "run_id": run_id,
            "steps": recipe,
            "project_token": project,
            "sha256": fingerprint,
        }
    folder = local("runs/workflows", existing=False)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (run_id + ".json")
    with _lock:
        # An exclusive lease also prevents two stdio server processes applying the same run.
        lease = path.with_suffix(".lock")
        try:
            handle = lease.open("x", encoding="utf-8")
        except FileExistsError:
            raise RuntimeError(
                "WORKFLOW_LOCKED: inspect its journal and active server before recovery"
            ) from None
        try:
            with handle:
                handle.write(str(os.getpid()))
            state = (
                json.loads(path.read_text("utf-8"))
                if path.exists()
                else {
                    "sha256": fingerprint,
                    "run_id": run_id,
                    "receipts": [],
                    "pending": None,
                    "status": "running",
                }
            )
            if state["sha256"] != fingerprint:
                raise ValueError("Run ID belongs to a different recipe or project")
            if state["pending"] is not None:
                raise RuntimeError(
                    "OUTCOME_UNKNOWN: inspect live values and the journal before planning another action"
                )
            if state["status"] == "verified":
                return dict(state, source="cached_receipt")
            for i, step in enumerate(
                recipe[len(state["receipts"]) :], len(state["receipts"])
            ):
                state["pending"] = i
                state["status"] = "running"
                state.pop("error", None)
                state.pop("error_code", None)
                checkpoint(path, state)
                try:
                    data = bridge.call(
                        step["operation"],
                        dict(step["args"], expected_project=project),
                        request_id=hashlib.sha256(
                            f"{run_id}/{i}/{fingerprint}".encode()
                        ).hexdigest(),
                    )
                except Exception as exc:
                    if _never_dispatched(exc):
                        state["pending"] = None
                    state.update(
                        status="stopped",
                        error=str(exc),
                        error_code=getattr(exc, "code", "FAILED"),
                    )
                    checkpoint(path, state)
                    raise
                state["receipts"].append(data)
                state["pending"] = None
                checkpoint(path, state)
            state["status"] = "verified"
            checkpoint(path, state)
            return state
        finally:
            lease.unlink(missing_ok=True)
