"""Audition an EffectorIsCode patch in a disposable VST3 host."""

from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import soundfile as sf

from . import audio, effector_tools, vst_probe
from .projects import local
from .vst_probe import VstError


def effector_binary() -> Path:
    """Only the server configuration or a known bundle can select the native binary."""
    configured = os.getenv("EFFECTOR_VST3_BINARY")
    if configured:
        candidates = [Path(configured)]
    else:
        root = Path(__file__).resolve().parents[2]
        folders = [root / "effector_is_code/build/EffectorIsCode_artefacts/Release/VST3"]
        if os.getenv("LOCALAPPDATA"):
            folders.append(Path(os.environ["LOCALAPPDATA"]) / "Programs/Common/VST3")
        folders.append(Path(os.getenv("CommonProgramFiles", "C:/Program Files/Common Files")) / "VST3")
        candidates = [p / "EffectorIsCode.vst3" for p in folders]
    for path in candidates:
        if path.is_dir():
            path = path / "Contents/x86_64-win/EffectorIsCode.vst3"
        if (path.name.lower() == "effectoriscode.vst3" and path.is_file()
                and path.with_name("CmajPerformer.dll").is_file()):
            return path.resolve()
    raise VstError("EFFECTOR_NOT_FOUND", "Build EffectorIsCode or set EFFECTOR_VST3_BINARY "
                   "to a complete EffectorIsCode.vst3 bundle with CmajPerformer.dll.")


def audition_effector_preset(
    name: str,
    path: str,
    output_wav: str,
    comparison_wav: str | None = None,
    start_seconds: float = 0.0,
    end_seconds: float | None = None,
    mix: float | None = None,
    params: dict[str, float] | None = None,
) -> dict:
    """Preview a trusted preset on 0.4–30 s of workspace audio without touching FL.
    Writes a new stereo float WAV with the raw result and reports before/after levels.
    Optional comparison_wav plays dry then processed at matched loudness. Default window
    is up to 10 seconds. Requires Pedalboard and a local EffectorIsCode build.
    """
    source = local(path)
    output = vst_probe._dest(output_wav, ".wav")
    comparison = vst_probe._dest(comparison_wav, ".wav") if comparison_wav is not None else None
    if output == comparison:
        raise ValueError("Use different paths for the processed audio and the A/B comparison.")
    slug, preset = effector_tools.read_preset(name)
    if mix is not None:
        effector_tools._validate_mix(mix)
        preset["mix"] = mix
    if params and any(not math.isfinite(value) for value in params.values()):
        raise ValueError("Use finite parameter values.")
    with sf.SoundFile(source) as reader:
        if end_seconds is None:
            end_seconds = min(start_seconds + 10, reader.frames / reader.samplerate)
        first, last = audio._range(reader, start_seconds, end_seconds)
        rate = reader.samplerate
        if not 32000 <= rate <= 96000 or not 0.4 <= (last - first) / rate <= 30:
            raise ValueError("Select 0.4–30 seconds of mono or stereo audio at 32–96 kHz.")
    request = {
        "plugin": str(effector_binary()), "effector": preset, "slug": slug, "params": params or {},
        "input": str(source), "first": first, "last": last, "rate": rate, "comparison": bool(comparison),
    }
    return vst_probe.run_isolated(request, 90, output=output, comparison=comparison)


def _write_comparison(target, dry, wet, rate, measurements):
    """Attenuate the louder take, then leave 1 dB of estimated true-peak headroom."""
    pair = [measurements["before"], measurements["after"]]
    levels = [m["loudness"]["integrated_lufs"] for m in pair]
    method = "integrated_lufs"
    if None in levels:
        levels = [m["dynamics"]["rms_dbfs"] for m in pair]
        method = "rms_dbfs"
    if None in levels:
        method, levels = "unmatched_silence", [0.0, 0.0]
    gains = [min(levels) - level for level in levels]
    peaks = [m["dynamics"]["true_peak_estimate_dbtp"] for m in pair]
    trim = max([0.0] + [peak + gain + 1 for peak, gain in zip(peaks, gains) if peak is not None])
    gains = [gain - trim for gain in gains]
    ramp = np.linspace(0, 1, round(rate * 0.005), dtype=np.float32)[:, None]
    gap = round(rate / 2)
    with sf.SoundFile(target, "w", samplerate=rate, channels=2, subtype="FLOAT") as writer:
        for idx, samples in enumerate((dry, wet)):
            if idx:
                writer.write(np.zeros((gap, 2), dtype=np.float32))
            take = samples * (10 ** (gains[idx] / 20))
            take[:len(ramp)] *= ramp
            take[-len(ramp):] *= ramp[::-1]
            writer.write(take)
    return {"order": ["dry", "processed"], "processed_start_seconds": (len(dry) + gap) / rate,
            "level_match": method, "dry_gain_db": gains[0], "processed_gain_db": gains[1]}


def render_preset(request, instance, folder):
    """Runs in the isolated worker with its own instance discovery directory."""
    stage = folder / "stage.txt"
    stage.write_text("deploying_preset", encoding="ascii")
    instances = effector_tools.list_effector_instances()["instances"]
    if len(instances) != 1:
        raise VstError("EFFECTOR_DISCOVERY", "Expected one private preview instance.")
    instance_id = instances[0]["instance_id"]
    deployed = effector_tools.deploy_preset(instance_id, request["effector"])
    if not deployed["compiled"]:
        raise VstError("EFFECTOR_COMPILE", deployed["error"], {"diagnostics": deployed["diagnostics"]})
    changes = request["params"]
    if changes:
        reply = effector_tools.set_effector_params(instance_id, params=changes)
        if reply["unknown"]:
            raise VstError("PARAMETER_UNAVAILABLE", "Unknown effect controls", {"unknown": reply["unknown"]})

    stage.write_text("rendering_preset", encoding="ascii")
    rate = request["rate"]
    frames = request["last"] - request["first"]
    with sf.SoundFile(request["input"]) as reader:
        if reader.channels not in (1, 2) or reader.samplerate != rate:
            raise VstError("SOURCE_CHANGED", "Input format changed before rendering.")
        reader.seek(request["first"])
        dry = reader.read(frames, dtype="float32", always_2d=True)
    if len(dry) != frames or not np.isfinite(dry).all():
        raise VstError("INVALID_AUDIO", "Input audio is truncated or contains nonfinite samples.")
    if dry.shape[1] == 1:
        dry = np.repeat(dry, 2, axis=1)
    wet = instance(dry.T.copy(), rate, buffer_size=512).T
    state = effector_tools.get_effector_instance(instance_id)
    if wet.shape != dry.shape or not np.isfinite(wet).all() or state.get("safety_faults"):
        raise VstError("INVALID_AUDIO", "Effect returned invalid samples or triggered a safety fault.")
    stage.write_text("measuring_audio", encoding="ascii")
    for filename, samples in (("dry.wav", dry), ("audition.wav", wet)):
        sf.write(folder / filename, samples, rate, subtype="FLOAT")
    stats = audio.compare_audio(folder / "dry.wav", folder / "audition.wav")
    if not stats["matching_format_and_length"] or stats["after"]["frames"] != frames:
        raise VstError("INVALID_AUDIO", "Preview length or format changed on readback.")
    result = {
        "source": "isolated_effector_vst3", "preset": request["slug"], "mix": state["mix"],
        "params": {p["id"]: p["value"] for p in state["params"]},
        "audio": {"frames": frames, "channels": 2, "sample_rate": rate,
                  "start_seconds": request["first"] / rate, "end_seconds": request["last"] / rate},
        "after_minus_before": stats["after_minus_before"],
    }
    for key in ("before", "after"):
        item = stats[key]
        result[key] = {"integrated_lufs": item["loudness"]["integrated_lufs"],
                       "sample_rail_hits": item["clipping"]["sample_rail_hits"], **item["dynamics"]}
    if request["comparison"]:
        result["comparison"] = _write_comparison(folder / "comparison.wav", dry, wet, rate, stats)
    return result
