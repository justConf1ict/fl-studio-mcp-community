"""Worker boundaries that can be exercised without installing torch in the server."""

import json
import sys
from types import SimpleNamespace

import pytest

from fl_agent import reference_backend as backend
from fl_agent.reference_worker import _verified_checkpoint


def test_rejects_modified_checkpoint_before_deserialization(tmp_path):
    path = tmp_path / backend.CHECKPOINT
    path.write_bytes(b"invalid local model")
    with pytest.raises(RuntimeError, match="SHA-256"):
        _verified_checkpoint(path)


@pytest.mark.parametrize("response", [
    None,
    "invalid worker result",
    "[]",
    {"analysis_mode": "mix"},
    {"checkpoint_sha256": "0" * 64},
    {"stem_names": ["drums", "bass", "other", "other"]},
    {"window": {"start_seconds": 5, "end_seconds": 1,
                "source_frames": 80000, "source_sample_rate": 16000}},
])
def test_worker_uses_private_handles_and_validates_the_receipt(tmp_path, monkeypatch, response):
    source = tmp_path / "reference.wav"
    source.touch()
    (tmp_path / backend.CHECKPOINT).touch()
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_DEMUCS_PYTHON", sys.executable)

    summary = {
        "analysis_mode": "stems",
        "model": "htdemucs",
        "checkpoint_sha256": backend.CHECKSUM,
        "demucs_version": "4.0.1",
        "torch_version": "2.6.0",
        "device": "cpu",
        "stem_names": ["drums", "bass", "other", "vocals"],
        "source": str(source),
        "window": {"start_seconds": 0, "end_seconds": 5,
                   "source_frames": 80000, "source_sample_rate": 16000},
        "metrics": {"finite": True},
        "limitations": ["Separated tracks can contain leakage."],
    }
    if isinstance(response, dict):
        summary.update(response)
    stdout = response if isinstance(response, str) else json.dumps(summary)

    def fake_run(argv, **options):
        assert argv[0] == sys.executable
        assert "fl_agent.reference_worker" in argv
        assert options["stdin"] == backend.subprocess.DEVNULL
        assert options["capture_output"] and 0 < options["timeout"] <= 180
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(backend.subprocess, "run", fake_run)
    if response is None:
        assert backend.analyze_stem_window(source, 0, 5, model_repo=tmp_path) == summary
    else:
        with pytest.raises(backend.ReferenceBackendError, match="invalid summary"):
            backend.analyze_stem_window(source, 0, 5, model_repo=tmp_path)


@pytest.mark.parametrize("start,end", [(0, float("inf")), (-1, 3), (10, 10.5), (1, 32)])
def test_window_bounded_before_decode(start, end):
    with pytest.raises(ValueError, match="indow"):
        backend.analyze_stem_window("reference.wav", start, end)
