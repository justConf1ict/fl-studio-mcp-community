import asyncio
import json
from typing import get_args

import pytest

from fl_agent.bridge import BridgeError
from fl_agent.workflow import Operation, Step, run_workflow


class TestBridgeDouble:
    __test__ = False

    def __init__(self, fail_after=None, error=None):
        self.calls = []
        self.fail_after = fail_after
        self.error = error

    def call(self, operation, args, *, request_id):
        self.calls.append((operation, args, request_id))
        if len(self.calls) == self.fail_after:
            raise self.error
        return {"operation": operation, "project": args["expected_project"]}


VALID = {
    "set_tempo": {"bpm": 128},
    "set_transport": {"action": "play"},
    "set_mixer_track": {"track": 0, "control": "pan", "value": -1},
    "assign_channel": {"channel": 0, "track": 2},
    "set_route": {"source": 2, "destination": 1, "enabled": True, "level": 0},
    "set_plugin_parameters_batch": {"index": 0, "slot": -1, "plugin_name": "Lens",
                                    "changes": [{"index": 1, "name": "Cut", "value": .8, "expected_value": .7}]},
    "create_pattern": {"pattern": 1, "name": "House"},
    "rename_pattern": {"pattern": 1, "name": "Break"},
    "clone_pattern": {"pattern": 1, "destination": 2},
    "clear_pattern": {"pattern": 2, "expected_name": "Break"},
    "select_score": {"pattern": 1, "channel": 0},
}


def test_workflow_discovery_describes_each_operations_arguments():
    from fl_agent.server import mcp

    tools = asyncio.run(mcp.list_tools())
    schema = next(tool.inputSchema for tool in tools if tool.name == "execute_workflow")

    def resolve(entry):
        if "$ref" in entry:
            return schema["$defs"][entry["$ref"].rsplit("/", 1)[1]]
        return entry

    step = resolve(schema["properties"]["steps"]["items"])
    choices = {
        choice["properties"]["operation"]["const"]: choice["properties"]["args"]
        for choice in step["oneOf"]
    }
    assert choices.keys() == VALID.keys()
    for operation, args in choices.items():
        assert args["additionalProperties"] is False
        assert set(args["required"]) <= VALID[operation].keys() <= args["properties"].keys()
        assert args["properties"]["expected_project"]["type"] == "string"
        assert "expected_project" not in args["required"]
    bpm = choices["set_tempo"]["properties"]["bpm"]
    assert (bpm["minimum"], bpm["maximum"]) == (10, 522)
    changes = choices["set_plugin_parameters_batch"]["properties"]["changes"]
    assert (changes["minItems"], changes["maxItems"]) == (1, 32)
    assert resolve(changes["items"])["properties"]["value"]["maximum"] == 1


def test_preview_validates_whole_allowlist_without_io(tmp_path, monkeypatch):
    assert set(get_args(Operation)) == set(VALID)
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    steps = [Step(operation=op, args=args) for op, args in VALID.items()]
    steps[0].args["expected_project"] = "observed"
    bridge = TestBridgeDouble()
    preview = run_workflow(bridge, steps, "observed", "id", dry_run=True)
    assert preview["status"] == "preview" and len(preview["steps"]) == len(steps)
    assert preview["steps"][0]["args"] == {"bpm": 128, "expected_project": "observed"}
    assert not bridge.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize(("op","bad"), [
    ("set_transport", {"action": "rewind"}),
    ("set_tempo", {"bpm": True}),
    ("set_tempo", {"bpm": 9.999}),
    ("set_mixer_track", {"track": 1, "control": "solo", "value": 1}),
    ("set_mixer_track", {"track": 1, "control": "pan", "value": False}),
    ("set_mixer_track", {"track": 1, "control": "volume", "value": -.1}),
    ("assign_channel", {"channel": "1", "track": 4}),
    ("set_route", {"source": 0, "destination": 3, "enabled": True}),
    ("set_route", {"source": 2, "destination": 2, "enabled": True}),
    ("set_route", {"source": 2, "destination": 1, "enabled": False, "level": 0}),
    ("set_plugin_parameters_batch", {"index": 2, "plugin_name":"Demo",
                                    "changes": [{"index": 0, "name": "one", "value": .1}]*2}),
    ("set_plugin_parameters_batch", {"index": 2, "plugin_name":"Demo",
                                    "changes": [{"index": 0, "name": "one", "value": float("nan")}]}),
    ("create_pattern", {"pattern": 0, "name": "AA"}),
    ("clone_pattern", {"pattern": 2, "destination": 2}),
    ("clear_pattern", {"pattern": 2}),
    ("rename_pattern", {"pattern": 1, "name": "  "}),
    ("select_score", {"pattern": 1, "channel": 0, "unused": True}),
    ("select_score", {"pattern": 1, "channel": 0, "expected_project": "stale"}),
])
def test_invalid_later_step_never_dispatches(tmp_path, monkeypatch, op, bad):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    steps = [Step(operation="set_tempo", args={"bpm": 128}), Step(operation=op, args=bad)]
    bridge = TestBridgeDouble()
    for dry_run in (True, False):
        with pytest.raises(ValueError, match="Step 2"):
            run_workflow(bridge, steps, "observed", "run", dry_run=dry_run)
    assert not bridge.calls and not list(tmp_path.iterdir())


@pytest.mark.parametrize(("code", "details"), [
    ("QUEUE_FULL", {}), ("QUEUE_TIMEOUT", {}), ("MIDI_PORT_UNAVAILABLE", {}),
    ("MIDI_BACKEND_UNAVAILABLE", {}), ("MIDI_TIMEOUT", {"operation": "ping"}),
])
def test_resume_undispatched_only(tmp_path, monkeypatch, code, details):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    steps = [Step(operation=op, args=VALID[op]) for op in ("set_tempo","set_transport")]
    bridge = TestBridgeDouble(2, BridgeError(code, "before mutation", details=details))
    with pytest.raises(BridgeError):
        run_workflow(bridge, steps, "observed", "job", False)
    failed = json.loads((tmp_path/"runs/workflows/job.json").read_text())
    assert failed["pending"] is None and len(failed["receipts"]) == 1
    state = run_workflow(bridge, steps, "observed", "job", False)
    assert len(bridge.calls) == 3 and bridge.calls[1] == bridge.calls[2]
    assert state["status"]=="verified" and "error_code" not in state


def test_lost_mutation_ack_keeps_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    steps = [Step(operation="set_tempo", args=VALID["set_tempo"])]
    bridge = TestBridgeDouble(1, BridgeError("MIDI_TIMEOUT", "no ack", details={"operation": "set_tempo"}))
    with pytest.raises(BridgeError):
        run_workflow(bridge, steps, "observed", "job", False)
    with pytest.raises(RuntimeError, match="OUTCOME_UNKNOWN"):
        run_workflow(bridge, steps, "observed", "job", False)
    assert len(bridge.calls) == 1
