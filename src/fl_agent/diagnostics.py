"""Connection checks and a local stdio smoke test for the diagnostic CLI."""

import os
from pathlib import Path

from . import protocol
from .bridge import Bridge, BridgeError, _port_index
from .projects import digest


async def offline_report() -> dict:
    """Check the actual stdio handshake and offline operations without opening MIDI ports."""
    import json
    import sys
    from importlib.util import find_spec

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from .effector_preview import effector_binary
    from .vst_probe import VstError

    params = StdioServerParameters(
        command=sys.executable, args=["-m", "fl_agent.cli", "serve"], env=dict(os.environ)
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tools = {t.name for t in (await client.list_tools()).tools}

            async def call(name, args):
                reply = await client.call_tool(name, args)
                if reply.isError:
                    raise RuntimeError(reply.content[0].text)
                return (reply.structuredContent or json.loads(reply.content[0].text))["data"]

            preview = await call("generate_house_project", {"folder": "SmokeTest", "kind": "short",
                                                            "dry_run": True})
            presets = await call("list_effector_presets", {})
            plan = await call("compose_session", {"arrangement": "piano"})
            required = {"capture_mixer_snapshot", "compare_mixer_snapshots", "preview_mixer_edits",
                        "apply_mixer_edits", "list_instruments", "render_instrument_score", "audition_effector_preset"}
    try:
        binary = str(effector_binary())
    except VstError:
        binary = None
    return {
        "mode": "offline",
        "ok": preview["status"] == "preview" and required <= tools and bool(plan["tracks"]["Keys"]),
        "missing_tools": sorted(required - tools),
        "piano_notes": len(plan["tracks"]["Keys"]),
        "tool_count": len(tools),
        "preview_seconds": preview["timing"]["score_seconds"],
        "preset_count": presets["count"],
        "invalid_presets": presets["invalid"],
        "optional": {"pedalboard_installed": find_spec("pedalboard") is not None,
                     "effector_vst3": binary},
    }


def _settings():
    override = os.getenv("FL_AGENT_USER_DATA")
    if override:
        return Path(override) / "Settings"
    documents = Path.home() / "Documents"
    if os.name == "nt":
        from ctypes import create_unicode_buffer, windll

        folder = create_unicode_buffer(32768)
        if windll.shell32.SHGetFolderPathW(None, 5, None, 0, folder) == 0:
            documents = Path(folder.value)
    return documents / "Image-Line/FL Studio/Settings"


def _comparison(installed, source):
    try:
        installed_hash = digest(installed)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    try:
        return "match" if installed_hash == digest(source) else "different"
    except OSError:
        return "source_unavailable"


def connection_report(bridge: Bridge) -> dict:
    """Only a fresh, ready FL Studio Agent reply establishes a live connection."""
    expected = {"in": bridge.in_name, "out": bridge.out_name}
    advice = []
    report = {"live": False, "mixer_ready": False, "expected_ports": expected, "recommendations": advice}
    try:
        reply = bridge.call("ping")
        report["controller"] = reply
        if reply.get("controller") != "FL Studio Agent" or reply.get("protocol") != protocol.VERSION:
            advice.append("Check the FL Studio Agent controller and protocol versions.")
        elif reply.get("ready") is not True:
            advice.append("Wait for FL Studio to finish loading, then retry.")
        elif reply.get("api_version", 38) < 38:
            advice.append("Update FL Studio to a version supporting MIDI scripting API 38 or later.")
        else:
            report["live"] = True
            report["mixer_ready"] = reply.get("mixer_batches") == 1
            if not report["mixer_ready"]:
                advice.append("The running controller lacks mixer snapshots and guarded edits. "
                              "Sync scripts with scripts/Install.ps1 and reload the FL Studio Agent controller.")
    except BridgeError as exc:
        report["controller"] = {"code": exc.code, "message": str(exc), "details": exc.details}
        if exc.code == "MIDI_BACKEND_UNAVAILABLE":
            advice.append("Install python-rtmidi in the MCP server's Python environment.")
        elif exc.code != "MIDI_PORT_UNAVAILABLE":
            advice.append(
                f"In FL MIDI settings enable input '{bridge.out_name}' with FL Studio Agent "
                f"and output '{bridge.in_name}' on the same port number."
            )

    try:
        import rtmidi

        # Enumeration does not call open_port. The server's bridge owns the only
        # open pair, including after a successful diagnostic ping.
        ports = {"in": rtmidi.MidiIn().get_ports(), "out": rtmidi.MidiOut().get_ports()}
    except Exception as exc:
        report["port_error"] = str(exc)
    else:
        report["ports"] = ports
        report["port_status"] = status = {}
        for direction, name in expected.items():
            try:
                _port_index(ports[direction], name)
                status[direction] = "unique"
            except BridgeError as exc:
                if exc.details["matches"]:
                    status[direction] = "ambiguous"
                    advice.append(
                        f"Rename duplicate '{name}' ports or set FL_AGENT_MIDI_{direction.upper()} "
                        "to a unique device name."
                    )
                else:
                    status[direction] = "missing"
                    advice.append(f"Start loopMIDI and create or enable '{name}'.")

    root = Path(__file__).resolve().parents[2]
    settings = _settings()
    files = {
        "Hardware/FLAgent/device_FLAgent.py": root / "controller/FLAgent/device_FLAgent.py",
        "Hardware/FLAgent/fl_agent_mixer.py": root / "controller/FLAgent/fl_agent_mixer.py",
        "Hardware/FLAgent/fl_agent_protocol.py": Path(protocol.__file__),
        "Piano roll scripts/Agent Score.pyscript": root / "piano_roll/Agent Score.pyscript",
    }
    report["settings"] = str(settings)
    report["scripts"] = {Path(k).name: _comparison(settings / k, v) for k, v in files.items()}
    if any(s in ("missing", "different") for s in report["scripts"].values()):
        advice.append(
            "Verify the FL user data folder, then sync scripts with scripts/Install.ps1 "
            "-UserData <FL user data folder>."
        )
    return report
