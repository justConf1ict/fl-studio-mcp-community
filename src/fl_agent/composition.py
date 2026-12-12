"""Score plans in integer host ticks. All velocities are normalized FL values."""

from __future__ import annotations

import math
import random
from fractions import Fraction
from itertools import product
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


HouseKind = Literal["loop", "song", "short"]


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    pitch: int = Field(ge=0, le=127)
    start: int = Field(ge=0, le=2**30)
    duration: int = Field(ge=1, le=2**30)
    velocity: float = Field(ge=0, le=1)


class Timing(BaseModel):
    """A beat lasts one denominator-note. Tempo counts quarter notes/minute."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    ppq: int = Field(default=96, ge=1, le=9600)
    numerator: int = Field(default=4, ge=1, le=32)
    denominator: Literal[1, 2, 4, 8, 16, 32] = 4
    bpm: float = Field(default=128, gt=0, le=999)

    def ticks(self, value: float, unit: Literal["bars", "beats", "ticks", "seconds"]) -> int:
        if not math.isfinite(value) or value < 0:
            raise ValueError("Time must be finite and nonnegative")
        beat = Fraction(self.ppq * 4, self.denominator)
        factors = {
            "bars": self.numerator * beat,
            "beats": beat,
            "ticks": 1,
            "seconds": Fraction(str(self.bpm)) * self.ppq / 60,
        }
        result = Fraction(str(value)) * factors[unit]
        return round(result)


def edit_notes(
    notes: list[Note],
    grid: int = 1,
    swing: float = 0,
    timing_jitter: int = 0,
    velocity_jitter: float = 0,
    transpose: int = 0,
    seed: int = 17,
) -> list[dict]:
    """Quantize starts, shift odd grid cells, then apply seeded humanization."""
    if len(notes) > 65536 or grid < 1 or not 0 <= swing <= 1 or timing_jitter < 0:
        raise ValueError("Invalid note count, quantization grid, swing or jitter")
    if not 0 <= velocity_jitter <= 1:
        raise ValueError("velocity_jitter must be in [0, 1]")
    rng = random.Random(seed)
    edited = []
    for raw in notes:
        note = Note.model_validate(raw)
        cell = (2 * note.start + grid) // (2 * grid)
        start = cell * grid + round((cell % 2) * swing * grid / 2)
        velocity = note.velocity + rng.uniform(-velocity_jitter, velocity_jitter)
        changed = Note(
            pitch=note.pitch + transpose,
            duration=note.duration,
            start=max(0, start + rng.randint(-timing_jitter, timing_jitter)),
            velocity=min(1.0, max(0.0, velocity)),
        )
        edited.append({**note.model_dump(exclude_none=True), **changed.model_dump()})
    return sorted(edited, key=lambda n: (n["start"], n["pitch"]))


def voice_chords(chords: list[list[int]], low: int = 48, high: int = 76) -> list[list[int]]:
    """Choose triad inversions minimizing total movement of the three voices."""
    if not chords or len(chords) > 1024 or not 0 <= low < high <= 127 or high - low > 36:
        raise ValueError("Provide 1..1024 triads in a range of up to three octaves")
    result = []
    for chord in chords:
        if (
            len(chord) != 3
            or any(type(pc) is not int or not 0 <= pc <= 11 for pc in chord)
            or len(set(chord)) != 3
        ):
            raise ValueError("Each triad needs three different pitch classes (0..11)")
        previous = result[-1] if result else [low + 4, low + 8, low + 12]
        voices = [range(low + (pc - low) % 12, high + 1, 12) for pc in chord]
        candidates = (sorted(combo) for combo in product(*voices))
        try:
            current = min(
                (v for v in candidates if v[-1] - v[0] <= 12),
                key=lambda v: (sum(abs(a - b) for a, b in zip(previous, v)), v),
            )
        except ValueError as exc:
            raise ValueError("Range cannot fit a close-position voicing") from exc
        result.append(current)
    return result


def arpeggiate(chord: list[int], steps: int = 16, grid: int = 24) -> list[dict]:
    if not chord or len(chord) > 128 or not 1 <= steps <= 4096 or not 1 <= grid <= 9600:
        raise ValueError("Invalid arpeggio length, grid or chord")
    return [
        Note(
            pitch=chord[i % len(chord)],
            start=i * grid,
            duration=max(1, grid * 3 // 4),
            velocity=0.82 if i % 4 == 0 else 0.7,
        ).model_dump()
        for i in range(steps)
    ]


def dnb_plan(seed: int = 63) -> dict:
    """174 BPM two-step score with two synchronized 16-bar sampler beds."""
    rng = random.Random(seed)
    tracks = {role: [] for role in ("Kick", "Clap", "Hi-hat", "Bass", "Chord")}

    def hit(role, tick, velocity, duration=24, pitch=60):
        tracks[role].append(Note(start=tick, pitch=pitch, duration=duration,
                                 velocity=round(velocity, 3)).model_dump())

    for role in ("Bass", "Chord"):
        hit(role, 0, 0.8, 16 * 384)
    for bar in range(16):
        base = bar * 384
        kicks = [(0, 10), (0, 7, 10), (0, 10), (0, 6, 11)][bar % 4]
        if bar in (3, 11, 15):
            kicks = (0, 6)
        if bar == 12:
            kicks = (0, 3, 10)
        for step in kicks:
            hit("Kick", base + step * 24, .96 if step in (0, 10) else .76, 42)
        snares = [4, 12] if bar not in (3, 15) else [4, 8]
        for step in snares:
            hit("Clap", base + step * 24 + 1, .94, 36)
        if bar in (1, 5, 9, 13):
            hit("Clap", base + 15 * 24 + 2, .26, 18, 62)
        if bar in (3, 11, 15):
            for i, step in enumerate((10, 11, 12, 13) if bar != 11 else (13, 14, 15)):
                hit("Clap", base + step * 24, .32 + i * .14, 18, 59 + i)
        for step in range(14 if bar in (3, 15) else 16):
            if step % 2 and (bar < 4 or step not in (3, 7, 13)):
                continue
            level = (.29, .21, .58, .24)[step % 4] * rng.uniform(.85, 1.05)
            hit("Hi-hat", base + step * 24 + (2 if step % 2 else 0),
                level, 16, rng.choice([59, 60, 60, 61]))
    return {
        "bpm": 174, "ppq": 96, "numerator": 4, "denominator": 4, "bars": 16,
        "sections": [{"name": name, "start_bar": start, "bars": count}
                     for name, start, count in (("Build", 1, 4), ("Drop", 5, 8), ("Switch", 13, 4))],
        "tracks": tracks,
    }


def video_timing(plan: dict) -> dict:
    """Nominal score times, excluding any reverb tail added by the host."""
    bar_seconds = 60 * plan["numerator"] * 4 / (plan["bpm"] * plan["denominator"])
    return {
        "bpm": plan["bpm"],
        "score_seconds": plan["bars"] * bar_seconds,
        "cues": [
            {"name": s["name"], "seconds": (s["start_bar"] - 1) * bar_seconds}
            for s in plan["sections"]
        ],
    }


def house_plan(kind: HouseKind = "loop", seed: int = 17, ppq: int = 96) -> dict:
    """Compose six editable tracks. The fixed meter is 4/4 and tempo is 128 BPM."""
    if kind not in ("loop", "song", "short") or not 4 <= ppq <= 9600 or ppq % 4:
        raise ValueError("Use loop/song/short and a PPQ divisible by four in [4, 9600]")
    if kind == "short":
        spans = [("Build-up", 2), ("Breakdown", 1), ("Drop", 5)]
    elif kind == "loop":
        spans = [("House Loop", 16)]
    else:
        spans = [
            ("Intro", 8),
            ("Build-up", 8),
            ("Drop", 16),
            ("Breakdown", 8),
            ("Second Drop", 16),
            ("Outro", 8),
        ]
    tracks = {k: [] for k in ("Kick", "Clap", "Hi-hat", "Bass", "Chord", "Lead")}
    sections = []
    rng = random.Random(seed)
    triads = voice_chords([[9, 0, 4], [5, 9, 0], [0, 4, 7], [7, 11, 2]], low=52, high=76)
    lead_motif = [rng.choice([0, 1, 2]) for _ in range(8)]
    hat_accents = (0.72, 0.59, 0.69, 0.62)
    lead_accents = (0.78, 0.68, 0.73, 0.65)
    bar = 0
    for section, count in spans:
        sections.append({"name": section, "start_bar": bar + 1, "bars": count})
        for local in range(count):
            chord_index = (bar // 2) % 4
            chord = triads[chord_index]
            root = (33, 29, 36, 31)[chord_index]

            def add(track, pitch, step, length, velocity, *, bar_start=bar * 4 * ppq):
                note = Note(
                    pitch=pitch,
                    start=bar_start + step * ppq // 4,
                    duration=max(1, length * ppq // 4),
                    velocity=round(velocity, 3),
                )
                tracks[track].append(note.model_dump())

            for step in range(0, 16, 4):
                if section != "Breakdown":
                    add("Kick", 60, step, 2, 0.95)
                if step % 8 == 4 and section not in ("Intro", "Breakdown"):
                    add("Clap", 60, step, 2, 0.84)
                if section != "Breakdown":
                    add("Hi-hat", 60, step + 2, 1, hat_accents[step // 4])
                if section not in ("Intro", "Breakdown", "Outro"):
                    add("Bass", root + (12 if step == 12 and bar % 2 else 0), step + 2, 2, 0.82)
            if section == "Build-up" and local >= count - 2:
                for step in (7, 11, 15):
                    add("Clap", 60, step, 1, 0.5 + 0.02 * step)
            if section != "Outro" or local < count // 2:
                for step in [0] if section == "Breakdown" else [0, 6, 10]:
                    for pitch in chord:
                        add("Chord", pitch, step, 14 if section == "Breakdown" else 3, 0.62)
            if section not in ("Intro", "Outro") and (section != "Build-up" or local >= count // 2):
                for i, step in enumerate((2, 5, 8, 14)):
                    add(
                        "Lead",
                        chord[lead_motif[(i + bar) % 8]] + 12,
                        step,
                        2,
                        lead_accents[i],
                    )
            bar += 1
    return {
        "source": "composed_plan",
        "bpm": 128,
        "key": "A minor",
        "numerator": 4,
        "denominator": 4,
        "ppq": ppq,
        "bars": bar,
        "sections": sections,
        "tracks": tracks,
    }
