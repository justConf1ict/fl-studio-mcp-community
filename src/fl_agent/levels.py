"""Poll FL's instantaneous stereo track meters without sleeping in its MIDI script."""

import math
import time


def observe_levels(bridge, tracks, seconds, hz):
    if (not isinstance(tracks, list) or not 1 <= len(tracks) <= 16
            or any(type(t) is not int or t < 0 for t in tracks) or len(set(tracks)) != len(tracks)):
        raise ValueError("Choose 1 to 16 distinct nonnegative Mixer track numbers (Master = 0)")
    if (type(seconds) not in (int, float) or not .1 <= seconds <= 15
            or type(hz) is not int or not 1 <= hz <= 20):
        raise ValueError("Choose 0.1–15 seconds and 1–20 snapshots per second")
    scheduled = math.ceil(seconds * hz)
    start = time.monotonic()
    first_host_time = None
    token = None
    frames = []
    poll = 0
    while poll < scheduled:
        due = start + poll / hz
        delay = due - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        if frames and time.monotonic() >= start + seconds:
            break
        args = {"tracks": tracks}
        if token is not None:
            args["expected_project"] = token
        reading = bridge.call("get_mixer_levels", args)
        if reading["tracks"] != tracks or len(reading["lr"]) != len(tracks):
            raise RuntimeError("INVALID_REPLY: received an unexpected track list")
        if token is None:
            token = reading["project_token"]
            first_host_time = reading["host_time"]
        elif token != reading["project_token"]:
            raise RuntimeError("STALE_PROJECT: project changed while sampling")
        pairs = reading["lr"]
        if any(len(p) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in p)
               for p in pairs):
            raise RuntimeError("INVALID_REPLY: invalid stereo meter values")
        frames.append({"seconds": round(reading["host_time"]-first_host_time, 5),
                       "position_ticks": reading["position_ticks"], "song_mode": reading["song_mode"],
                       "playing": reading["playing"], "meter_update": reading["meter_update"], "lr": pairs})
        # Advance to the next future slot after a slow call; never flood FL to catch up.
        poll = max(poll + 1, math.ceil((time.monotonic()-start)*hz))
    peaks = []
    for col, track in enumerate(tracks):
        best = [max(frames, key=lambda f: f["lr"][col][ch]) for ch in range(2)]
        peaks.append({"track": track,
                      "peak_l": best[0]["lr"][col][0], "peak_r": best[1]["lr"][col][1],
                      "l_position_ticks": best[0]["position_ticks"], "r_position_ticks": best[1]["position_ticks"]})
    moving = [frame for frame in frames if frame["playing"]]
    observations = []
    for col, track in enumerate(tracks):
        if not moving:
            observations.append({"track": track, "status": "no_playback"})
            continue
        peak = max(max(f["lr"][col]) for f in moving)
        observations.append({
            "track": track,
            "status": "no_signal_observed" if peak == 0 else "signal_observed",
            "peak_relative_db": round(20 * math.log10(peak), 2) if peak else None,
            "at_or_above_reference": peak >= 1,
            "silent_sides": [side for ch, side in enumerate(("left", "right"))
                             if all(f["lr"][col][ch] == 0 for f in moving)],
        })
    return {"source": "live", "project_token": token, "tracks": tracks, "requested_seconds": seconds,
            "playback_observations": observations,
            "distinct_meter_updates": len({frame["meter_update"] for frame in frames}),
            "requested_hz": hz, "elapsed_wall_seconds": round(time.monotonic()-start, 5),
            "snapshots_taken": len(frames), "scheduled_slots": scheduled,
            "playing_snapshots": sum(f["playing"] for f in frames), "peaks": peaks, "frames": frames,
            "method": {"api": "mixer.getTrackPeaks(track, midi.PEAK_L/PEAK_R)",
                       "scale": "Raw FL meter units. Relative dB uses 20 log10 of the playing peak against 1.0. "
                                "These sparse readings cannot establish true peak or clipping.",
                       "tap": "Host mixer meter; pre/post-fader location is not exposed by this API",
                       "timing": "FL samples per request; MCP polls on its own clock. Repeated meter_update means the same host refresh.",
                       "peak_scope": "Highest polled value; transients between snapshots can be missed."}}
