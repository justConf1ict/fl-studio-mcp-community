"""Process entry point for in-memory, hash-pinned HTDemucs inference."""

import hashlib
import io
import json
import math
import sys
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path


CHECKSUM = "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4"


def _verified_checkpoint(path):
    with path.open("rb") as handle:
        content = handle.read(84_141_911 + 1)
    if hashlib.sha256(content).hexdigest() != CHECKSUM:
        raise RuntimeError("Checkpoint SHA-256 does not match the supported UVR htdemucs file")
    return io.BytesIO(content)


def load_checkpoint(path):
    content = _verified_checkpoint(path)
    import numpy as np
    import torch
    from demucs.htdemucs import HTDemucs
    from demucs.states import load_model

    # These are the only types used by the pinned v4 checkpoint beyond torch's defaults.
    # Modern NumPy renamed core to _core; the checkpoint uses the old module path.
    from numpy.core.multiarray import scalar
    allowed = [HTDemucs, Fraction, np.dtype, (scalar, "numpy.core.multiarray.scalar"),
               type(np.dtype(np.float32)), type(np.dtype(np.float64))]
    with torch.serialization.safe_globals(allowed):
        package = torch.load(content, weights_only=True, map_location="cpu")
    return load_model(package).eval()


def measure(source, start, end, checkpoint, bpm):
    import numpy as np
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from scipy.signal import resample_poly
    from .reference_metrics import summarize_stems

    with sf.SoundFile(source) as handle:
        rate = handle.samplerate
        if handle.channels not in (1, 2) or not 8000 <= rate <= 192000:
            raise ValueError("Use a mono or stereo reference sampled at 8–192 kHz")
        if end > len(handle) / rate:
            raise ValueError(f"Window ends after the reference ({len(handle) / rate:.6f} seconds)")
        first, last = round(start * rate), round(end * rate)
        handle.seek(first)
        audio = handle.read(last - first, dtype="float32", always_2d=True)
    if len(audio) != last - first or not np.isfinite(audio).all():
        raise ValueError("Incomplete or non-finite decoded window")

    model = load_checkpoint(checkpoint)
    model_rate = model.samplerate
    divisor = math.gcd(rate, model_rate)
    wave = resample_poly(audio.T, model_rate // divisor, rate // divisor, axis=-1)
    tensor = torch.from_numpy(np.ascontiguousarray(wave))
    if tensor.shape[0] == 1:
        tensor = tensor.expand(model.audio_channels, -1)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    with torch.inference_mode():
        # Demucs uses the mono reference for its input level. Perfectly
        # out-of-phase stereo needs a stereo fallback to keep the waveform finite.
        mono = tensor.mean(0)
        center = mono.mean()
        scale = mono.std()
        if scale < 1e-8:
            scale = tensor.std().clamp(min=1e-8)
        output = apply_model(model, ((tensor - center) / scale)[None], device=device,
                             shifts=0, split=True, overlap=.25, progress=False)[0]
        output = (output * scale + center).cpu().numpy()
    if output.shape != (len(model.sources), model.audio_channels, tensor.shape[-1]):
        raise RuntimeError("Demucs output shape does not match the model and decoded window")
    stems = dict(zip(model.sources, output, strict=True))
    metrics = summarize_stems(stems, model_rate, first / rate, bpm)
    return {
        "analysis_mode": "stems", "model": "htdemucs", "checkpoint_sha256": CHECKSUM,
        "demucs_version": version("demucs"), "torch_version": str(torch.__version__),
        "device": device, "stem_names": list(model.sources), "source": str(source),
        "window": {"start_seconds": first / rate, "end_seconds": last / rate,
                   "source_frames": last - first, "source_sample_rate": rate},
        "metrics": metrics,
        "limitations": ["Separated tracks are estimates and can contain leakage.",
                        "The other stem combines instruments. Timing near window edges is approximate."],
    }


def main():
    try:
        source, start, end, checkpoint, *bpm = sys.argv[1:]
        summary = measure(source, float(start), float(end), Path(checkpoint),
                          float(bpm[0]) if bpm else None)
        print(json.dumps(summary, ensure_ascii=True, allow_nan=False))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
