import asyncio
import json
from pathlib import Path
import shutil
import sys
import tomllib
from types import SimpleNamespace

import pytest

from fl_agent import cli, protocol
from fl_agent.bridge import Bridge, BridgeError
from fl_agent.diagnostics import connection_report, offline_report


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_cli_prints_config_for_the_actual_venv_and_workspace(client, tmp_path, monkeypatch, capsys):
    folder = tmp_path / "Keys Studio 乐器"
    folder.mkdir()
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(folder))
    monkeypatch.setenv("FL_AGENT_SOUND_KIT", "private-library.json")
    monkeypatch.setenv("API_KEY", "never-echo")
    monkeypatch.setattr(sys, "argv", ["fl-agent", "config", client])
    assert cli.main() == 0
    raw = capsys.readouterr().out
    assert "never-echo" not in raw and "private-library" not in raw
    servers = tomllib.loads(raw)["mcp_servers"] if client == "codex" else json.loads(raw)["mcpServers"]
    entry = servers["fl-agent"]
    assert entry["command"] == sys.executable
    assert entry["args"] == ["-m", "fl_agent.cli", "serve"]
    assert entry["env"] == {"FL_AGENT_WORKSPACE": str(folder.resolve())}
    assert not list(folder.iterdir())


def test_offline_stdio_needs_neither_midi_nor_templates(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_TEMPLATES", str(tmp_path / "missing"))
    monkeypatch.setenv("EFFECTOR_VST3_BINARY", str(tmp_path / "missing.vst3"))
    report = asyncio.run(offline_report())
    assert report["mode"] == "offline" and report["ok"]
    assert report["tool_count"] > 0 and report["preview_seconds"] == 15
    assert not report["missing_tools"] and report["piano_notes"] == 116
    assert report["preset_count"] >= 25 and not report["invalid_presets"]
    assert not report["optional"]["effector_vst3"]
    assert not (tmp_path / "flp").exists()


@pytest.fixture
def ports(monkeypatch, tmp_path):
    monkeypatch.setenv("FL_AGENT_USER_DATA", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    available = {"in": [], "out": ["Microsoft GS Wavetable Synth 0"]}
    devices = SimpleNamespace(
        MidiIn=lambda **kwargs: SimpleNamespace(get_ports=lambda: available["in"]),
        MidiOut=lambda: SimpleNamespace(get_ports=lambda: available["out"]),
    )
    monkeypatch.setitem(sys.modules, "rtmidi", devices)
    return available


def test_no_synth_fallback_and_both_missing_ports(ports, tmp_path):
    report = connection_report(Bridge())
    assert not report["live"]
    assert report["controller"]["code"] == "MIDI_PORT_UNAVAILABLE"
    assert report["ports"] == ports
    assert report["port_status"] == {"in": "missing", "out": "missing"}
    for name in ("FL Agent Commands", "FL Agent Replies"):
        assert any(name in item for item in report["recommendations"])
    assert report["scripts"]["Agent Score.pyscript"] == "missing"
    assert not (tmp_path / "Settings").exists()


def test_two_replies_and_custom_output(ports, monkeypatch):
    ports.update({"in": ["Reply 1", "Reply 2"], "out": ["Send 3"]})
    monkeypatch.setenv("FL_AGENT_MIDI_OUT", "Send")
    monkeypatch.setenv("FL_AGENT_MIDI_IN", "Reply")
    report = cli.diagnose()
    assert not report["live"]
    assert report["expected_ports"] == {"in": "Reply", "out": "Send"}
    assert report["port_status"] == {"in": "ambiguous", "out": "unique"}
    assert any("FL_AGENT_MIDI_IN" in item for item in report["recommendations"])


@pytest.mark.parametrize("response, live", [("timeout", False), ("loading", False),
                                            ("other", False), ("ready", True)])
def test_mcp_reuses_bridge_and_checks_ping(ports, monkeypatch, tmp_path, response, live):
    from fl_agent import server

    ports.update({"in": ["FL Agent Replies 1"], "out": ["FL Agent Commands 2"]})
    bridge = Bridge()
    monkeypatch.setattr(server, "bridge", bridge)
    calls = []

    def exchange(op, args, request_id):
        calls.append(op)
        if response == "timeout":
            raise BridgeError("MIDI_TIMEOUT", "Timed out")
        return {"controller": "Other" if response == "other" else "FL Studio Agent",
                "protocol": protocol.VERSION, "ready": response != "loading"}

    monkeypatch.setattr(bridge, "_exchange", exchange)
    hardware = tmp_path / "Settings/Hardware/FLAgent"
    hardware.mkdir(parents=True)
    (hardware / "device_FLAgent.py").write_bytes(b"older version")
    shutil.copyfile(protocol.__file__, hardware / "fl_agent_protocol.py")
    piano = tmp_path / "Settings/Piano roll scripts/Agent Score.pyscript"
    piano.parent.mkdir()
    shutil.copyfile(Path(__file__).parents[1] / "piano_roll/Agent Score.pyscript", piano)
    assert "diagnose_connection" in {t.name for t in asyncio.run(server.mcp.list_tools())}
    report = server.diagnose_connection()
    assert report["live"] is live
    assert not report["mixer_ready"]
    assert calls == ["ping"]
    assert report["scripts"] == {"device_FLAgent.py": "different",
                                 "fl_agent_mixer.py": "missing",
                                 "fl_agent_protocol.py": "match", "Agent Score.pyscript": "match"}
    if response == "timeout":
        assert any("same port number" in line for line in report["recommendations"])


def test_actual_controller_reports_mixer_capability_and_minimum_api(ports, bridged):
    bridge, host, _ = bridged
    report = connection_report(bridge)
    assert report["live"] and report["mixer_ready"]
    host.general.getVersion = lambda: 37
    report = connection_report(bridge)
    assert not report["live"] and not report["mixer_ready"]
    assert any("API 38" in line for line in report["recommendations"])


def test_optional_backend_absent(ports, monkeypatch):
    monkeypatch.setitem(sys.modules, "rtmidi", None)
    report = connection_report(Bridge())
    assert not report["live"]
    assert report["controller"]["code"] == "MIDI_BACKEND_UNAVAILABLE"
    assert "port_error" in report


def test_does_not_reopen_or_close_live_ports(ports):
    ports.update({"in": ["FL Agent Replies 1"], "out": ["FL Agent Commands 2"]})
    bridge = Bridge()
    responses = []

    def reply(packet):
        parsed = protocol.parse(bytes(packet), protocol.REQUEST)
        request = protocol.Receiver().feed(parsed)
        assert request["op"] == "ping"
        response = {"id": request["id"], "v": protocol.VERSION, "ok": True,
                    "data": {"ready": True, "controller": "FL Studio Agent",
                             "protocol": protocol.VERSION}}
        responses.extend(protocol.frames(response, parsed[0], protocol.RESPONSE))

    # No open_port or close_port methods. A fresh MIDI connection would fail.
    bridge._out = sender = SimpleNamespace(send_message=reply)
    bridge._in = receiver = SimpleNamespace(get_message=lambda: (responses.pop(0), 0.0))
    assert connection_report(bridge)["live"]
    assert bridge._in is receiver and bridge._out is sender
