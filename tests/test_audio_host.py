"""Opt-in FL command-line integration; requires an authorized, audible saved song."""

import json
import os
from pathlib import Path

import pytest

from fl_agent.audio import analyze_audio
from fl_agent.render import render_audio, render_stems


@pytest.mark.skipif(not os.getenv("FL_RENDER_TEST_PROJECT"), reason="Set FL_RENDER_TEST_PROJECT to an audible FLP.")
def test_real_host_render(tmp_path):
    project = os.environ["FL_RENDER_TEST_PROJECT"]
    output = Path(os.environ.get("FL_RENDER_TEST_OUTPUT", tmp_path)).resolve(strict=True)
    timeout = int(os.environ.get("FL_RENDER_TEST_TIMEOUT", "300"))
    report = render_audio(project, str(output), timeout)
    audio = report["files"][0]
    assert audio["frames"] > 0 and audio["peak_linear"] > 1e-6, report
    report["analysis"] = analyze_audio(audio["path"])
    (Path(report["job_dir"]) / "render-report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(report["job_dir"])


@pytest.mark.skipif(not os.getenv("FL_RENDER_TEST_STEMS"), reason="Set FL_RENDER_TEST_STEMS to exact WAV filenames.")
def test_real_host_stems(tmp_path):
    project = os.environ["FL_RENDER_TEST_PROJECT"]
    expected = json.loads(os.environ["FL_RENDER_TEST_STEMS"])
    output = Path(os.environ.get("FL_RENDER_TEST_OUTPUT", tmp_path)).resolve(strict=True)
    report = render_stems(project, str(output), expected)
    assert all(stem["peak_linear"] > 1e-6 for stem in report["files"]), report
