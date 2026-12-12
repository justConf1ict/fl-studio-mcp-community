"""Evidence for mix decisions on aligned renders. All suggestions are previews."""

from pathlib import Path

import numpy as np
import soundfile as sf

from .audio import BANDS, _range, analyze_audio


def detect_frequency_masking(first: str, second: str) -> dict:
    """Rank simultaneous band energy on co-timed stems of equal duration and sample rate."""
    paths = [Path(p).resolve(strict=True) for p in (first, second)]
    if paths[0] == paths[1]:
        raise ValueError("Select two different stems.")
    with sf.SoundFile(paths[0]) as a, sf.SoundFile(paths[1]) as b:
        for file in (a, b):
            _range(file, 0, None)
        if a.samplerate != b.samplerate or a.frames != b.frames:
            raise ValueError("Provide stems from the same time interval at the same sample rate.")
        length = min(a.frames, 4096)
        if length < 256:
            raise ValueError("At least 256 audio frames are required for masking analysis.")
        freq = np.fft.rfftfreq(length, 1/a.samplerate)
        masks = np.array([(freq >= lo) & (freq < hi) for lo, hi in BANDS], dtype=float)
        window = np.hanning(length)[:, None]
        shared = np.zeros(len(BANDS))
        totals = np.zeros((2, len(BANDS)))
        active = 0
        hop = length // 2
        for pos in range(0, a.frames, hop * 64):
            size = min(a.frames-pos, hop*63+length)
            if size < length:
                break
            band_powers = []
            for file in (a, b):
                file.seek(pos)
                data = file.read(size, dtype="float64", always_2d=True)
                if len(data) != size or not np.isfinite(data).all():
                    raise ValueError("Stem truncated or contains nonfinite samples.")
                frames = np.lib.stride_tricks.sliding_window_view(data, length, axis=0)[::hop]
                frames = frames.transpose(0, 2, 1)
                spectral_power = (np.abs(np.fft.rfft(frames * window, axis=1))**2).mean(axis=2)
                power = spectral_power @ masks.T
                band_powers.append(power)
            # Retain absolute level within each frame. Disjoint playback has no common energy.
            x, y = band_powers
            shared += np.minimum(x, y).sum(axis=0)
            totals += np.stack([x.sum(axis=0), y.sum(axis=0)])
            active += int(np.sum((x.sum(axis=1)>1e-12) & (y.sum(axis=1)>1e-12)))
        total = totals.sum()
        bands = [{"band_hz": list(band), "coincident_energy_fraction":
                  float(2*v/total) if total else 0.0} for band, v in zip(BANDS, shared)]
        bands.sort(key=lambda item: item["coincident_energy_fraction"], reverse=True)
        return {"source": "decoded_audio", "stems": [str(p) for p in paths], "bands": bands,
                "overlap_index": float(2*shared.sum()/total) if total else None,
                "coactive_windows": active,
                "method": "50% overlapping Hann windows; minimum band energy in each frame "
                          "normalized by combined in-band power. Requires equally aligned stems "
                          "at the levels used in the mix. Audition high-ranking regions in context."}


def analyze_and_balance_mix(master: str, kick: str | None = None, bass: str | None = None,
                            target_peak_dbtp: float = -1.0) -> dict:
    """Suggest a gain change and listening tests from user-supplied audio measurements."""
    if not -24 <= target_peak_dbtp <= 0:
        raise ValueError("target_peak_dbtp must lie between -24 and 0.")
    if (kick is None) != (bass is None):
        raise ValueError("Provide both kick and bass stems for an overlap measurement.")
    report = analyze_audio(master)
    actions = []
    true_peak = report["clipping"]["true_peak_estimate_dbtp"]
    if true_peak is not None and true_peak > target_peak_dbtp:
        actions.append({"action": "review_output_gain", "evidence_dbtp": true_peak,
                        "target_dbtp": target_peak_dbtp, "proposed_gain_db": target_peak_dbtp-true_peak,
                        "verification": "Render again; measure the new true peak and inspect upstream rails."})
    if report["clipping"]["sample_rail_hits"]:
        actions.append({"action": "inspect_upstream_clipping",
                        "rail_hits": report["clipping"]["sample_rail_hits"],
                        "verification": "Inspect pre-fader stems and audition for distortion."})
    corr = report["stereo"]["correlation"]
    if corr is not None and corr < 0:
        actions.append({"action": "audition_mono_fold_down", "evidence_correlation": corr,
                        "verification": "Check which stereo track loses wanted content in mono."})
    overlap = detect_frequency_masking(kick, bass) if kick and bass else None
    if overlap and overlap["coactive_windows"] and overlap["bands"][0]["coincident_energy_fraction"] > 0.05:
        actions.append({"action": "audition_overlapping_stems", "evidence": overlap["bands"][0],
                        "verification": "Solo both stems together. Try a level, arrangement or sidechain "
                                        "change on a copy and compare aligned, loudness-matched renders."})
    return {"mode": "preview", "master": report, "masking": overlap, "proposals": actions,
            "next_measurement": "After applying a chosen adjustment to the FLP copy, save, "
                                "render a new WAV and call compare_audio on both outputs."}
