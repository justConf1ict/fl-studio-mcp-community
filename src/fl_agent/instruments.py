"""Render short MIDI scores with a trusted local sound kit. Never substitute a synthesised placeholder."""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from .audio import analyze_audio
from .composition import Note
from .projects import local, workspace
from .vst_probe import probe_vst

RATE = 44100
ROLE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9 _-]{0,39}")


def _file(root, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Supply a file path in the local sound kit")
    return (root / value).resolve(strict=True)


def _kit():
    config = os.getenv("FL_AGENT_SOUND_KIT")
    if config:
        path = Path(config).resolve(strict=True)
        data = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("FL_AGENT_SOUND_KIT must be a JSON object indexed by role")
        if not data or any(not ROLE.fullmatch(role) for role in data):
            raise ValueError("Use nonempty instrument roles with up to 40 letters, digits, spaces, underscores or hyphens")
        return path.parent, data
    bank = local("instruments/upright/bank.json", existing=False)
    if bank.is_file():
        return bank.parent, {"Keys": {"bank": "bank.json", "peak_db": -5}}
    raise ValueError("No sound kit. Run fl-agent fetch-piano or set FL_AGENT_SOUND_KIT to your local kit JSON.")


def _source(config):
    if not isinstance(config, dict):
        raise ValueError("A sound kit role must be an object")
    choices = {"plugin", "samples", "bank"} & config.keys()
    if len(choices) != 1:
        raise ValueError("Choose exactly one of plugin, samples or bank per role")
    source = choices.pop()
    allowed = {source, "peak_db", "pan"} | ({"preset", "transpose", "key_range"} if source == "plugin" else set())
    if set(config) - allowed:
        raise ValueError(f"Unexpected {source} options: {sorted(set(config) - allowed)}")
    files = config[source] if source == "samples" else [config[source]]
    if type(files) is not list or not 1 <= len(files) <= 32:
        raise ValueError("Use 1..32 alternate one-shot recordings")
    if any(not isinstance(f, str) or not f.strip() for f in files + ([config["preset"]] if "preset" in config else [])):
        raise ValueError("Supply a file path in the local sound kit")
    offset = config.get("transpose", 0)
    keys = config.get("key_range", [0, 127])
    if type(offset) is not int or not -48 <= offset <= 48:
        raise ValueError("Use an integer transpose in -48..48 semitones")
    if (type(keys) is not list or len(keys) != 2 or any(type(k) is not int for k in keys)
            or not 0 <= keys[0] <= keys[1] <= 127):
        raise ValueError("Use a MIDI key_range of [lowest, highest] after transposition")
    for name, low, high in (("peak_db", -48, 0), ("pan", -1, 1)):
        value = config.get(name, 0)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"Expected {name} in {low}..{high}")
    return source


def list_instruments() -> dict:
    """List configured instrument roles and playback methods. This does not load any plugin."""
    root, kit = _kit()
    result = {}
    for role, config in kit.items():
        kind = _source(config)
        files = config[kind] if kind == "samples" else [config[kind]]
        if "preset" in config:
            files = [*files, config["preset"]]
        result[role] = {"source": kind, "files_present": all((root / f).exists() for f in files),
                        "transpose": config.get("transpose", 0), "key_range": config.get("key_range", [0, 127]),
                        "peak_db": config.get("peak_db", -10), "pan": config.get("pan", 0)}
    return {"source": "sound_kit", "roles": result, "plugin_playback_verified": False}


def _bank(path):
    rows = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(rows, list) or not 1 <= len(rows) <= 128:
        raise ValueError("A bank must contain 1..128 zones")
    zones = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or not {"root", "velocity", "file"}.issubset(row):
            raise ValueError("Each zone needs a root, velocity and file")
        if "sha256" in row and not re.fullmatch("[a-f0-9]{64}", str(row["sha256"])):
            raise ValueError("Use a lowercase SHA-256 digest")
        root, velocity = row["root"], row["velocity"]
        if type(root) is not int or type(velocity) is not int or not 0 <= root <= 127 or not 1 <= velocity <= 127:
            raise ValueError("Invalid sample root or velocity")
        source = _file(path.parent, row["file"])
        if not source.is_relative_to(path.parent):
            raise ValueError("Bank recordings must stay in the bank folder")
        zones[root, velocity].append((source, row.get("sha256")))
    return zones


def _recording(path, sha, step):
    if path.suffix.lower() not in (".wav", ".flac"):
        raise ValueError("Use a WAV or FLAC recording")
    if sha:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise ValueError(f"Bank integrity check failed for {path.name}")
    info = sf.info(path)
    if not 8000 <= info.samplerate <= 192000 or info.channels not in (1, 2) or not 0 < info.duration <= 15:
        raise ValueError("Use nonempty mono or stereo recordings of at most 15 seconds at 8–192 kHz")
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    if not np.isfinite(audio).all():
        raise ValueError(f"Invalid recording {path.name}")
    ratio = Fraction(RATE / (rate * step)).limit_denominator(512)
    if ratio != 1:
        audio = resample_poly(audio, ratio.numerator, ratio.denominator, axis=0)
    return audio


def _samples(root, config, events, frames):
    pitched = "bank" in config
    if pitched:
        zones = _bank(_file(root, config["bank"]))
    else:
        files = config["samples"]
        zones = {(60, 1): [(_file(root, f), None) for f in files]}
    out = np.zeros((frames, 2), dtype=np.float32)
    rounds, cache = defaultdict(int), {}
    for event in events:
        key = event["pitch"]
        vel = event["velocity"]
        zone = min(zones, key=lambda z: (abs(z[0] - key), abs(z[1] - vel)))
        takes = zones[zone]
        path, sha = takes[rounds[zone] % len(takes)]
        rounds[zone] += 1
        shift = key - zone[0] if pitched else 0
        if abs(shift) > 12:
            raise ValueError(f"MIDI {key} is more than one octave outside this bank. Add closer root notes.")
        cache_key = path, sha, shift
        if cache_key not in cache:
            if len(cache) >= 16:
                cache.pop(next(iter(cache)))
            cache[cache_key] = _recording(path, sha, 2 ** (shift / 12))
        start = round(event["start"] * RATE)
        hold = max(1, round(event["duration"] * RATE))
        length = min(frames - start, hold + round(.29 * RATE)) if pitched else frames - start
        wave = cache[cache_key][:length] * (vel / 127) ** (1.2 if pitched else 1)
        if pitched and len(wave) > hold:
            wave[hold:] *= np.exp(-np.arange(len(wave) - hold)[:, None] / (.058 * RATE))
        fade = min(len(wave), round(.008 * RATE))
        if fade:
            wave[-fade:] *= np.linspace(1, 0, fade)[:, None]
        out[start:start + len(wave)] += wave
    return out


def _events(notes, seconds_per_tick):
    if not isinstance(notes, list) or not 1 <= len(notes) <= 256:
        raise ValueError("Use 1..256 notes per instrument (128 for VST3)")
    events = []
    for raw in notes:
        note = Note.model_validate(raw)
        if note.velocity <= 0:
            continue
        events.append({"pitch": note.pitch, "velocity": max(1, round(note.velocity * 127)),
                       "start": note.start * seconds_per_tick, "duration": note.duration * seconds_per_tick})
    if not events or max(n["start"] + n["duration"] for n in events) > 30.00000001:
        raise ValueError("Each track needs audible notes ending within 30 seconds")
    return sorted(events, key=lambda n: n["start"])


def _write_midi(path, score, bpm, ppq):
    from mido import Message, MetaMessage, MidiFile, MidiTrack, bpm2tempo

    song = MidiFile(type=1, ticks_per_beat=ppq)
    tempo = MidiTrack()
    tempo.append(MetaMessage("set_tempo", tempo=bpm2tempo(bpm)))
    song.tracks.append(tempo)
    for i, (role, notes) in enumerate(score.items()):
        track = MidiTrack()
        track.name = role
        events = []
        for note in notes:
            start = round(note["start"] * ppq * bpm / 60)
            end = start + round(note["duration"] * ppq * bpm / 60)
            events.extend([(start, note["velocity"], note["pitch"]), (end, 0, note["pitch"])])
        previous = 0
        for tick, velocity, pitch in sorted(events):  # note-off before retrigger
            track.append(Message("note_on" if velocity else "note_off", note=pitch, velocity=velocity,
                                 time=tick - previous, channel=i if i < 9 else i + 1))
            previous = tick
        song.tracks.append(track)
    song.save(str(path))


def _quiet_events(part, events, peak):
    """A silent window is evidence for an instrument-range check, not proof a note was dropped."""
    quiet = []
    for index, note in enumerate(events):
        start = round(note["start"] * RATE)
        end = start + round(RATE * min(.35, note["duration"] + .05))
        if np.max(np.abs(part[start:end]), initial=0) < peak * .001:
            quiet.append(index)
    return quiet


def render_score(folder: str, tracks: dict[str, list[Note]], bpm: float, ppq: int = 96) -> dict:
    """Render up to 30 s of notes plus a tail to a NEW workspace directory, with aligned stereo stems.
    Use list_instruments to find configured roles. Times are ticks, velocity 0..1. Uses real recordings or
    isolated VST3 instances. Does not open FL, change an FLP or start playback.
    """
    if type(bpm) not in (float, int) or not 10 <= bpm <= 522 or type(ppq) is not int or not 1 <= ppq <= 9600:
        raise ValueError("Use 10..522 BPM and 1..9600 ticks per quarter note")
    if not isinstance(tracks, dict) or not 1 <= len(tracks) <= 12:
        raise ValueError("Choose 1..12 instrument roles")
    dest = local(folder, existing=False)
    if dest.exists():
        raise FileExistsError("Choose a new output folder")
    root, kit = _kit()
    score = {}
    for role, notes in tracks.items():
        if not isinstance(role, str) or not ROLE.fullmatch(role) or role not in kit:
            raise ValueError(f"No configured instrument for {role!r}. Use list_instruments first.")
        score[role] = _events(notes, 60 / (ppq * bpm))
        if _source(kit[role]) == "plugin":
            if len(score[role]) > 128:
                raise ValueError("VST3 tracks support at most 128 notes")
            low, high = kit[role].get("key_range", [0, 127])
            for event in score[role]:
                event["pitch"] += kit[role].get("transpose", 0)
                if not low <= event["pitch"] <= high:
                    raise ValueError(f"{role} MIDI {event['pitch']} outside configured range {low}..{high}")
    frames = round(RATE * (1 + max(n["start"] + n["duration"] for part in score.values() for n in part)))
    master = np.zeros((frames, 2), dtype=np.float32)
    stems = []
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="score-", dir=dest.parent) as tmp:
        stage = Path(tmp) / "audio"
        stage.mkdir()
        _write_midi(stage / "performance.mid", score, bpm, ppq)
        for i, (role, events) in enumerate(score.items(), 1):
            config = kit[role]
            source = _source(config)
            stem = stage / f"{i:02d}-{role}.wav"
            name = role
            if source == "plugin":
                preset = str(_file(root, config["preset"])) if config.get("preset") else None
                probe = probe_vst(str(_file(root, config["plugin"])), preset=preset, notes=events,
                                  output_wav=str(stem), timeout=100)
                name = probe["name"]
                raw, rate = sf.read(stem, always_2d=True, dtype="float32")
                if rate != RATE or raw.shape[1] != 2:
                    raise ValueError("Unexpected native output layout")
                part = np.zeros_like(master)
                part[:len(raw)] = raw[:frames]
            else:
                part = _samples(root, config, events, frames)
            pan = config.get("pan", 0)
            part *= [math.sqrt(1 - max(0, pan)), math.sqrt(1 + min(0, pan))]
            peak = float(np.max(np.abs(part)))
            if not math.isfinite(peak) or peak < 1e-7:
                raise ValueError(f"No usable output for {role}")
            quiet = _quiet_events(part, events, peak)
            part *= 10 ** (config.get("peak_db", -10) / 20) / peak
            part[-4410:] *= np.linspace(1, 0, 4410)[:, None]
            master += part
            sf.write(stem, part, RATE, subtype="FLOAT")
            stems.append({"role": role, "name": name, "method": source, "notes": len(events), "file": stem.name,
                          "transpose": config.get("transpose", 0), "quiet_event_indices": quiet})
        peak = float(np.max(np.abs(master)))
        if not math.isfinite(peak) or peak < 1e-7:
            raise ValueError("The combined output is silent")
        trim = min(1.0, 10 ** (-2 / 20) / peak)
        # All stems receive the same final trim, so summing them at unity reproduces the mix.
        if trim != 1:
            for entry in stems:
                wav = stage / entry["file"]
                part, _ = sf.read(wav, dtype="float32")
                sf.write(wav, part * trim, RATE, subtype="FLOAT")
            master *= trim
        sf.write(stage / "mix.wav", master, RATE, subtype="FLOAT")
        analysis = analyze_audio(stage / "mix.wav")
        result = {"source": "offline_instrument_score", "bpm": bpm, "ppq": ppq,
                  "frames": frames, "sample_rate": RATE, "duration_seconds": frames / RATE,
                  "master_trim": trim, "stems": stems, "loudness": analysis["loudness"],
                  "dynamics": analysis["dynamics"], "stereo": analysis["stereo"],
                  "wav": str(dest / "mix.wav"),
                  "midi": str(dest / "performance.mid")}
        (stage / "render.json").write_text(json.dumps(result, allow_nan=False, indent=2), encoding="utf-8")
        if dest.exists():
            raise FileExistsError("Output appeared during rendering")
        stage.rename(dest)
    return result
