import json

import numpy as np
import pytest

from fl_agent.reference_metrics import STEMS, summarize_stems


def _fixture(seconds):
    return {key: np.zeros((2, round(seconds * 24000)), dtype=np.float32) for key in STEMS}


def _hit(audio, time, frequency, length, amplitude):
    rate = 24000
    t = np.arange(round(length * rate)) / rate
    tone = amplitude * np.sin(2 * np.pi * frequency * t) * np.exp(-3 * t / length)
    i = round(time * rate)
    # Opposed stereo phases must survive RMS and onset detection.
    audio[0, i:i + len(t)] += tone
    audio[1, i:i + len(t)] -= tone


def test_grid_source_time_bass_handoffs_and_swing():
    offset = 27.25
    audio = _fixture(8.25)
    for beat in range(16):
        t = .1 + beat * .5
        _hit(audio["drums"], t, 75, .12, .7)
        if beat % 2:
            _hit(audio["drums"], t, 1000, .080, .45)
        for division in (0, .15, .25, .40):
            _hit(audio["drums"], t + division, 7200, .035, .25)
    for t in (.23, 2.52, 4.52, 6.52):
        _hit(audio["bass"], t, 65, .52, .8)
    _hit(audio["other"], 3.35, 1200, .300, .65)
    _hit(audio["vocals"], 2.4, 790, .2, .55)
    report = summarize_stems(audio, 24000, offset, 120)
    assert report["drum_grid"]["bpm"] == pytest.approx(120, abs=.6)
    grid = report["drum_grid"]["grid"]
    phase = grid["beat_phase_seconds"]
    assert abs((phase - offset - .1 + .25) % .5 - .25) < .025
    assert grid["four_beat_groups_with_matches"] >= 3
    swing = report["drum_grid"]["hat_sixteenth_swing"]
    assert swing["pairs"] >= 16
    assert swing["ratio_pct"] == pytest.approx(60, abs=4)
    kicks = report["drum_candidates_seconds"]["kick"]
    for t in (.1, 1.6, 4.6, 7.6):
        assert min(abs(np.array(kicks) - (offset + t))) < .025
    assert any(abs(t - offset - 4.6) < .025 for t in report["bass"]["kicks_inside_sustain_seconds"])
    first = report["bass"]["active_intervals_seconds"][0]
    assert first[0] == pytest.approx(offset + .23, abs=.035)
    assert first[1] - first[0] == pytest.approx(.52, abs=.07)
    assert report["bass"]["nearest_kick_and_bass_attack_seconds"][0] == pytest.approx(
        [offset + .1, offset + .23], abs=.025
    )
    assert report["other_attack_candidates_seconds"][0] == pytest.approx(offset + 3.35, abs=.025)
    assert report["vocals_attack_candidates_seconds"][0] == pytest.approx(offset + 2.4, abs=.025)
    bin_times = [t for t in report["vocals_attack_candidates_seconds"] if offset + 2 <= t < offset + 3]
    assert report["bins"][2][report["bin_columns"].index("vocals_attack_count")] == len(bin_times)
    assert report["bins"][-1][:2] == [offset + 8, offset + 8.25]
    assert report["energy"]["other"]["rms_dbfs"] is not None
    json.dumps(report, allow_nan=False)


def test_silent_stems_do_not_imply_events_tempo_or_swing():
    report = summarize_stems(_fixture(5), 24000, 30, 138)
    assert report["drum_grid"]["bpm"] is None
    assert report["drum_grid"]["grid"] is None
    assert report["drum_grid"]["hat_sixteenth_swing"] == {"pairs": 0, "ratio_pct": None}
    assert all(not times for times in report["drum_candidates_seconds"].values())
    assert not report["bass"]["active_intervals_seconds"]
    assert not report["other_attack_candidates_seconds"]
    assert not report["vocals_attack_candidates_seconds"]
    assert report["energy"]["vocals"]["rms_dbfs"] is None
    assert report["bins"][0][0] == 30
    assert report["bins"][-1][1] == 35


def test_shape_and_finite_checks():
    audio = _fixture(.5)
    audio["drums"][0, 100] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        summarize_stems(audio, 24000, 0)
    audio["drums"] = np.zeros((1, 2))
    with pytest.raises(ValueError, match="lengths"):
        summarize_stems(audio, 24000, 0)
