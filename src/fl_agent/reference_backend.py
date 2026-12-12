"""Run bounded, local source separation in an optional Python environment."""

import json
import math
import os
from pathlib import Path
import subprocess
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .projects import workspace
from .reference_audio import _input
from .reference_metrics import STEMS
from .reference_worker import CHECKSUM


MAX_WINDOW_SECONDS = 30
CHECKPOINT = "955717e8-8726e21a.th"


class ReferenceBackendError(RuntimeError):
    code = "REFERENCE_BACKEND_ERROR"


class _MeasuredWindow(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)

    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    source_frames: int = Field(gt=0)
    source_sample_rate: int = Field(ge=8000, le=192000)


class _StemSummary(BaseModel):
    model_config = ConfigDict(strict=True)

    analysis_mode: Literal["stems"]
    model: Literal["htdemucs"]
    checkpoint_sha256: str = Field(pattern=rf"^{CHECKSUM}$")
    demucs_version: str
    torch_version: str
    device: Literal["cpu", "cuda"]
    stem_names: list[str] = Field(min_length=len(STEMS), max_length=len(STEMS))
    source: str
    window: _MeasuredWindow
    metrics: dict[str, object]
    limitations: list[str]


def analyze_stem_window(path, start_seconds, end_seconds, *, model_repo=None, target_bpm=None) -> dict:
    """Return measurements only. The child owns all decoded and separated audio."""
    if not all(math.isfinite(t) for t in (start_seconds, end_seconds)):
        raise ValueError("Window times must be finite")
    if start_seconds < 0 or not 1 <= end_seconds - start_seconds <= MAX_WINDOW_SECONDS:
        raise ValueError("Choose a nonnegative start and a window of 1–30 seconds")
    if target_bpm is not None and not 50 <= target_bpm <= 210:
        raise ValueError("target_bpm must be 50–210")
    source = _input(path)
    root = Path(__file__).resolve().parents[2]
    executable = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    python = Path(os.getenv("FL_AGENT_DEMUCS_PYTHON", root / ".venv-demucs" / executable))
    if not python.is_file():
        raise ReferenceBackendError("Missing Demucs worker interpreter at " + str(python)
                           + ". Configure FL_AGENT_DEMUCS_PYTHON or install the project .venv-demucs.")
    default_repo = Path(os.getenv("LOCALAPPDATA", "")) / (
        "Programs/Ultimate Vocal Remover/models/Demucs_Models/v3_v4_repo")
    repo = Path(model_repo or os.getenv("FL_AGENT_DEMUCS_REPO", default_repo))
    checkpoint = (repo / CHECKPOINT).resolve()
    if not checkpoint.is_file():
        raise ReferenceBackendError(f"Missing local htdemucs checkpoint {checkpoint}. Set FL_AGENT_DEMUCS_REPO.")
    cache = workspace() / ".cache" / "demucs-runtime"
    cache.mkdir(exist_ok=True, parents=True)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               TMP=str(cache), TEMP=str(cache), TMPDIR=str(cache),
               TORCH_HOME=str(cache / "torch"), CUDA_CACHE_PATH=str(cache / "cuda"),
               TORCHINDUCTOR_CACHE_DIR=str(cache / "inductor"))
    args = [str(python), "-s", "-m", "fl_agent.reference_worker", str(source),
            str(start_seconds), str(end_seconds), str(checkpoint)]
    if target_bpm is not None:
        args.append(str(target_bpm))
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=180, env=env, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReferenceBackendError(f"Demucs worker could not finish: {exc}") from exc
    if result.returncode:
        detail = result.stderr.strip()[-1800:] or f"worker exit {result.returncode}"
        if result.returncode == 2:
            raise ValueError(detail)
        raise ReferenceBackendError(f"Demucs worker failed: {detail}")
    try:
        summary = json.loads(result.stdout)
        validated = _StemSummary.model_validate(summary)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ReferenceBackendError("Demucs worker returned an invalid summary") from exc
    if (set(validated.stem_names) != set(STEMS)
            or validated.window.start_seconds >= validated.window.end_seconds):
        raise ReferenceBackendError("Demucs worker returned an invalid summary")
    return summary
