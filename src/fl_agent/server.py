"""Stdio MCP entry point. Every public tool records a correlation ID and outcome."""

from __future__ import annotations

import functools
import inspect
import json
from datetime import datetime, timezone
from typing import Annotated, Literal, get_type_hints

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from . import audio, composition, generator, mix, render
from .bridge import Bridge
from .diagnostics import connection_report
from .projects import generated_project_folder, identifier, local, log_event, new_copy
from .workflow import Step, run_workflow

mcp = FastMCP("FL Studio Agent")
bridge = Bridge.from_env()
_last_state = None
Limit = Annotated[int, Field(ge=1, le=64)]
Offset = Annotated[int, Field(ge=0)]
Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
RenderTimeout = Annotated[int, Field(ge=render.MIN_TIMEOUT_SECONDS, le=render.MAX_TIMEOUT_SECONDS)]


def tool(func=None, *, name=None):
    def decorate(fn):
        public = name or fn.__name__
        # FastMCP inspects the callable in the wrapper's module. Resolve any
        # postponed Pydantic types from the original module before wrapping.
        hints = get_type_hints(fn, include_extras=True)
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def invoke(*args, **kwargs):
            rid = identifier(kwargs.get("request_id"))
            log_event(public, rid, "started")
            try:
                data = fn(*args, **kwargs)
                if isinstance(data, dict) and (
                    data.get("ok") is False or data.get("status") == "failed"
                ):
                    raise RuntimeError(
                        "HOST_OPERATION_FAILED: " + str(data.get("error", data))
                    )
            except Exception as exc:
                code = getattr(exc, "code", None)
                if not code:
                    if isinstance(exc, FileNotFoundError):
                        code = "FILE_NOT_FOUND"
                    elif isinstance(exc, FileExistsError):
                        code = "DESTINATION_EXISTS"
                    elif isinstance(exc, ValueError):
                        code = "INVALID_ARGUMENT"
                    else:
                        code = (
                            str(exc).partition(":")[0]
                            if ":" in str(exc)
                            else "OPERATION_FAILED"
                        )
                error = {
                    "code": code,
                    "message": str(exc),
                    "request_id": rid,
                    "details": getattr(exc, "details", {}),
                }
                log_event(public, rid, "error", code=code)
                raise ToolError(
                    json.dumps(error, ensure_ascii=False, default=str)
                ) from exc
            log_event(
                public,
                rid,
                "returned",
                result_status=data.get("status") if isinstance(data, dict) else None,
            )
            return {"ok": True, "request_id": rid, "data": data}

        invoke.__signature__ = sig.replace(
            parameters=[
                p.replace(annotation=hints.get(p.name, p.annotation))
                for p in sig.parameters.values()
            ],
            return_annotation=dict,
        )
        invoke.__annotations__ = dict(hints)
        invoke.__annotations__["return"] = dict
        mcp.add_tool(invoke, name=public, description=fn.__doc__)
        return fn

    return decorate(func) if func else decorate


@tool
def diagnose_connection():
    """Ping FL Studio Agent and compare MIDI ports and installed scripts. Does not change the project."""
    return connection_report(bridge)


@tool
def get_project_state(cached: bool = False):
    """Read active FL Studio state. cached=true explicitly asks for the last dated observation."""
    global _last_state
    if cached:
        if _last_state is None:
            raise ValueError("No live observation in this MCP session")
        return dict(_last_state, source="cached")
    data = bridge.call("get_project_state")
    _last_state = dict(data, observed_at=datetime.now(timezone.utc).isoformat())
    return _last_state


def page_tool(op, description):
    def read(offset: Offset = 0, limit: Limit = 16):
        return bridge.call(op, {"offset": offset, "limit": limit})

    read.__doc__ = description
    tool(read, name=op)


for _op, _description in {
    "get_channels": "Page through the actual FL channel rack. Channel IDs are global, zero-based.",
    "get_patterns": "Page through pattern slots in FL. A scan may include unused slots.",
    "get_playlist": "Read live Playlist track labels and mute state. For placements use inspect_saved_playlist.",
    "get_mixer_tracks": "Page through FL mixer inserts and read fader, stereo and mute/solo settings.",
    "get_plugin_inventory": "Page through instantiated instruments/effects, including third-party wrappers.",
    "get_audio_assets": "Read live channel metadata for audio assets; disk paths require saved-file evidence.",
}.items():
    page_tool(_op, _description)


@tool
def get_project_timing():
    """Read tempo and PPQ; unavailable meter and tempo-map fields are explicit."""
    return bridge.call("get_project_timing")


@tool
def get_transport_state():
    """Read playback, recording, mode and absolute ticks from FL."""
    return bridge.call("get_transport_state")


@tool
def observe_mixer_levels(
    tracks: Annotated[list[Annotated[int, Field(ge=0)]], Field(min_length=1, max_length=16)],
    seconds: Annotated[float, Field(ge=0.1, le=15, allow_inf_nan=False)] = 3.0,
    hz: Annotated[int, Field(ge=1, le=20)] = 5,
):
    """Observe stereo FL mixer peaks and transport ticks during current playback. Master = 0.

    Return a time series plus each track's highest observed left/right FL meter values.
    Reading preserves playback and faders. Start playback separately to observe a passage.
    """
    from .levels import observe_levels

    return observe_levels(bridge, tracks, seconds, hz)


@tool
def get_plugin_parameters(
    index: Offset, slot: int = -1, offset: Offset = 0, limit: Limit = 32
):
    """Read names, IDs, normalized values and host display strings. slot=-1 is an instrument."""
    return bridge.call(
        "get_plugin_parameters",
        dict(index=index, slot=slot, offset=offset, limit=limit),
    )


class Parameter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: Offset
    name: str = Field(min_length=1, max_length=256)
    value: Unit
    expected_value: Unit | None = None


@tool
def set_plugin_parameters_batch(
    index: Offset,
    slot: int,
    plugin_name: str,
    changes: list[Parameter],
    expected_project: str,
    request_id: str,
    dry_run: bool = True,
):
    """Apply a set of observed plugin parameters with identity checks, readback and bounded rollback."""
    if not 1 <= len(changes) <= 32 or len({p.index for p in changes}) != len(changes):
        raise ValueError("Provide 1..32 distinct parameters")
    args = dict(
        index=index,
        slot=slot,
        plugin_name=plugin_name,
        changes=[p.model_dump(exclude_none=True) for p in changes],
    )
    if dry_run:
        return {"status": "preview", "args": args, "project_token": expected_project}
    return bridge.call(
        "set_plugin_parameters_batch",
        dict(args, expected_project=expected_project),
        request_id=request_id,
    )


@tool
def find_plugin_parameter(
    index: Offset, slot: int, plugin_name: str, query: str, expected_project: str
):
    """Search actual parameter names, including vendor macros. Returns host names and normalized/display values."""
    if not query.strip():
        raise ValueError("Enter a parameter name")
    items, offset = [], 0
    while offset is not None:
        page = bridge.call(
            "get_plugin_parameters",
            dict(
                index=index,
                slot=slot,
                offset=offset,
                limit=64,
                expected_project=expected_project,
            ),
        )
        if page["plugin_name"] != plugin_name:
            raise ValueError("Plugin identity changed")
        items.extend(
            v for v in page["items"] if query.casefold() in v["name"].casefold()
        )
        offset = page["next_offset"]
        if len(items) >= 128:
            break
    return {
        "source": "live",
        "items": items[:128],
        "possibly_truncated": len(items) >= 128,
        "plugin_name": plugin_name,
    }


@tool
def execute_workflow(
    steps: list[Step], expected_project: str, run_id: str, dry_run: bool = True
):
    """Preview or run ordered FL edits. Verified steps are journaled; an unknown result stops execution."""
    return run_workflow(bridge, steps, expected_project, run_id, dry_run)


@tool
def get_workflow_result(run_id: str):
    """Read a workflow's durable results and pending step after a disconnect."""
    return json.loads(
        local("runs/workflows/" + identifier(run_id) + ".json").read_text("utf-8")
    )


@tool
def backup_project(source: str, destination: str):
    """Make a new recovery FLP and verify the SHA-256 of both files."""
    return new_copy(source, destination)


@tool
def generate_house_project(
    folder: str,
    kind: composition.HouseKind = "loop",
    seed: int = 17,
    dry_run: bool = True,
):
    """Build six editable tracks in flp/<folder>. Use short for a 15-second video cue."""
    if dry_run:
        destination = generated_project_folder(folder)
        plan = generator.house_plan(kind, seed)
        return {
            "status": "preview",
            "folder": str(destination),
            "sections": plan["sections"],
            "timing": composition.video_timing(plan),
            "notes": {k: len(v) for k, v in plan["tracks"].items()},
            "pattern_inventory": generator.pattern_inventory(*generator.house_patterns(plan)),
        }
    return generator.generate(folder, kind, seed)


@tool
def generate_dnb_project(folder: str, kick: str, snare: str, hat: str, bass: str,
                         backing: str, seed: int = 63, dry_run: bool = True):
    """Arrange 174 BPM two-step drums with workspace WAVs. Supply 16-bar bass and backing
    beds from beat zero. Snare and backing occupy the template Clap and Chord slots."""
    plan = composition.dnb_plan(seed)
    if dry_run:
        return {"status": "preview", "folder": str(generated_project_folder(folder)),
                "timing": composition.video_timing(plan), "tracks": plan["tracks"]}
    paths = {"Kick": kick, "Clap": snare, "Hi-hat": hat, "Bass": bass, "Chord": backing}
    return generator.build_score(folder, plan, seed, {k: local(v) for k, v in paths.items()})


@tool
def render_audio(project: str, output_dir: str, timeout_seconds: RenderTimeout = 300):
    """Render a saved project copy via FL Studio CLI and require a decodable new master WAV."""
    return render.render_audio(
        str(local(project)), str(local(output_dir)), timeout_seconds
    )


@tool
def render_stems(
    project: str,
    output_dir: str,
    expected_stems: Annotated[list[str], Field(min_length=1)],
    timeout_seconds: RenderTimeout = 300,
):
    """Render and verify named mixer WAVs. FL split-mixer export must already be enabled."""
    return render.render_stems(
        str(local(project)), str(local(output_dir)), expected_stems, timeout_seconds
    )


@tool
def analyze_audio(
    path: str,
    section: Literal[
        "all", "spectrum", "loudness", "dynamics", "stereo", "clipping", "rhythm_pitch"
    ] = "all",
    start_seconds: float = 0,
    end_seconds: float | None = None,
    plot_path: str | None = None,
):
    """Measure decoded audio in a time range; optional new PNG plots waveform and spectral power."""
    return audio.analyze_audio(
        str(local(path)),
        section,
        start_seconds,
        end_seconds,
        str(local(plot_path, existing=False)) if plot_path else None,
    )


@tool
def analyze_reference_track(
    path: Annotated[str, Field(min_length=1, description="One local audio file")],
    mode: Literal["mix", "stems"] = "mix",
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0,
    end_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None,
    target_bpm: Annotated[float, Field(ge=50, le=210, allow_inf_nan=False)] | None = None,
):
    """Analyze a local recording in memory. Mix mode estimates tempo and band energy.
    Stems mode requires an explicit end time, accepts windows of 1 to 30 seconds, and reports
    local HTDemucs measurements. All times are in file seconds. Returns summaries only.
    """
    if mode == "stems":
        if end_seconds is None or end_seconds <= start_seconds:
            raise ValueError("Stems mode requires end_seconds greater than start_seconds")
        from .reference_backend import analyze_stem_window

        return analyze_stem_window(path, start_seconds, end_seconds, target_bpm=target_bpm)

    from .reference_audio import analyze_reference_track as analyze_mix

    result = analyze_mix(path, start_seconds, end_seconds, target_bpm)
    return {
        "analysis_mode": "mix",
        "model": None,
        "stem_names": [],
        "window": {key: result["audio"][key] for key in ("start_seconds", "end_seconds")},
        **result,
    }


@tool
def compare_audio(before: str, after: str):
    """Compare two decoded mixes or a mix and reference; values retain their physical units."""
    return audio.compare_audio(str(local(before)), str(local(after)))


@tool
def extract_audio_range(
    path: str, destination: str, start_seconds: float, end_seconds: float
):
    """Cut a sample-aligned interval from a real WAV into a new verified WAV."""
    return audio.extract_audio_range(
        str(local(path)),
        str(local(destination, existing=False)),
        start_seconds,
        end_seconds,
    )


@tool
def analyze_and_balance_mix(
    master: str,
    kick: str | None = None,
    bass: str | None = None,
    target_peak_dbtp: float = -1,
):
    """Measure a real master and optional aligned stems; propose adjustments for another render."""
    return mix.analyze_and_balance_mix(
        str(local(master)),
        str(local(kick)) if kick else None,
        str(local(bass)) if bass else None,
        target_peak_dbtp,
    )


@tool
def detect_frequency_masking(first: str, second: str):
    """Estimate simultaneous spectral competition between aligned stems and report applicability."""
    return mix.detect_frequency_masking(str(local(first)), str(local(second)))


from .score_tools import register as register_scores

register_scores(tool)
from .plugin_tools import register as register_plugins

register_plugins(tool)
from .effects import register as register_effects

register_effects(tool)
from .effector_tools import register as register_effectors

register_effectors(tool)

from .mixer_tools import register as register_mixer

register_mixer(tool, lambda: bridge)

from .instruments import list_instruments, render_score
from .session import compose_session

tool(list_instruments)
tool(compose_session)
tool(render_score, name="render_instrument_score")


@tool
def relink_samples(project: str, destination: str, dry_run: bool = True):
    """Repair sample paths after moving a generated project. Check the hashes from build.json first."""
    from .relink import relink_samples as relink

    return relink(str(local(project)), str(local(destination, existing=False)), dry_run)


@tool
def inspect_saved_project(project: str, include_notes: bool = False):
    """Read saved-file evidence for supported generated projects and the verified native FL 26.1.7 layout."""
    state = generator.inspect_saved_layout(local(project))
    if not include_notes:
        notes = state.pop("notes")
        state["note_counts"] = {k: len(v) for k, v in notes.items()}
    return state


@tool
def get_route(source: int, destination: int):
    """Read the current enabled state and send level between two FL mixer inserts."""
    return bridge.call("get_route", dict(source=source, destination=destination))
