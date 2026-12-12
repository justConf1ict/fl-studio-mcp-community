"""Bounded-memory measurements of decoded mono or stereo audio."""

import hashlib
import math
import os
from pathlib import Path
import tempfile

import numpy as np
from scipy import signal
import soundfile as sf


SECTIONS = ("spectrum", "loudness", "dynamics", "stereo", "clipping", "rhythm_pitch")
BANDS = ((20, 60), (60, 150), (150, 300), (300, 1000), (1000, 4000),
         (4000, 10000), (10000, 20000))


def _db(amplitude):
    return float(20 * math.log10(amplitude)) if amplitude > 0 else None


def _lu(power):
    return float(-0.691 + 10 * math.log10(power)) if power > 0 else None


def _range(file, start_seconds, end_seconds):
    if file.channels not in (1, 2) or not 8000 <= file.samplerate <= 384000:
        raise ValueError("Use mono or stereo audio at 8–384 kHz.")
    rate = file.samplerate
    if not math.isfinite(start_seconds) or start_seconds < 0:
        raise ValueError("start_seconds must be finite and nonnegative.")
    if end_seconds is not None and not math.isfinite(end_seconds):
        raise ValueError("end_seconds must be finite.")
    first = round(start_seconds * rate)
    last = file.frames if end_seconds is None else round(end_seconds * rate)
    if not 0 <= first < last <= file.frames:
        raise ValueError("The requested interval must contain audio and fit within the file.")
    return first, last


def extract_audio_range(path: str, destination: str, start_seconds: float, end_seconds: float) -> dict:
    """Export [start, end) from a lossless WAV, preserving the decoded sample values."""
    source = Path(path).resolve(strict=True)
    dest = Path(destination).resolve()
    if dest.suffix.casefold() != ".wav":
        raise ValueError("Choose a new .wav destination.")
    if dest.exists():
        raise FileExistsError(dest)
    with sf.SoundFile(source) as reader:
        if reader.format not in {"WAV", "WAVEX", "RF64"} or reader.subtype not in {
            "PCM_U8", "PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE",
        }:
            raise ValueError("Select a WAV containing uncompressed PCM or floating-point samples.")
        if end_seconds is None or end_seconds > reader.frames / reader.samplerate:
            raise ValueError("end_seconds must be within the recording.")
        first, last = _range(reader, start_seconds, end_seconds)
        dtype = {"FLOAT": "float32", "DOUBLE": "float64"}.get(reader.subtype, "int32")
        sample_hash = hashlib.sha256()
        reader.seek(first)
        # Stage next to the destination so listeners see only a verified, complete file.
        fd, temporary = tempfile.mkstemp(suffix=".wav", dir=dest.parent)
        os.close(fd)
        temp = Path(temporary)
        try:
            with sf.SoundFile(temp, "w", samplerate=reader.samplerate, channels=reader.channels,
                              subtype=reader.subtype, format=reader.format, endian=reader.endian) as writer:
                remaining = last-first
                while remaining:
                    count = min(65536, remaining)
                    block = reader.read(count, dtype=dtype, always_2d=True)
                    if len(block) != count:
                        raise ValueError("Source WAV ended before the selected range.")
                    sample_hash.update(block)
                    writer.write(block)
                    remaining -= count
            with sf.SoundFile(temp) as verify:
                meta = (verify.frames, verify.samplerate, verify.channels, verify.format, verify.subtype)
                wanted = (last-first, reader.samplerate, reader.channels, reader.format, reader.subtype)
                if meta != wanted:
                    raise ValueError("Range export failed audio format or frame-count readback.")
                actual = hashlib.sha256()
                for block in verify.blocks(blocksize=65536, dtype=dtype, always_2d=True):
                    actual.update(block)
                if actual.digest() != sample_hash.digest():
                    raise ValueError("Exported samples differ from the selected input frames.")
            if os.name == "nt":
                os.rename(temp, dest)
            else:
                os.link(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
        return {"source": "decoded_audio", "input": str(source), "path": str(dest),
                "start_frame": first, "end_frame_exclusive": last, "frames": last-first,
                "rate_hz": reader.samplerate, "channels": reader.channels,
                "format": reader.format, "subtype": reader.subtype,
                "sample_sha256": sample_hash.hexdigest(), "hash_dtype": dtype,
                "start_seconds": first/reader.samplerate, "end_seconds": last/reader.samplerate}


def _spectrum(freq, density):
    total = float(np.sum(density))
    bands = {}
    for low, high in BANDS:
        mask = (freq >= low) & (freq < high)
        bands[f"{low}-{high}"] = (float(density[mask].sum() / total)
                                   if total and mask.any() else None)
    return {"band_power_fractions": bands,
            "dominant_bin_hz": float(freq[np.argmax(density)]) if total else None,
            "centroid_hz": float(np.dot(freq, density) / total) if total else None,
            "bin_width_hz": float(freq[1] - freq[0])}


def _pitch(block, rate):
    # A single prominent periodic component; chords and transients can be ambiguous.
    window = block[:int(0.09 * rate)]
    if len(window) < rate * 0.06:
        return None
    y = window[:, np.argmax(np.sum(window**2, axis=0))]
    y = y - np.mean(y)
    energy = np.dot(y, y)
    if energy <= 1e-10:
        return None
    corr = signal.correlate(y, y, mode="full", method="fft")[len(y)-1:] / energy
    peaks = signal.find_peaks(corr[:int(rate / 45) + 1], height=0.5)[0]
    eligible = peaks[peaks >= rate / 1500]
    if len(eligible) == 0:
        return None
    peaks = eligible[corr[eligible] >= 0.9 * corr[eligible].max()]
    return float(rate / peaks[0])


def _rhythm(envelope, pitches):
    energy = np.asarray(envelope)
    rises = np.maximum(0, np.diff(energy, prepend=energy[0])) if len(energy) else energy
    reference = float(energy.max(initial=0))
    onsets, _ = signal.find_peaks(rises, height=max(reference * 0.03, 1e-5), distance=5)
    tempo = None
    if len(onsets) >= 4 and len(rises) >= 200:
        # 10 ms frames. Only report a BPM where the envelope repeats appreciably.
        corr = signal.correlate(rises, rises, mode="full", method="fft")[len(rises)-1:]
        lags = signal.find_peaks(corr[:102])[0]
        lags = lags[(lags >= 30) & (lags <= 100)]
        if len(lags) and corr[0] > 0:
            best = int(lags[np.argmax(corr[lags])])
            if corr[best] / corr[0] > 0.2:
                tempo = round(6000 / best, 2)
    return {"onset_count_estimate": int(len(onsets)), "onset_rate_per_sec":
            len(onsets) / (len(energy) / 100) if len(energy) else None,
            "tempo_estimate_bpm": tempo,
            "median_periodic_pitch_hz": float(np.median(pitches)) if pitches else None,
            "periodic_windows": len(pitches),
            "interpretation": "Onset and tempo estimates use 10 ms RMS changes. "
            "Pitch samples one 90 ms window per second; use an isolated pitched stem."}


def _loudness(tenths):
    """K-weighted power in consecutive 100 ms frames, gated at 400 ms."""
    values = np.array(tenths, dtype=float)
    integrated = short_max = short_last = None
    if len(values) >= 4:
        windows = np.convolve(values, np.ones(4) / 4, mode="valid")
        absolute = windows[windows > 10 ** ((-70 + 0.691) / 10)]
        if len(absolute):
            retained = absolute[absolute > absolute.mean() / 10]
            integrated = _lu(retained.mean())
    if len(values) >= 30:
        short = np.convolve(values, np.ones(30) / 30, mode="valid")
        short_max, short_last = _lu(short.max()), _lu(short[-1])
    return {"integrated_lufs": integrated, "short_term_max_lufs": short_max,
            "short_term_last_lufs": short_last,
            "method": "BS.1770 K-weighted gated 400 ms; ungated 3 s short-term, 100 ms hops."}


def _plot(path, peaks, freq, density, duration):
    from matplotlib.figure import Figure
    target = Path(path)
    if target.suffix.lower() != ".png":
        raise ValueError("plot_path requires a new .png file.")
    fig = Figure(figsize=(9, 5), layout="constrained")
    wave, spectrum = fig.subplots(2)
    pos = np.linspace(0, duration, len(peaks), endpoint=False)
    wave.fill_between(pos, [v[0] for v in peaks], [v[1] for v in peaks], color="#247487")
    wave.set(xlabel="Time in selection (s)", ylabel="Sample envelope")
    spectral_db = 10*np.log10(np.maximum(density[1:], 1e-16))
    spectrum.semilogx(freq[1:], spectral_db, color="#984a21")
    spectrum.set(xlabel="Frequency (Hz)", ylabel="PSD (dBFS/Hz)")
    with target.open("xb") as handle:
        fig.savefig(handle, format="png")
    return str(target.resolve())


def analyze_audio(path: str, section: str = "all", start_seconds: float = 0,
                  end_seconds: float | None = None, plot_path: str | None = None) -> dict:
    """Measure actual decoded samples. JSON null denotes an inapplicable measurement."""
    if section not in ("all", *SECTIONS):
        raise ValueError(f"Unknown analysis section {section!r}.")
    wants = set(SECTIONS) if section == "all" else {section}
    file_path = Path(path).resolve(strict=True)
    peak = true_peak = squares = 0.0
    rails = 0
    tenths, envelope, pitches, wave_points = [], [], [], []
    with sf.SoundFile(file_path) as file:
        first, last = _range(file, start_seconds, end_seconds)
        rate, channels, subtype = file.samplerate, file.channels, file.subtype
        channels_sum = np.zeros(channels)
        products = np.zeros((channels, channels))
        left_rail = -1.0
        bits = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "PCM_U8": 8, "PCM_S8": 8}.get(subtype)
        right_rail = 1.0 - 2.0 ** (1-bits) if bits else 1.0
        freq = np.fft.rfftfreq(4096, 1/rate)
        density = np.zeros(len(freq))
        if "loudness" in wants:
            from pyloudnorm import IIRfilter
            # De Man's parameterization in pyloudnorm reproduces the reference filters.
            filters = [IIRfilter(3.99984385397, 0.7071752369554193, 1681.9744509555319,
                                 rate, "high_shelf_DeMan"),
                       IIRfilter(0.0, 0.5003270373253953, 38.13547087613982,
                                 rate, "high_pass_DeMan")]
            sos = np.array([np.r_[stage.b, stage.a] for stage in filters])
            state = np.zeros((len(filters), 2, channels))
        for pos in range(first, last, rate):
            end = min(pos + rate, last)
            # Include neighboring samples for interpolation at internal block boundaries.
            pad_start, pad_end = max(first, pos-32), min(last, end+32)
            file.seek(pad_start)
            extended = file.read(pad_end-pad_start, always_2d=True, dtype="float64")
            if len(extended) != pad_end-pad_start or not np.isfinite(extended).all():
                raise ValueError("Audio truncated or contains nonfinite samples.")
            offset = pos - pad_start
            data = extended[offset:offset + end-pos]
            power = np.mean(np.square(data), axis=1)
            peak = max(peak, float(np.abs(data).max()))
            squares += float(np.sum(power))
            if wants & {"clipping", "dynamics"}:
                up = signal.resample_poly(extended, 4, 1, axis=0, window=("kaiser", 8.6))
                aligned = up[4*offset:4*(offset + len(data))]
                true_peak = max(true_peak, peak, float(np.max(np.abs(aligned))))
                rails += int(np.count_nonzero((data <= left_rail) | (data >= right_rail)))
            if "loudness" in wants:
                weighted, state = signal.sosfilt(sos, data, axis=0, zi=state)
                wpower = np.sum(np.square(weighted), axis=1)
                stops = np.rint(np.arange(11) * rate / 10).astype(int)
                tenths.extend(float(wpower[a:b].mean()) for a, b in zip(stops, stops[1:]) if b <= len(data))
            if "stereo" in wants and channels == 2:
                channels_sum += data.sum(axis=0)
                products += data.T @ data
            if "spectrum" in wants or plot_path:
                _, psd = signal.welch(data, fs=rate, nfft=4096, nperseg=min(4096, len(data)),
                                      detrend=False, axis=0, scaling="density")
                density += psd.mean(axis=1) * len(data)
            if wants & {"dynamics", "rhythm_pitch"} or plot_path:
                stops = np.unique(np.minimum(np.rint(np.arange(101) * rate / 100).astype(int), len(data)))
                envelope.extend(np.sqrt(np.add.reduceat(power, stops[:-1]) / np.diff(stops)))
                if plot_path:
                    mono_min = data.min(axis=1)
                    mono_max = data.max(axis=1)
                    wave_points.extend(zip(np.minimum.reduceat(mono_min, stops[:-1]),
                                           np.maximum.reduceat(mono_max, stops[:-1])))
            if "rhythm_pitch" in wants:
                pitch = _pitch(data, rate)
                if pitch is not None:
                    pitches.append(pitch)
        count = last-first
        rms = math.sqrt(squares / count)
        result = {"source": "decoded_audio", "path": str(file_path), "frames": count,
                  "rate_hz": rate, "channels": channels, "subtype": subtype,
                  "start_seconds": first/rate, "end_seconds": last/rate, "duration_seconds": count/rate}
        if "dynamics" in wants:
            active = np.asarray(envelope)
            active = active[active > 1e-6]
            spread = None
            if len(active) >= 2:
                lo, hi = np.percentile(active, [10, 95])
                spread = _db(hi/lo)
            result["dynamics"] = {"sample_peak_dbfs": _db(peak), "true_peak_estimate_dbtp": _db(true_peak),
                                  "rms_dbfs": _db(rms), "crest_factor_db": _db(peak/rms) if rms else None,
                                  "active_frame_dynamic_range_db": spread,
                                  "range_method": "P95 minus P10 RMS level in 10 ms frames above -120 dBFS."}
        if "clipping" in wants:
            result["clipping"] = {"sample_rail_hits": rails, "sample_peak_dbfs": _db(peak),
                                  "true_peak_estimate_dbtp": _db(true_peak),
                                  "intersample_over": bool(true_peak > 1 and peak <= 1),
                                  "method": "PCM rail or float full-scale hits; 4x FIR true-peak estimate."}
        if "stereo" in wants:
            corr = side_ratio = None
            if channels == 2:
                cov = products - np.outer(channels_sum, channels_sum)/count
                if cov[0,0] > 0 and cov[1,1] > 0:
                    corr = float(np.clip(cov[0,1]/math.sqrt(cov[0,0]*cov[1,1]), -1, 1))
                if np.trace(products) > 0:
                    side_ratio = float(np.clip(0.5-products[0,1]/np.trace(products), 0, 1))
            # Power of (L+R)/2 relative to the average channel power. Keep null for
            # silence, mono input and exact cancellation instead of serializing infinity.
            loss = -10 * math.log10(1 - side_ratio) if side_ratio is not None and side_ratio < 1 else None
            result["stereo"] = {"correlation": corr, "side_power_fraction": side_ratio,
                                "mono_fold_loss_db": loss, "mono_cancelled": side_ratio == 1}
        if "loudness" in wants:
            result["loudness"] = _loudness(tenths)
        if "spectrum" in wants:
            result["spectrum"] = _spectrum(freq, density)
        if "rhythm_pitch" in wants:
            result["rhythm_pitch"] = _rhythm(envelope, pitches)
        if plot_path:
            result["plot"] = _plot(plot_path, wave_points, freq, density/count, count/rate)
        return result


def compare_audio(before: str, after: str) -> dict:
    """Signed level differences after minus before; retains each render's measurements."""
    a, b = analyze_audio(before), analyze_audio(after)
    differences = {}
    for family, key in [("dynamics", "rms_dbfs"), ("dynamics", "true_peak_estimate_dbtp"),
                        ("dynamics", "crest_factor_db"), ("loudness", "integrated_lufs"),
                        ("stereo", "correlation")]:
        x, y = a[family][key], b[family][key]
        differences[key] = y-x if x is not None and y is not None else None
    return {"before": a, "after": b, "after_minus_before": differences,
            "matching_format_and_length": all(a[k] == b[k] for k in ("rate_hz", "channels", "frames")),
            "comparison": "Whole-file statistics. Verify musical alignment and audition at matched loudness."}
