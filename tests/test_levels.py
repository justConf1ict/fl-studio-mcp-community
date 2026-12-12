from types import SimpleNamespace

import pytest

from fl_agent import levels


def test_observing_slower_host_skips_slots_and_preserves_peaks(monkeypatch):
    clock = [100.0]
    def advance(dt):
        clock[0] += dt
    monkeypatch.setattr(levels, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=advance))
    calls = []
    def call(op, args):
        assert op == "get_mixer_levels"
        assert ("expected_project" not in args) if not calls else (args["expected_project"] == "p")
        index = len(calls)
        calls.append(clock[0])
        advance(0.182)
        return {"project_token": "p", "host_time": clock[0]+3.7, "meter_update": index//2,
                "playing": index != 0, "song_mode": True, "position_ticks": index*96,
                "tracks": [1], "lr": [[1+index, 1/(1+index)]]}
    result = levels.observe_levels(SimpleNamespace(call=call), [1], .55, 10)
    assert calls == pytest.approx([100,100.2,100.4])
    assert result["scheduled_slots"] == 6 and result["snapshots_taken"] == 3
    assert result["playing_snapshots"] == 2
    assert result["peaks"] == [{"track":1, "peak_l":3,"peak_r":1, "l_position_ticks":192,"r_position_ticks":0}]
    assert [s["seconds"] for s in result["frames"]] == [0,.2,.4]
    assert [s["meter_update"] for s in result["frames"]] == [0,0,1]
    assert result["distinct_meter_updates"] == 2
    assert result["playback_observations"][0]["peak_relative_db"] == 9.54


def test_stopped_playback_is_distinct_from_silence():
    def call(op, args):
        return {"tracks": [0, 1], "lr": [[0, 0], [0, .5]], "project_token": "p", "host_time": 0,
                "meter_update": 0, "playing": playing, "song_mode": True, "position_ticks": 0}
    for playing in (False, True):
        results = levels.observe_levels(SimpleNamespace(call=call), [0, 1], .1, 1)["playback_observations"]
        if not playing:
            assert all(r["status"] == "no_playback" for r in results)
        else:
            assert results[0]["status"] == "no_signal_observed" and results[0]["peak_relative_db"] is None
            assert results[1]["silent_sides"] == ["left"]
            assert results[1]["peak_relative_db"] == -6.02


@pytest.mark.parametrize(("tracks","duration","rate"), [
    ([],1,5),([0,0],1,5),([True],1,5),([0],16,2),([0],-1,2),([0],1,21),
])
def test_invalid_requests_never_contact_fl(tracks,duration,rate):
    with pytest.raises(ValueError):
        levels.observe_levels(None,tracks,duration,rate)
