from pathlib import Path
import struct
import os

import pytest

from fl_agent.vst_probe import VstError, _binary, _identify, _labs_metadata, _midi, probe_vst


def _chunk(xml):
    payload = b"VstW" + xml
    offset = 48 + len(payload)
    return (b"VST3" + bytes(36) + struct.pack("<Q", offset) + payload
            + b"List" + struct.pack("<I4sQQ", 1, b"Comp", 48, len(payload)))


def test_labs_meta_is_whitelisted_and_requires_authoritative_names():
    xml = b'<?xml version="1.0"?><Labs><META family="Organic Textures" name="Thunder" /><UI private="Soft Piano" /></Labs>'
    preset = _chunk(xml)
    assert _labs_metadata(preset) == {"family": "Organic Textures", "name": "Thunder"}
    instance = type("Plugin", (), {"name": "LABS", "preset_data": preset})()
    with pytest.raises(VstError) as err:
        _identify(instance, "Soft Piano")
    assert err.value.code == "PRESET_UNVERIFIED"
    for invalid in [preset[:-5], b"<META name='Soft Piano'/>", b"VST3" + bytes(20)]:
        assert _labs_metadata(invalid) == {}


def test_midi_validation_sorted_and_bounded():
    msgs, duration = _midi([{"pitch": 67, "velocity": 90, "start": 1, "duration": 0.5},
                            {"pitch": 67, "velocity": 80, "start": 0, "duration": 1}])
    assert duration == 2.5
    assert msgs[1] == (bytes([0x80, 67, 0]), 1)
    assert msgs[2] == (bytes([0x90, 67, 90]), 1)
    with pytest.raises(VstError):
        _midi([{"pitch": 65, "velocity": 0, "start": 0, "duration": 1}])


def test_only_installed_binary_and_supported_preset(tmp_path, monkeypatch):
    root = tmp_path / "installed"
    plugin = root / "Trial.vst3/Contents/x86_64-win/Trial.vst3"
    plugin.parent.mkdir(parents=True)
    plugin.write_bytes(b"fixture")
    monkeypatch.setenv("FL_AGENT_VST3_ROOTS", str(root))
    assert _binary(root / "Trial.vst3") == str(plugin)
    outside = tmp_path / "elsewhere.vst3"
    outside.write_bytes(b"fixture")
    with pytest.raises(VstError):
        _binary(outside)
    with pytest.raises(VstError) as err:
        probe_vst(str(plugin), preset="Soft Piano.zpreset")
    assert err.value.code == "NATIVE_BROWSER_REQUIRED"


def test_worker_never_inherits_mcp_streams_and_reports_timeout_stage(tmp_path, monkeypatch):
    import subprocess
    from fl_agent import vst_probe
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(vst_probe, "_binary", lambda path: "test-plugin")

    def timeout(argv, **kwargs):
        assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        (Path(argv[-1]) / "stage.txt").write_text("loading_plugin", encoding="ascii")
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(VstError) as err:
        probe_vst("test-plugin", output_wav="attempt.wav", timeout=2)
    assert err.value.code == "VST_TIMEOUT"
    assert err.value.details == {"last_stage": "loading_plugin", "seconds": 2}
    assert not (tmp_path / "attempt.wav").exists()


@pytest.mark.live
@pytest.mark.skipif(not os.getenv("FL_AGENT_TEST_LABS_VST3"), reason="requires opted-in installed LABS VST3")
def test_real_stdio_labs_parameter_and_audio(tmp_path):
    import asyncio
    import json
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    import soundfile as sf

    async def work():
        params = StdioServerParameters(command=sys.executable, args=["-m", "fl_agent.cli", "serve"],
                                       env=dict(os.environ, FL_AGENT_WORKSPACE=str(tmp_path)))
        async with stdio_client(params) as (recv, send):
            async with ClientSession(recv, send) as session:
                await session.initialize()
                reply = await session.call_tool("probe_vst", {
                    "plugin": os.environ["FL_AGENT_TEST_LABS_VST3"], "query": "expression",
                    "changes": {"expression": 0.75}, "output_wav": "LabsMcpCheck.wav", "timeout": 60})
                assert not reply.isError, reply.content
                return (reply.structuredContent or json.loads(reply.content[0].text))["data"]
    result = asyncio.run(work())
    assert result["name"] == "LABS" and result["changes_readback"][0]["value"] == pytest.approx(0.75)
    data, rate = sf.read(tmp_path / "LabsMcpCheck.wav")
    assert rate == 44100 and len(data) == result["audio"]["frames"] and abs(data).max() > 1e-7
