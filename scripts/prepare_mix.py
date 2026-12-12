"""Build the Test D audition candidate from a generated House directory and its actual WAV assets."""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import welch

from fl_agent.effects import apply_edits
from fl_agent.generator import CHANNELS, inspect_generated
from fl_agent.mix import detect_frequency_masking
from fl_agent.preview import GAIN, RATE, _voice


def measurements(folder, project):
    state = inspect_generated(project)
    ticks_to_frames = RATE * 60 / (state["bpm"] * state["ppq"])
    frames = round(max(c["start"] + c["length"] for c in state["playlist"]) * ticks_to_frames)
    if frames > RATE * 600:
        raise ValueError("Audition limit is ten minutes")
    names = {channel: name for name, channel in CHANNELS.items()}
    voices = ("Kick", "Bass", "Chord", "Clap", "Hi-hat")
    sums = {name: np.zeros(frames, dtype="float32") for name in voices}
    samples = {}
    hashes = {}
    for name in voices:
        path = folder / (name + ".wav")
        samples[name], sr = sf.read(path, dtype="float32")
        if sr != RATE or samples[name].ndim != 1:
            raise ValueError("Expected mono generator samples at 44.1 kHz")
        hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for clip in state["playlist"]:
        if clip["kind"] != "pattern":
            continue
        for n in state["notes"][clip["id"]]:
            name = names[n["channel"]]
            if name not in sums:
                continue
            start = round((clip["start"] + n["tick"]) * ticks_to_frames)
            wave = _voice(name, samples, n["pitch"], round(n["duration"] * ticks_to_frames), 0)
            wave = wave[: frames - start] * GAIN[name] * n["velocity_raw"] / 128
            sums[name][start : start + len(wave)] += wave
    levels = {}
    for name, x in sums.items():
        hz, power = welch(x, RATE, nperseg=8192)
        levels[name] = {
            "rms_dbfs": float(10 * np.log10(np.mean(x * x))),
            "peak_dbfs": float(20 * np.log10(np.max(np.abs(x)))),
            "energy_fraction_below_40hz": float(power[hz < 40].sum() / power.sum()),
            "energy_fraction_40_160hz": float(power[(hz >= 40) & (hz < 160)].sum() / power.sum()),
        }
    with tempfile.TemporaryDirectory(dir=folder, prefix="stem-analysis-") as temp:
        kick, bass = [Path(temp) / f for f in ("kick.wav", "bass.wav")]
        sf.write(kick, sums["Kick"], RATE, subtype="FLOAT")
        sf.write(bass, sums["Bass"], RATE, subtype="FLOAT")
        overlap = detect_frequency_masking(str(kick), str(bass))
        overlap["stems"] = ["Kick (offline sampler audition)", "Bass (offline sampler audition)"]
    return levels, overlap, hashes


def build(folder):
    folder = Path(folder).resolve(strict=True)
    src, dest, report = (folder / name for name in ("House.flp", "HouseMix.flp", "mix-plan.json"))
    if dest.exists() or report.exists():
        raise FileExistsError("Use a fresh output pair for Test D")
    source_hash = hashlib.sha256(src.read_bytes()).hexdigest()
    levels, overlap, hashes = measurements(folder, src)
    low_band = sum(
        row["coincident_energy_fraction"] for row in overlap["bands"] if row["band_hz"][0] < 160
    )
    edits = []
    choices = []
    if overlap["coactive_windows"] and low_band > 0.002:
        edits.append({"op": "sidechain", "source_track": 2, "track": 5, "slot": 0})
        choices.append(
            "Audition kick-triggered low-band compression on Bass. The two reconstructed stems share low-frequency energy in the same windows."
        )
    # Keep the EQ away from the transposed bass fundamentals. Evaluate the drum's
    # sub-40 Hz tail against the >40 Hz energy that supplies its weight.
    if (
        0.001 < levels["Kick"]["energy_fraction_below_40hz"] < 0.08
        and levels["Kick"]["energy_fraction_40_160hz"] > 0.7
    ):
        edits.append(
            {"op": "load", "track": 2, "slot": 0, "preset": "Fruity Parametric EQ 2/40Hz cut.fst"}
        )
        choices.append(
            "Audition the factory 40 Hz cut on Kick. Its low tail is measurable while the majority of its power is in 40–160 Hz."
        )
    louder = max(("Kick", "Bass"), key=lambda k: levels[k]["rms_dbfs"])
    difference = abs(levels["Kick"]["rms_dbfs"] - levels["Bass"]["rms_dbfs"])
    if difference > 3:
        edits.append({"op": "fader", "track": 2 if louder == "Kick" else 5, "raw_value": 12000})
        choices.append(
            f"Audition a small native fader trim on {louder}; the reconstructed RMS difference is {difference:.2f} dB. The native fader step has no calibrated dB claim."
        )
    if not edits:
        raise ValueError("Measurements selected no candidate adjustments")
    result = apply_edits(src, dest, source_hash, edits, dry_run=False)
    details = {
        "source_flp": src.name,
        "source_sha256": source_hash,
        "mix_flp": dest.name,
        "mix_sha256": result["sha256"],
        "benchmark": "D",
        "status": "pending_fl_studio_before_after_renders",
        "measurement_source": "Reconstructed, co-timed mono sampler tracks from source FLP notes, actual five WAVs and the offline preview gain table. These files do not include FL mixer DSP or MiniSynth.",
        "sample_hashes": hashes,
        "levels": levels,
        "kick_bass": overlap,
        "low_band_overlap_fraction": low_band,
        "decisions": choices,
        "edits": edits,
        "verified_inserts": result["inserts"],
        "acceptance": "Render both FLPs in FL Studio with identical export settings, compare decoded audio, check the Patcher input and gain reduction, then audition the change.",
    }
    try:
        with report.open("x", encoding="utf-8") as file:
            json.dump(details, file, indent=2, allow_nan=False)
    except BaseException:
        dest.unlink()
        raise
    return details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder")
    result = build(parser.parse_args().folder)
    print(
        json.dumps({k: result[k] for k in ("mix_sha256", "decisions", "edits", "status")}, indent=2)
    )
