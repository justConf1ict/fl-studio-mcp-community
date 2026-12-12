"""Source-time rhythm measurements for bounded in-memory Demucs stems."""

from __future__ import annotations

import math

import numpy as np

from .reference_audio import _features, _novelty, _phase, _rhythm, _swing


STEMS = ("drums", "bass", "other", "vocals")
DRUM_BANDS = ("kick", "snare", "hat")


class _ArrayReader:
    """Supply frame blocks to the same stereo analysis used for a decoded file."""

    def __init__(self, audio, sample_rate):
        self.frames = audio.T
        self.channels = audio.shape[0]
        self.samplerate = sample_rate
        self.position = 0

    def read(self, count, *, dtype, always_2d):
        block = self.frames[self.position:self.position + count]
        self.position += len(block)
        return block.astype(dtype, copy=False)


def _db(power):
    return round(10 * math.log10(power), 2) if power > 1e-12 else None


def _mean_power(audio):
    return float(np.mean(np.square(audio, dtype=np.float64)))


def _band_features(audio, rate):
    flux, power, dt = _features(_ArrayReader(audio, rate), audio.shape[1])
    novelty, peaks, weights = _novelty(flux, dt)
    # Relative novelty by itself can promote tiny separation residuals to hits.
    # A local peak must also have measurable energy in the following 35 ms.
    for band, pos in enumerate(peaks):
        floor = max(10 ** (-56 / 10), float(np.quantile(power[:, band], .95)) * .0032)
        keep = np.array([
            i * dt >= .025 and i * dt < audio.shape[1] / rate - .025
            and power[i:i + max(2, round(.035 / dt)), band].max() >= floor
            for i in pos
        ], dtype=bool)
        peaks[band] = pos[keep]
        weights[band] = weights[band][keep]
    return power, novelty, peaks, weights, dt


def _merge_onsets(peaks, dt):
    result = []
    for t in sorted(float(i * dt) for band in peaks for i in band):
        if not result or t - result[-1] > .040:
            result.append(t)
    return np.array(result)


def _bass_activity(low_power, dt, duration):
    reference = float(np.quantile(low_power, .95))
    open_at = max(10 ** (-52 / 10), reference * .0063)
    close_at = open_at * .4
    spans = []
    start = None
    for i, power in enumerate(low_power):
        if start is None and power >= open_at:
            start = i * dt
        elif start is not None and power < close_at:
            spans.append((start, i * dt))
            start = None
    if start is not None:
        spans.append((start, duration))
    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] < .045:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return [(a, b) for a, b in merged if b - a >= .055], _db(open_at)


def _times(values, offset):
    return [round(float(t + offset), 4) for t in values]


def _grid_stats(novelty, peaks, weights, dt, duration, offset, bpm_hint):
    candidates, bpm, score = _rhythm(novelty, peaks, weights, dt, bpm_hint)
    result = {
        "target_bpm": bpm_hint, "candidates": candidates, "bpm": None,
        "evidence_score": round(score, 3), "grid": None,
        "hat_sixteenth_swing": {"pairs": 0, "ratio_pct": None},
    }
    if bpm is None:
        return result
    period = 60 / bpm
    phase, _, grid = _phase(peaks, weights, dt, period, duration, offset)
    # Inspect evidence over several groups of four beats, without naming beat one.
    aligned = set()
    for pos in peaks[:2]:
        for t in pos * dt:
            beat_index = round((t - phase) / period)
            if abs(t - phase - beat_index * period) <= .10 * period:
                aligned.add(beat_index)
    groups = len({i // 4 for i in aligned})
    grid["aligned_kick_or_snare_beats"] = len(aligned)
    grid["four_beat_groups_with_matches"] = groups
    swing = _swing(peaks[2] * dt, weights[2], phase, period)
    if groups < 2 or len(aligned) < 4:
        swing.update(ratio_pct=None, offset_ms=None, confidence=0.0)
    result.update(bpm=round(bpm, 2), grid=grid, hat_sixteenth_swing=swing)
    return result


def summarize_stems(stems, sample_rate, start_seconds, target_bpm=None):
    """Measure separated channels-first audio. Times refer to the original file."""
    if set(stems) != set(STEMS):
        raise ValueError(f"Expected four stems {STEMS}")
    if not isinstance(sample_rate, int) or not 8000 <= sample_rate <= 192000:
        raise ValueError("Expected an 8–192 kHz sample rate")
    if not math.isfinite(start_seconds) or start_seconds < 0:
        raise ValueError("Expected a nonnegative finite start time")
    if target_bpm is not None and not 50 <= target_bpm <= 210:
        raise ValueError("target_bpm must be 50–210")
    arrays = {key: np.asarray(stems[key]) for key in STEMS}
    shape = arrays["drums"].shape
    if len(shape) != 2 or shape[0] not in (1, 2) or not shape[1]:
        raise ValueError("Stems must be nonempty channels-first mono or stereo arrays")
    if any(x.shape != shape or not np.isfinite(x).all() for x in arrays.values()):
        raise ValueError("Stem lengths and channels must match, with all samples finite")
    frames = shape[1]
    duration = frames / sample_rate
    energy = {key: {"rms_dbfs": _db(_mean_power(x)),
                    "peak_dbfs": _db(float(np.max(np.abs(x))) ** 2)}
              for key, x in arrays.items()}

    # Hold only per-frame features between stems. No waveforms leave this call.
    _, novelty, drums, weights, dt = _band_features(arrays["drums"], sample_rate)
    grid = _grid_stats(novelty, drums, weights, dt, duration, start_seconds, target_bpm)
    drum_times = [pos * dt for pos in drums]
    bass_power, _, bass_peaks, _, _ = _band_features(arrays["bass"], sample_rate)
    spans, bass_gate = _bass_activity(bass_power[:, 0], dt, duration)
    _, _, other_peaks, _, _ = _band_features(arrays["other"], sample_rate)
    other_times = _merge_onsets(other_peaks, dt)
    _, _, vocal_peaks, _, _ = _band_features(arrays["vocals"], sample_rate)
    vocal_times = _merge_onsets(vocal_peaks, dt)
    bass_times = bass_peaks[0] * dt
    kicks = drum_times[0]
    sustained_kicks = [t for t in kicks if any(a + .045 < t < b - .045 for a, b in spans)]
    attack_delays = []
    for t in bass_times:
        if len(kicks):
            nearest = kicks[np.argmin(abs(kicks - t))]
            if abs(t - nearest) <= .22:
                attack_delays.append((nearest, t))

    bins = []
    streams = [*drum_times, bass_times, other_times]
    for frame in range(0, frames, sample_rate):
        end = min(frame + sample_rate, frames)
        a, b = frame / sample_rate, end / sample_rate
        bins.append([
            *_times((a, b), start_seconds),
            *[_db(_mean_power(x[:, frame:end])) for x in arrays.values()],
            *[int(((times >= a) & (times < b)).sum()) for times in streams],
            round(sum(max(0, min(b, stop) - max(a, begin)) for begin, stop in spans) / (b - a), 3),
            int(((vocal_times >= a) & (vocal_times < b)).sum()),
        ])

    return {
        "sample_rate": sample_rate, "channels": shape[0], "frames_per_stem": frames,
        "duration_seconds": round(duration, 6), "finite": True, "energy": energy,
        "bin_columns": ["start_s", "end_s", *[key + "_dbfs" for key in STEMS],
                        "kick_count", "snare_count", "hat_count", "bass_attack_count",
                        "other_attack_count", "bass_active_fraction", "vocals_attack_count"],
        "bins": bins,
        "drum_candidates_seconds": {kind: _times(t, start_seconds) for kind, t in zip(DRUM_BANDS, drum_times)},
        "bass": {
            "attack_candidates_seconds": _times(bass_times, start_seconds),
            "activity_gate_dbfs": bass_gate,
            "active_intervals_seconds": [_times(span, start_seconds) for span in spans],
            "kicks_inside_sustain_seconds": _times(sustained_kicks, start_seconds),
            "nearest_kick_and_bass_attack_seconds": [_times(pair, start_seconds) for pair in attack_delays],
        },
        "other_attack_candidates_seconds": _times(other_times, start_seconds),
        "vocals_attack_candidates_seconds": _times(vocal_times, start_seconds), "drum_grid": grid,
        "limitations": [
            "Drum labels are candidates from 30–180, 180–2200 and 2200–16000 Hz drum-stem attacks. One hit may occupy multiple bands; cymbals and bright snare tails can resemble hats.",
            "RMS dBFS uses both channels; null denotes power at or below -120 dBFS. Counts use a window-relative novelty threshold and an energy floor; amplitudes are comparable across windows, counts are less so.",
            "Bass activity is gated 30–180 Hz energy, with gaps under 45 ms merged and spans under 55 ms ignored. Complements are estimated rests. Window edges can truncate a sustain.",
            "Kick/bass pairs are nearest within 220 ms. A coincident onset can be separation leakage; it does not prove an instrumental double or sidechain setting.",
            "Beat and downbeat phases are provisional. Swing uses observed consecutive even/odd sixteenths in the hat candidate stream; at least eight pairs and repeated beat evidence are required.",
            "Other combines several possible instruments. Vocals names a model output that can include pitched instruments. Attacks do not identify a specific source or patch.",
        ],
    }
