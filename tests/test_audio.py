import hashlib
from io import BytesIO, SEEK_END
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyloudnorm
import pytest
import soundfile as sf

from fl_agent import render
from fl_agent.audio import analyze_audio, compare_audio
from fl_agent.mix import analyze_and_balance_mix, detect_frequency_masking
from fl_agent.render import _stage_relative_samples, _wav_evidence, render_audio, render_stems
from fl_agent.flp_events import encode, string


RATE = 48000


def wav(path, samples, subtype="FLOAT"):
    sf.write(path, samples, RATE, subtype=subtype)
    return str(path)


def sine(hz=1000, seconds=4, level=.25):
    return level*np.sin(np.arange(round(seconds*RATE))*2*np.pi*hz/RATE)


def test_level_frequency_pitch_and_lufs(tmp_path):
    tone = sine()
    data = np.column_stack([tone, tone])
    report = analyze_audio(wav(tmp_path / "tone.wav", data))
    json.dumps(report, allow_nan=False)
    dynamics = report["dynamics"]
    assert dynamics["sample_peak_dbfs"] == pytest.approx(-12.041, abs=.005)
    assert dynamics["rms_dbfs"] == pytest.approx(-15.051, abs=.005)
    assert dynamics["crest_factor_db"] == pytest.approx(3.0103, abs=.005)
    assert report["stereo"]["correlation"] == pytest.approx(1)
    assert report["stereo"]["mono_fold_loss_db"] == pytest.approx(0, abs=1e-7)
    assert report["spectrum"]["dominant_bin_hz"] == pytest.approx(1000, abs=12)
    assert report["rhythm_pitch"]["median_periodic_pitch_hz"] == pytest.approx(1000, rel=.02)
    expected = pyloudnorm.Meter(RATE, filter_class="DeMan").integrated_loudness(data)
    assert report["loudness"]["integrated_lufs"] == pytest.approx(expected, abs=.005)
    assert report["loudness"]["short_term_last_lufs"] == pytest.approx(expected, abs=.05)


def test_loudness_with_gated_passages(tmp_path):
    tone = sine(seconds=2)
    data = np.concatenate([tone * 0, tone, tone * 0.5, tone * 0.00001])
    report = analyze_audio(wav(tmp_path / "music.wav", data), section="loudness")
    ref = pyloudnorm.Meter(RATE, filter_class="DeMan").integrated_loudness(data)
    assert report["loudness"]["integrated_lufs"] == pytest.approx(ref, abs=.02)


def test_silence_short_files_and_intervals(tmp_path):
    path = wav(tmp_path / "silence.wav", np.zeros(4096))
    report = analyze_audio(path, start_seconds=.02)
    assert report["frames"] == 4096-960
    assert report["dynamics"]["rms_dbfs"] is None
    assert report["loudness"]["short_term_last_lufs"] is None
    assert report["rhythm_pitch"]["tempo_estimate_bpm"] is None
    assert report["stereo"]["correlation"] is None
    assert report["stereo"]["mono_fold_loss_db"] is None and not report["stereo"]["mono_cancelled"]
    json.dumps(report, allow_nan=False)
    for start, end in ((1, None), (.02, .02), (-1, None), (0, 2)):
        with pytest.raises(ValueError):
            analyze_audio(path, start_seconds=start, end_seconds=end)


def test_true_peak_intersample_and_pcm_rails(tmp_path):
    nyquist_quarter = 1.12*np.sin(np.arange(RATE)*np.pi/2 + np.pi/4)
    path = wav(tmp_path / "inter.wav", nyquist_quarter)
    report = analyze_audio(path, section="clipping")["clipping"]
    assert report["sample_rail_hits"] == 0
    assert report["true_peak_estimate_dbtp"] > 0
    assert report["intersample_over"]
    pcm = wav(tmp_path / "rails.wav", np.array([-1, 0, 32767/32768]), "PCM_16")
    assert analyze_audio(pcm, "clipping")["clipping"]["sample_rail_hits"] == 2


def test_compare_and_preview(tmp_path):
    data = sine(seconds=4, level=1.02)
    loud = wav(tmp_path / "before.wav", np.column_stack([data, -data]))
    quiet = wav(tmp_path / "after.wav", np.column_stack([data/2, -data/2]))
    comparison = compare_audio(loud, quiet)
    assert comparison["before"]["stereo"]["mono_cancelled"]
    assert comparison["before"]["stereo"]["mono_fold_loss_db"] is None
    one_sided = wav(tmp_path / "left.wav", np.column_stack([data, np.zeros_like(data)]))
    assert analyze_audio(one_sided, "stereo")["stereo"]["mono_fold_loss_db"] == pytest.approx(3.0103, abs=.001)
    assert comparison["after_minus_before"]["rms_dbfs"] == pytest.approx(-6.0206, abs=.002)
    plan = analyze_and_balance_mix(loud)
    assert plan["mode"] == "preview"
    assert plan["proposals"][0]["proposed_gain_db"] < 0
    assert "audition_mono_fold_down" in [a["action"] for a in plan["proposals"]]


def test_masking_requires_spectral_and_temporal_coincidence(tmp_path):
    bass = sine(90, seconds=1)
    empty = np.zeros_like(bass)
    left = wav(tmp_path / "kick.wav", np.r_[bass, empty])
    simultaneous = wav(tmp_path / "bass.wav", np.r_[bass, empty])
    stagger = wav(tmp_path / "alternate.wav", np.r_[empty, bass])
    high = wav(tmp_path / "high.wav", np.r_[sine(4000, seconds=1), empty])
    assert detect_frequency_masking(left, simultaneous)["overlap_index"] > .99
    assert detect_frequency_masking(left, stagger)["overlap_index"] < .02
    assert detect_frequency_masking(left, high)["overlap_index"] < .02
    with pytest.raises(ValueError, match="same time interval"):
        detect_frequency_masking(left, wav(tmp_path / "short.wav", bass))


def test_plot_is_new_and_valid_png(tmp_path):
    path = wav(tmp_path / "tone.wav", sine(seconds=.15))
    plot = tmp_path / "spectrum.png"
    result = analyze_audio(path, section="spectrum", plot_path=str(plot))
    assert Path(result["plot"]).read_bytes().startswith(b"\x89PNG")
    with pytest.raises(FileExistsError):
        analyze_audio(path, section="spectrum", plot_path=str(plot))


def test_renderer_preconditions_and_real_decode(tmp_path, monkeypatch):
    project = tmp_path / "sample.flp"
    project.write_bytes(b"FLhd" + bytes(40))
    monkeypatch.delenv("FL_STUDIO_EXE", raising=False)
    with pytest.raises(RuntimeError, match="HOST_REQUIRED"):
        render_audio(str(project), str(tmp_path))
    for names in ([], ["project.wav"], ["../bad.wav"], ["a.wav", "A.wav"]):
        with pytest.raises(ValueError):
            render_stems(str(project), str(tmp_path), names)
    path = wav(tmp_path / "master.wav", sine(seconds=.1))
    assert _wav_evidence(Path(path))["frames"] == 4800


def test_render_dialog_timeout_is_bounded_to_the_export_process(tmp_path, monkeypatch):
    project, executable = tmp_path / "source.flp", tmp_path / "FL64.exe"
    original = encode(bytes.fromhex("464c686406000000000001006000"), [])
    project.write_bytes(original)
    executable.touch()
    monkeypatch.setenv("FL_STUDIO_EXE", str(executable))
    monkeypatch.setattr(render, "os", SimpleNamespace(name="nt", getenv=os.getenv))
    monkeypatch.setattr(render.subprocess, "CREATE_NO_WINDOW", 0, raising=False)

    def blocked_export(args, *, cwd, timeout, creationflags, check):
        assert args[:2] == [str(executable), "/Ewav"]
        assert cwd == executable.parent and timeout == 2 and check is False
        snapshot = Path(args[-1])
        assert snapshot != project and snapshot.read_bytes() == original
        raise subprocess.TimeoutExpired(args, timeout)

    monkeypatch.setattr(render.subprocess, "run", blocked_export)
    with pytest.raises(RuntimeError, match="RENDER_TIMEOUT"):
        render_audio(str(project), str(tmp_path), timeout_seconds=2)
    assert project.read_bytes() == original


@pytest.mark.parametrize("change, first_stable_poll", [
    ("stable", 1), ("rewrite", 2), ("replacement", 2), ("missing", 3),
    ("during_own_read", 2), ("during_later_read", 2),
    ("churn", 0), ("bad_header", 0), ("unfinished", 4),
])
def test_render_verifies_a_stable_complete_stem_set(tmp_path, monkeypatch, change, first_stable_poll):
    project, executable = tmp_path / "source.flp", tmp_path / "FL64.exe"
    source_data = encode(bytes.fromhex("464c686406000000000001006000"), [])
    project.write_bytes(source_data)
    executable.touch()
    monkeypatch.setenv("FL_STUDIO_EXE", str(executable))
    monkeypatch.setattr(render, "os", SimpleNamespace(name="nt", getenv=os.getenv))
    monkeypatch.setattr(render.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    stems = ("Kick.wav", "Hat.wav")
    job = None
    elapsed = 0.0
    polls = 0
    changed_during_read = False

    def fake_export(args, **kwargs):
        nonlocal job
        job = Path(args[-1]).parent
        for name in stems:
            wav(job / name, np.full(256, 0.25))
        if change in {"bad_header", "unfinished"}:
            kick = job / stems[0]
            with kick.open("r+b") as stream:
                stream.seek(4)
                stream.write((kick.stat().st_size + 500).to_bytes(4, "little"))
        return subprocess.CompletedProcess(args, 0)

    def rewrite(path):
        previous = path.stat()
        wav(path, np.full(256, 0.625))
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))

    def advance(duration):
        nonlocal polls, elapsed
        polls += 1
        elapsed += duration
        kick, hat = (job / name for name in stems)
        if change == "churn" or (change == "rewrite" and polls == 1):
            rewrite(kick)
        elif change == "replacement" and polls == 1:
            previous = kick.stat()
            replacement = job / "replacement.wav"
            wav(replacement, np.full(256, 0.625))
            os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            replacement.replace(kick)
            assert (kick.stat().st_size, kick.stat().st_mtime_ns) == (previous.st_size, previous.st_mtime_ns)
        elif change == "missing" and polls in {1, 2}:
            hidden = job / "waiting.tmp"
            if polls == 1:
                hat.rename(hidden)
            else:
                hidden.rename(hat)
        elif change == "unfinished" and polls == 3:
            rewrite(kick)

    def verify(path, *, deadline):
        nonlocal changed_during_read
        evidence = _wav_evidence(path, deadline=deadline)
        if not changed_during_read and (
            (change == "during_own_read" and path.name == stems[0])
            or (change == "during_later_read" and path.name == stems[1])
        ):
            rewrite(job / stems[0])
            changed_during_read = True
        return evidence

    monkeypatch.setattr(render.subprocess, "run", fake_export)
    monkeypatch.setattr(render, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))
    monkeypatch.setattr(render, "_wav_evidence", verify)
    if change in {"bad_header", "churn"}:
        error = "INVALID_WAV" if change == "bad_header" else "OUTPUT_MISSING_OR_UNSTABLE"
        with pytest.raises(RuntimeError, match=error):
            render_stems(str(project), str(tmp_path), list(stems), timeout_seconds=2)
        assert elapsed == 2
    else:
        receipt = render_stems(str(project), str(tmp_path), list(stems), timeout_seconds=4)
        kick_level = 0.25 if change in {"stable", "missing"} else 0.625
        assert [item["peak_linear"] for item in receipt["files"]] == [kick_level, 0.25]
        assert receipt["files"] == [_wav_evidence(job / name) for name in stems]
        assert polls >= first_stable_poll
    assert project.read_bytes() == source_data


@pytest.mark.parametrize("deadline", [2, 10])
def test_wav_hash_respects_opened_size_and_deadline(monkeypatch, deadline):
    original = b"sample" * (96 * 1024)
    elapsed = 0

    class GrowingFile(BytesIO):
        def read(self, size=-1):
            nonlocal elapsed
            block = super().read(size)
            read_position = self.tell()
            self.seek(0, SEEK_END)
            self.write(b"appended during digest")
            self.seek(read_position)
            elapsed += 1
            return block

    path = SimpleNamespace(open=lambda mode: GrowingFile(original))
    monkeypatch.setattr(render, "time", SimpleNamespace(monotonic=lambda: elapsed))
    if deadline == 2:
        with pytest.raises(RuntimeError, match="RENDER_TIMEOUT"):
            render._hash(path, deadline=deadline)
        assert elapsed == 2
    else:
        assert render._hash(path, deadline=deadline) == hashlib.sha256(original).hexdigest()
        assert elapsed == 3


def test_render_copy_rebases_project_relative_samples(tmp_path):
    source = tmp_path/"song.flp"
    job = tmp_path/"job"
    job.mkdir()
    (tmp_path/"samples").mkdir()
    wav(tmp_path/"samples"/"snare.wav", sine(seconds=.01))
    hdr = bytes.fromhex("464c686406000000000001006000")
    src = encode(hdr,[string(196, "samples\\snare.wav")])
    source.write_bytes(src)
    snapshot = job/"project.flp"
    snapshot.write_bytes(src)
    _stage_relative_samples(source, snapshot)
    assert (tmp_path/"samples"/"snare.wav").read_bytes() == (job/"samples"/"snare.wav").read_bytes()
    snapshot.write_bytes(encode(hdr,[string(196, "../snare.wav")]))
    with pytest.raises(ValueError,match="Rebase"):
        _stage_relative_samples(source, snapshot)
