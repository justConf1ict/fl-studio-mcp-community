import asyncio
import json
import os
import sys
import wave

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from fl_agent.projects import generated_project_folder, new_copy
from fl_agent.workflow import Step, run_workflow


def test_real_stdio_discovery_and_calls(tmp_path):
    # Four seconds of deterministic synthetic silence with no external dependencies.
    with wave.open(str(tmp_path / "silence.wav"), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(bytes(4 * 16000 * 2))

    async def talk():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "fl_agent.cli", "serve"],
            env=dict(
                os.environ,
                FL_AGENT_WORKSPACE=str(tmp_path),
                FL_AGENT_DEMUCS_PYTHON=str(tmp_path / "absent-worker"),
            ),
        )
        async with stdio_client(params) as (receive, send):
            async with ClientSession(receive, send) as session:
                await session.initialize()
                tools = {t.name: t for t in (await session.list_tools()).tools}
                assert {
                    "generate_house_project",
                    "get_project_state",
                    "load_instrument",
                    "probe_vst",
                    "set_plugin_parameters_batch",
                    "create_filter_sweep",
                    "render_audio",
                    "analyze_reference_track",
                    "compose_session",
                    "list_instruments",
                    "render_instrument_score",
                    "audition_effector_preset",
                } <= tools.keys()
                for name in ("render_audio", "render_stems"):
                    timeout = tools[name].inputSchema["properties"]["timeout_seconds"]
                    assert (timeout["minimum"], timeout["maximum"], timeout["default"]) == (1, 3600, 300)
                stems = tools["render_stems"].inputSchema["properties"]["expected_stems"]
                assert stems["minItems"] == 1
                reply = await session.call_tool(
                    "generate_house_project", {"folder": "trial"}
                )
                assert not reply.isError
                payload = reply.structuredContent or json.loads(reply.content[0].text)
                assert (
                    payload["data"]["status"] == "preview"
                    and payload["data"]["folder"] == str(tmp_path / "flp" / "trial")
                    and not (tmp_path / "flp").exists()
                )
                inventory = payload["data"]["pattern_inventory"]
                assert inventory["unique_patterns"] == 6
                assert inventory["pattern_placements"] > inventory["unique_patterns"]
                for tool, extra in (
                    ("compose_house", {}),
                    ("generate_house_project", {"folder": "short-preview"}),
                ):
                    reply = await session.call_tool(tool, {"kind": "short", **extra})
                    assert not reply.isError
                    payload = reply.structuredContent or json.loads(reply.content[0].text)
                    timing = payload["data"]["timing"]
                    assert timing["score_seconds"] == 15
                    assert timing["cues"][-1] == {"name": "Drop", "seconds": 5.625}
                reply = await session.call_tool(
                    "analyze_reference_track",
                    {"path": "silence.wav", "start_seconds": 1, "end_seconds": 3},
                )
                assert not reply.isError
                payload = reply.structuredContent or json.loads(reply.content[0].text)
                data = payload["data"]
                assert data["analysis_mode"] == "mix" and data["stem_names"] == []
                assert data["window"] == {"start_seconds": 1, "end_seconds": 3}
                assert data["tempo"]["bpm"] is None and data["grid"] is None

                invalid = await session.call_tool(
                    "analyze_reference_track", {"path": "silence.wav", "mode": "stems"}
                )
                assert invalid.isError and "end_seconds" in invalid.content[0].text

                missing = await session.call_tool(
                    "analyze_reference_track",
                    {"path": "silence.wav", "mode": "stems", "end_seconds": 3},
                )
                assert missing.isError
                assert "REFERENCE_BACKEND_ERROR" in missing.content[0].text
                assert "FL_AGENT_DEMUCS_PYTHON" in missing.content[0].text

                err = await session.call_tool(
                    "backup_project",
                    {"source": "../missing.flp", "destination": "copy.flp"},
                )
                assert err.isError and "request_id" in err.content[0].text

    asyncio.run(talk())
    assert (tmp_path / "runs/operations.jsonl").is_file()


def test_checkpoint_no_duplicate_and_stale_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))

    class Host:
        calls = []

        def call(self, op, args, request_id):
            self.calls.append(request_id)
            return {"source": "test_fixture", "bpm": args["bpm"]}

    host = Host()
    steps = [Step(operation="set_tempo", args={"bpm": 128})]
    assert run_workflow(host, steps, "one", "job")["status"] == "preview"
    assert run_workflow(host, steps, "one", "job", False)["status"] == "verified"
    assert run_workflow(host, steps, "one", "job", False)["source"] == "cached_receipt"
    assert len(host.calls) == 1
    with pytest.raises(ValueError):
        run_workflow(host, steps, "other", "job", False)


def test_unknown_delivery_stops_before_next_step(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))

    class Lost:
        def call(self, *args, **kwargs):
            raise TimeoutError("reply lost")

    steps = [Step(operation="set_transport", args={"action": "play"})] * 2
    with pytest.raises(TimeoutError):
        run_workflow(Lost(), steps, "one", "run", False)
    with pytest.raises(RuntimeError, match="OUTCOME_UNKNOWN"):
        run_workflow(Lost(), steps, "one", "run", False)


def test_generated_projects_stay_in_flp(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    expected = tmp_path / "flp" / "song"
    for folder in ("song", "flp/song", expected):
        assert generated_project_folder(folder) == expected
    for folder in ("", "flp", "../song", tmp_path / "song"):
        with pytest.raises(ValueError):
            generated_project_folder(folder)


def test_copy_no_clobber(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    source = tmp_path / "test.flp"
    source.write_bytes(b"FLhd")
    assert new_copy("test.flp", "new.flp")["sha256"]
    with pytest.raises(FileExistsError):
        new_copy("test.flp", "new.flp")
    with pytest.raises(ValueError):
        new_copy("test.flp", "../other.flp")
