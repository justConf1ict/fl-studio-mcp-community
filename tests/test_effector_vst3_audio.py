"""End-to-end headless VST3 audio tests loading real EffectorIsCode.vst3 via pedalboard."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys

import numpy as np
import pytest
import soundfile as sf

from fl_agent import effector_tools
from fl_agent.audio import analyze_audio
from fl_agent.effector_preview import audition_effector_preset
from fl_agent.vst_probe import VstError

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VST3_BINARY = (
    REPO_ROOT
    / "effector_is_code"
    / "build"
    / "EffectorIsCode_artefacts"
    / "Release"
    / "VST3"
    / "EffectorIsCode.vst3"
    / "Contents"
    / "x86_64-win"
    / "EffectorIsCode.vst3"
)
CONFIGURED_VST3_BINARY = os.environ.get("EFFECTOR_VST3_BINARY")
VST3_BUNDLE = Path(CONFIGURED_VST3_BINARY) if CONFIGURED_VST3_BINARY else DEFAULT_VST3_BINARY
SKIP_UNBUILT_VST3 = pytest.mark.skipif(
    not CONFIGURED_VST3_BINARY and not VST3_BUNDLE.is_file(),
    reason="EffectorIsCode.vst3 not built yet",
)
FACTORY_PRESETS = sorted((REPO_ROOT / "presets/effector_is_code").glob("*.json"))

GAIN_CMAJOR = """\
processor HeadlessGain
{
    input stream float<2> in;
    output stream float<2> out;
    input event float gainDb [[ name: "Gain", min: -24.0, max: 12.0, init: 6.0206, unit: "dB" ]];
    float g = 2.0f;
    event gainDb (float v) { g = std::levels::dBtoGain (v); }
    void main()
    {
        loop
        {
            out <- in * g;
            advance();
        }
    }
}
"""

FAULTY_EXPLOSION_CMAJOR = """\
processor UnsafeExplosion
{
    input stream float<2> in;
    output stream float<2> out;
    int counter = 0;
    void main()
    {
        loop
        {
            float zero = 0.0f;
            float bad = (counter % 32 == 0) ? (zero / zero) : 500.0f;
            out <- in * bad;
            counter++;
            advance();
        }
    }
}
"""


def _tone_magnitude(signal_1d: np.ndarray, sample_rate: int, target_hz: float) -> float:
    n = len(signal_1d)
    window = np.hanning(n)
    spec = np.abs(np.fft.rfft(signal_1d * window))
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    idx = int(np.argmin(np.abs(freqs - target_hz)))
    return float(spec[idx])


@pytest.fixture(scope="module")
def pedalboard_host():
    if CONFIGURED_VST3_BINARY:
        import pedalboard

        assert VST3_BUNDLE.is_file(), f"Missing configured VST3 binary: {VST3_BUNDLE}"
    else:
        pedalboard = pytest.importorskip("pedalboard")

    assert VST3_BUNDLE.with_name("CmajPerformer.dll").is_file(), "VST3 bundle lacks CmajPerformer.dll"
    return pedalboard


@SKIP_UNBUILT_VST3
def test_master_glue_preserves_audition_level(tmp_path, monkeypatch, pedalboard_host):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("EFFECTOR_VST3_BINARY", str(VST3_BUNDLE.resolve()))
    rate = 44100
    t = np.arange(3 * rate) / rate
    bed = .12 * np.sin(2 * np.pi * 220 * t) + .07 * np.sin(2 * np.pi * 659 * t)
    beat = .36 * np.sin(2 * np.pi * 60 * t) * np.exp(-24 * (t % .5))
    sf.write(tmp_path / "bus.wav", np.column_stack([bed + beat, .9 * bed + beat]), rate)
    result = audition_effector_preset("neo_fusion_master_glue", "bus.wav", "glue.wav")
    # A bus preset should not win a comparison by adding 5 dB to the master.
    assert abs(result["after_minus_before"]["integrated_lufs"]) < 1.0
    assert result["after_minus_before"]["true_peak_estimate_dbtp"] < .5
    assert result["after_minus_before"]["crest_factor_db"] > -2.5


@SKIP_UNBUILT_VST3
def test_real_vst3_multi_instance_dsp_safety(tmp_path, monkeypatch, pedalboard_host):
    disc = tmp_path / "instances"
    disc.mkdir()
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(disc))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(REPO_ROOT))

    sr = 48000
    t = np.arange(sr // 2, dtype=np.float32) / sr  # 0.5 s stereo signal
    dual_tone = (0.18 * np.sin(2 * np.pi * 220.0 * t) + 0.18 * np.sin(2 * np.pi * 8000.0 * t)).astype(
        np.float32
    )
    stereo_in = np.vstack([dual_tone, dual_tone])

    # Load Track 1 first so we map its instance_id deterministically, then Track 2
    plug_track1 = pedalboard_host.load_plugin(str(VST3_BUNDLE))
    plug_track2 = None
    plug_track3 = None

    try:
        listed1 = effector_tools.list_effector_instances()
        assert listed1["count"] == 1
        id1 = listed1["instances"][0]["instance_id"]

        plug_track2 = pedalboard_host.load_plugin(str(VST3_BUNDLE))
        listed2 = effector_tools.list_effector_instances()
        assert listed2["count"] == 2
        id2 = next(i["instance_id"] for i in listed2["instances"] if i["instance_id"] != id1)
        assert id1 != id2

        # Deploy different Cmajor effects to Track 1 and Track 2
        gain_manifest = {
            "effect_name": "Track1 Gain",
            "subtitle": "Bass bus",
            "theme": "mint",
            "visualizer": "spectrum",
            "groups": {"gainDb": "Output"},
        }
        gain_label = "Insert 1 · Bass"
        d1 = effector_tools.deploy_effector_code(
            id1,
            GAIN_CMAJOR,
            ui_manifest=gain_manifest,
            label=gain_label,
        )
        d2 = effector_tools.deploy_effector_code(
            id2,
            effector_tools.get_cmajor_dsp_guide()["cmajor_code"],
            ui_manifest={"effect_name": "Track2 Filter", "theme": "sky", "visualizer": "spectrum"},
            label="Insert 2 · Pad",
        )
        assert d1["compiled"] is True
        assert d2["compiled"] is True

        # Process real audio through both instances
        out1 = plug_track1(stereo_in, sr)
        out2 = plug_track2(stereo_in, sr)

        # Skip first 2048 samples so 15 ms crossfade settles
        tail_in = stereo_in[0, 2048:]
        tail_1 = out1[0, 2048:]
        tail_2 = out2[0, 2048:]

        # Track 1: +6 dB gain (~2.0x RMS)
        rms_in = float(np.sqrt(np.mean(tail_in**2)))
        rms_1 = float(np.sqrt(np.mean(tail_1**2)))
        assert 1.85 <= (rms_1 / rms_in) <= 2.15

        # Track 2: 500 Hz 2-pole low-pass strongly attenuates 8000 Hz relative to 220 Hz
        low_in = _tone_magnitude(tail_in, sr, 220.0)
        high_in = _tone_magnitude(tail_in, sr, 8000.0)
        low_2 = _tone_magnitude(tail_2, sr, 220.0)
        high_2 = _tone_magnitude(tail_2, sr, 8000.0)
        assert low_2 > 0.5 * low_in
        assert high_2 < 0.05 * high_in  # > 26 dB attenuation at 8 kHz!

        # Live parameter update on Track 1 (-6 dB => ~0.5x RMS)
        effector_tools.set_effector_params(id1, params={"gainDb": -6.0206})
        out1_atten = plug_track1(stereo_in, sr)
        rms_atten = float(np.sqrt(np.mean(out1_atten[0, 2048:] ** 2)))
        assert 0.42 <= (rms_atten / rms_in) <= 0.58

        # Invalid Cmajor code returns structured diagnostics and keeps Track 1 working
        bad = effector_tools.deploy_effector_code(id1, "processor Broken { ??? }")
        assert bad["compiled"] is False
        assert len(bad["diagnostics"]) >= 1
        out1_after_bad = plug_track1(stereo_in, sr)
        rms_after_bad = float(np.sqrt(np.mean(out1_after_bad[0, 2048:] ** 2)))
        assert 0.42 <= (rms_after_bad / rms_in) <= 0.58

        # Restore the host's saved state without redeploying the patch.
        effector_tools.set_effector_params(id1, params={"gainDb": 6.0206}, mix=0.375, bypass=True)
        saved_state = plug_track1.raw_state
        assert len(saved_state) > 32
        plug_track3 = pedalboard_host.load_plugin(str(VST3_BUNDLE))
        plug_track3.raw_state = saved_state
        recalled_ids = {item["instance_id"] for item in effector_tools.list_effector_instances()["instances"]}
        (recalled_id,) = recalled_ids - {id1, id2}
        recalled = effector_tools.get_effector_instance(recalled_id)
        assert recalled["label"] == gain_label
        assert recalled["cmajor_code"] == GAIN_CMAJOR
        assert {key: recalled["ui_manifest"][key] for key in gain_manifest} == gain_manifest
        assert recalled["mix"] == pytest.approx(0.375)
        assert recalled["bypass"] is True

        bypassed = plug_track3(stereo_in, sr)
        bypass_rms = float(np.sqrt(np.mean(bypassed[0, 2048:] ** 2)))
        assert bypass_rms / rms_in == pytest.approx(1.0, abs=0.025)
        effector_tools.set_effector_params(recalled_id, bypass=False)
        out3 = plug_track3(stereo_in, sr)
        rms_3 = float(np.sqrt(np.mean(out3[0, 2048:] ** 2)))
        assert rms_3 / rms_in == pytest.approx(1.375, abs=0.05)

        # Malicious NaN + 500x gain explosion must remain finite and <= +6 dBFS (2.0)
        effector_tools.set_effector_params(id1, mix=1.0, bypass=False)
        d_unsafe = effector_tools.deploy_effector_code(id1, FAULTY_EXPLOSION_CMAJOR)
        assert d_unsafe["compiled"] is True
        out_safe = plug_track1(stereo_in, sr)
        assert np.all(np.isfinite(out_safe))
        assert float(np.max(np.abs(out_safe))) <= 2.01
        st1 = effector_tools.get_effector_instance(id1)
        assert st1["safety_faults"] > 0

    finally:
        del plug_track1
        if plug_track2 is not None:
            del plug_track2
        if plug_track3 is not None:
            del plug_track3


def test_factory_preset_metadata():
    guide = effector_tools.get_cmajor_dsp_guide()
    assert FACTORY_PRESETS
    for path in FACTORY_PRESETS:
        preset = json.loads(path.read_text(encoding="utf-8"))
        assert preset["slug"] == path.stem and preset.get("version") == 1, path
        assert 0 <= preset["mix"] <= 1, path
        ui = preset["ui_manifest"]
        assert ui["effect_name"] and ui["theme"] in guide["themes"], path
        assert ui["visualizer"] in guide["visualizers"], path
        controls = preset["param_values"].keys()
        assert 0 < len(controls) <= guide["max_params"], path
        assert ui.get("groups", {}).keys() <= controls, path
        for pad in ui.get("xy_pads", []):
            assert {pad["x"], pad["y"]} <= controls and pad["x"] != pad["y"], path


def test_audition_rejects_unsafe_paths_and_windows_before_loading_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("EFFECTOR_VST3_BINARY", str(tmp_path / "absent.vst3"))
    sf.write(tmp_path / "dry.wav", np.zeros(48000), 48000)
    args = ("warm_tape_saturator", "dry.wav")
    with pytest.raises(VstError) as existing:
        audition_effector_preset(*args, "dry.wav")
    assert existing.value.code == "OUTPUT_EXISTS_OR_INVALID"
    for output, extra in [("../outside.wav", {}), ("a.wav", {"comparison_wav": "a.wav"}),
                          ("a.wav", {"end_seconds": 0.1}), ("a.wav", {"mix": 1.5})]:
        with pytest.raises(ValueError):
            audition_effector_preset(*args, output, **extra)
    with pytest.raises(VstError) as missing:
        audition_effector_preset(*args, "a.wav")
    assert missing.value.code == "EFFECTOR_NOT_FOUND"
    assert not (tmp_path / "a.wav").exists()


@SKIP_UNBUILT_VST3
def test_real_stdio_effector_comparison(tmp_path, pedalboard_host):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    live = tmp_path / "live"
    live.mkdir()
    sentinel = live / "untouched.json"
    sentinel.write_text('{"instance_id":"untouched","port":1,"pid":9999999,"token":"dummy"}')
    rate = 44100
    t = np.arange(3 * rate) / rate
    dry = tmp_path / "lead.wav"
    sf.write(dry, 0.12 * np.sin(2 * np.pi * 440 * t), rate, subtype="FLOAT")
    original = dry.read_bytes()

    async def talk():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "fl_agent.cli", "serve"],
            env=dict(os.environ, FL_AGENT_WORKSPACE=str(tmp_path), EFFECTOR_DISCOVERY_DIR=str(live),
                     EFFECTOR_VST3_BINARY=str(VST3_BUNDLE.resolve())),
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                args = {"path": "lead.wav", "name": "warm_tape_saturator", "start_seconds": 0.5,
                        "end_seconds": 2.5, "output_wav": "wet.wav", "comparison_wav": "ab.wav",
                        "mix": 0.8, "params": {"tone": 6000}}
                reply = await client.call_tool("audition_effector_preset", args)
                assert not reply.isError, reply.content
                failed = await client.call_tool("audition_effector_preset", {
                    **args, "params": {"no_such_knob": 1}, "output_wav": "bad.wav", "comparison_wav": None,
                })
                assert failed.isError and "PARAMETER_UNAVAILABLE" in failed.content[0].text
                return (reply.structuredContent or json.loads(reply.content[0].text))["data"]

    result = asyncio.run(talk())
    assert result["source"] == "isolated_effector_vst3"
    assert result["mix"] == pytest.approx(0.8)
    assert result["params"]["tone"] == pytest.approx(6000)
    assert result["audio"]["sha256"] == hashlib.sha256((tmp_path / "wet.wav").read_bytes()).hexdigest()
    assert result["audio"]["frames"] == 2 * rate
    assert result["after_minus_before"]["integrated_lufs"] > 0.5
    assert result["comparison"]["processed_start_seconds"] == 2.5
    ab, actual_rate = sf.read(tmp_path / "ab.wav")
    assert actual_rate == rate and ab.shape == (int(4.5 * rate), 2)
    assert not np.any(ab[2 * rate:int(2.5 * rate)])
    lufs = lambda a, b: analyze_audio(tmp_path / "ab.wav", "loudness", a, b)["loudness"]["integrated_lufs"]
    assert abs(lufs(0, 2) - lufs(2.5, 4.5)) < 0.1
    assert dry.read_bytes() == original and not (tmp_path / "bad.wav").exists()
    assert list(live.iterdir()) == [sentinel]
    assert not list((tmp_path / "runs").glob("vst-*"))


@SKIP_UNBUILT_VST3
@pytest.mark.parametrize("sample_rate", [32000, 44100, 48000, 96000])
def test_factory_presets_render_without_large_sample_steps(
    sample_rate, tmp_path, monkeypatch, pedalboard_host
):
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(REPO_ROOT))

    time = np.arange(3 * sample_rate) / sample_rate
    freqs = np.array([[73, 137], [109, 211]])
    stereo = (0.1 * np.sin(2 * np.pi * freqs[..., None] * time).sum(axis=1)).astype(np.float32)

    plugin = pedalboard_host.load_plugin(str(VST3_BUNDLE))
    try:
        instance_id = effector_tools.list_effector_instances()["instances"][0]["instance_id"]
        for path in FACTORY_PRESETS:
            slug = path.stem
            preset = json.loads(path.read_text(encoding="utf-8"))
            loaded = effector_tools.load_effector_preset(instance_id, slug)
            assert loaded["compiled"], f"{slug}: {loaded}"
            rendered = plugin(stereo, sample_rate, buffer_size=257)
            state = effector_tools.get_effector_instance(instance_id)

            assert np.isfinite(rendered).all(), slug
            assert 0.001 < np.max(np.abs(rendered)) <= 1.0, slug
            assert state["safety_faults"] == 0, slug
            assert state["effect_name"] == preset["ui_manifest"]["effect_name"], slug
            assert state["mix"] == pytest.approx(preset["mix"]), slug
            assert {p["id"]: p["value"] for p in state["params"]} == pytest.approx(
                preset["param_values"], abs=1e-4
            ), slug
            assert state["ui_manifest"]["xy_pads"] == preset["ui_manifest"].get("xy_pads", []), slug

            # Exclude startup so this measures steady-state modulation and wrap points.
            peak_step = np.max(np.abs(np.diff(rendered[:, sample_rate // 4 :], axis=1)))
            assert peak_step < 0.065, f"{slug}: sample step {peak_step:.5f}"
    finally:
        del plugin


@SKIP_UNBUILT_VST3
def test_tape_gestures_and_clean_vocal_gain(tmp_path, monkeypatch, pedalboard_host):
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(REPO_ROOT))
    sr = 48000
    time = np.arange(4 * sr) / sr
    signal = (0.20 * np.sin(2 * np.pi * 109.5 * time + 1.0)).astype(np.float32)
    stereo = np.vstack([signal, 2 * signal])
    plugin = pedalboard_host.load_plugin(str(VST3_BUNDLE))
    try:
        instance_id = effector_tools.list_effector_instances()["instances"][0]["instance_id"]
        for mode in range(1, 5):
            loaded = effector_tools.load_effector_preset(instance_id, "lemon_tree_tape_rewind")
            assert loaded["compiled"]
            effector_tools.set_effector_params(
                instance_id, params={"bpm": 60, "chance": 100, "modeSel": mode, "rewindSpd": 2.2}
            )
            rendered = plugin(stereo, sr, buffer_size=257)
            peak_step = np.max(np.abs(np.diff(rendered[:, sr // 4 :], axis=1)))
            assert peak_step < 0.065, (mode, peak_step)
            assert np.mean(np.abs(rendered - stereo)) > 0.025, mode

        loaded = effector_tools.load_effector_preset(instance_id, "neo_soul_vocal_strip")
        assert loaded["compiled"]
        effector_tools.set_effector_params(
            instance_id, params={"compAmt": 0, "warmth": 0, "airSheen": 0, "deHarsh": 0, "outGain": 1}
        )
        left, right = plugin(stereo, sr, buffer_size=257)
        np.testing.assert_allclose(right[sr:], 2 * left[sr:], atol=1e-5)
    finally:
        del plugin


@SKIP_UNBUILT_VST3
def test_warm_tape_cutoff_stays_below_nyquist(tmp_path, monkeypatch, pedalboard_host):
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(REPO_ROOT))

    sample_rate = 32000
    time = np.arange(sample_rate // 2) / sample_rate
    signal = (0.1 * np.sin(2 * np.pi * 10000 * time)).astype(np.float32)
    stereo = np.vstack([signal, signal])

    plugin = pedalboard_host.load_plugin(str(VST3_BUNDLE))
    try:
        instance_id = effector_tools.list_effector_instances()["instances"][0]["instance_id"]
        loaded = effector_tools.load_effector_preset(instance_id, "warm_tape_saturator")
        assert loaded["compiled"], loaded

        def render_tone(cutoff):
            effector_tools.set_effector_params(instance_id, params={"tone": cutoff})
            return plugin(stereo, sample_rate)[:, sample_rate // 4 :]

        capped = render_tone(sample_rate * 0.45)
        above_nyquist = render_tone(18000)
        np.testing.assert_allclose(above_nyquist, capped, atol=1e-5)
        assert np.linalg.norm(render_tone(1200)) < np.linalg.norm(capped) * 0.5
    finally:
        del plugin
