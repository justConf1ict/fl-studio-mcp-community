"""Offline audition for the generator's known score and sample layout."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

import numpy as np
import soundfile as sf

from .audio import analyze_audio
from .generator import CHANNELS, inspect_generated


RATE = 44100
PAN = {"Lead": 0.03, "Kick": 0, "Clap": -0.10, "Hi-hat": 0.33, "Bass": 0, "Chord": -0.22}
GAIN = {"Lead": 0.42, "Kick": 0.94, "Clap": 0.77, "Hi-hat": 0.58, "Bass": 0.66, "Chord": 0.45}


def instrument_score(folder):
    """Expand placements from our House template into actual timed notes for the local sound kit."""
    state = inspect_generated(Path(folder) / "House.flp")
    roles = {channel: role for role, channel in CHANNELS.items()}
    tracks = {role: [] for role in CHANNELS}
    for clip in state["playlist"]:
        if clip["kind"] != "pattern":
            continue
        for note in state["notes"][clip["id"]]:
            if note["tick"] >= clip["length"]:
                continue
            tracks[roles[note["channel"]]].append({
                "start": clip["start"] + note["tick"], "pitch": note["pitch"],
                "duration": min(note["duration"], clip["length"] - note["tick"]),
                "velocity": min(1, note["velocity_raw"] / 128),
            })
    return {"ppq": state["ppq"], "bpm": state["bpm"], "tracks": tracks}


def _voice(instrument, data, pitch, duration, brightness):
    if instrument == "Lead":
        t = np.arange(duration) / RATE
        fundamental = 440 * 2 ** ((pitch-69)/12)
        # Audition oscillator. Brightness shapes upper partials independently of MiniSynth.
        harmonics = min(10, int((RATE/2-1) / fundamental))
        wave = np.zeros(duration)
        for h in range(1, harmonics+1):
            weight = (0.27 + 0.68*brightness)**(h-1) / h
            wave += weight * np.sin(2*np.pi*fundamental*h*t)
        wave *= 0.54 * np.exp(-2.8*t) * np.minimum(1, t/.006)
    else:
        source = data[instrument]
        step = 2 ** ((pitch-60)/12)
        pitched = instrument in ("Bass", "Chord")
        length = min(duration, round(len(source)/step)) if pitched else len(source)
        wave = np.interp(np.arange(length)*step, np.arange(len(source)), source, right=0)
    release = min(len(wave), round(.012*RATE))
    if release:
        wave[-release:] *= np.linspace(1, 0, release)
    return wave


def create_preview(folder: str) -> dict:
    """Write a score audition and a report, keeping both distinct from a DAW render."""
    root = Path(folder).resolve(strict=True)
    project = root / "House.flp"
    wav = root / "offline-preview.wav"
    report_path = root / "offline-preview-analysis.json"
    if wav.exists() or report_path.exists():
        raise FileExistsError("An offline preview already exists; choose a fresh project directory.")
    state = inspect_generated(project)
    if state["ppq"] <= 0 or state["bpm"] <= 0:
        raise ValueError("The generated project requires positive PPQ and constant tempo.")
    seconds_per_tick = 60 / (state["bpm"] * state["ppq"])
    clips = state["playlist"]
    length_ticks = max(c["start"]+c["length"] for c in clips)
    if length_ticks * seconds_per_tick > 600:
        raise ValueError("Generated audition supports scores up to ten minutes.")
    samples = {}
    expected = {k+".wav" for k in CHANNELS if k != "Lead"}
    if {Path(asset).name for asset in state["assets"]} != expected:
        raise ValueError("Unsupported sampler layout.")
    for name in expected:
        data, rate = sf.read(root / name, dtype="float32")
        if rate != RATE or data.ndim != 1 or not np.isfinite(data).all():
            raise ValueError("Expected a generator-produced mono 44.1 kHz sample.")
        samples[Path(name).stem] = data
    name_of = {v:k for k,v in CHANNELS.items()}
    buffer = np.zeros((round(length_ticks*seconds_per_tick*RATE), 2), dtype=np.float32)
    sweep = next(c for c in clips if c["kind"] == "channel" and c["id"] == 4)
    points = state["automation"][0]["points"]
    sweep_ticks = sweep["start"] + state["ppq"] * np.cumsum([p[0] for p in points])
    values = [p[1] for p in points]
    notes = 0
    for clip in clips:
        if clip["kind"] != "pattern":
            continue
        for note in state["notes"][clip["id"]]:
            tick = clip["start"] + note["tick"]
            start = round(tick*seconds_per_tick*RATE)
            duration = round(note["duration"]*seconds_per_tick*RATE)
            voice = name_of[note["channel"]]
            brightness = np.interp(tick, sweep_ticks, values, left=.52, right=values[-1])
            wave = _voice(voice, samples, note["pitch"], duration, brightness)
            wave = wave[:len(buffer)-start] * note["velocity_raw"] / 128 * GAIN[voice]
            angle = (1+PAN[voice])*np.pi/4
            buffer[start:start+len(wave)] += wave[:,None] * np.array([np.cos(angle), np.sin(angle)])
            notes += 1
    peak = float(np.abs(buffer).max())
    if peak <= 0:
        raise ValueError("The generated audition would be silent.")
    output_gain = 0.85 / peak
    buffer *= output_gain
    # Stage both files and exclusively publish. A failed second write removes only our own first file.
    with tempfile.TemporaryDirectory(prefix="audition-", dir=root) as stage:
        temp_wav = Path(stage)/wav.name
        sf.write(temp_wav, buffer, RATE, subtype="PCM_16")
        audio = analyze_audio(temp_wav)
        audio["path"] = wav.name
        report = {"provenance": "offline_score_audition", "wav": wav.name, "flp": project.name,
                  "flp_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
                  "method": "Reads saved notes and Playlist placement. Uses the five local source WAVs, "
                  "an additive Lead oscillator tinted by the envelope at each note, preview-only panning, "
                  "gains and peak normalization. FL Studio, MiniSynth and FL mixer effects were not rendered.",
                  "notes_played": notes, "preview_output_gain_linear": output_gain, "audio_analysis": audio}
        temp_report = Path(stage)/report_path.name
        temp_report.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
        created = []
        try:
            for src, dest in ((temp_wav, wav), (temp_report, report_path)):
                with src.open("rb") as reader, dest.open("xb") as writer:
                    created.append(dest)
                    shutil.copyfileobj(reader, writer)
        except BaseException:
            for path in created:
                path.unlink(missing_ok=True)
            raise
    return {"wav": str(wav), "report": str(report_path), "notes": notes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="Folder containing the generator's House.flp and WAV samples")
    print(json.dumps(create_preview(parser.parse_args().folder)))
