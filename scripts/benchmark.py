"""Offline checks plus explicit real-host acceptance on a named disposable project."""

import argparse
import json
from pathlib import Path

from fl_agent import arrangement, automation
from fl_agent.bridge import Bridge
from fl_agent.flp_events import read_events
from fl_agent.generator import CHANNELS, inspect_generated
from fl_agent.projects import digest


def file_checks(project):
    from pyflp.pattern import NotesEvent

    header, events = read_events(project)
    state = inspect_generated(project)
    # Use the independent public Construct schema directly. PyFLP 2.2.1's
    # whole-project parser raises on an empty Enum base in current CPython.
    decoded = [
        n
        for event in events
        if event.id == 224
        for n in NotesEvent.STRUCT.parse(event.data)
    ]
    assets = [Path(a) for a in state["assets"]]
    clips = arrangement.inspect_playlist(project)["arrangements"][0]["clips"]
    env = automation.inspect_automation(project)
    assert len(header) == 14 and state["bpm"] == 128 and state["ppq"] == 96
    assert len(decoded) == sum(map(len, state["notes"].values()))
    assert {n.rack_channel for n in decoded} == set(CHANNELS.values())
    assert all(n.length > 0 and n.position >= 0 and 0 <= n.key <= 127 for n in decoded)
    assert len(assets) == 5 and all(a.is_file() for a in assets)
    assert len(env["clips"]) == 1 and env["clips"][0]["native_span"] == 32
    assert any(link["channel_id"] == 4 for link in env["target_links"])
    assert any(
        c["source_id"] == 4 and c["kind"] == "channel" and c["duration"] == 3072
        for c in clips
    )
    return {
        "project": str(project),
        "sha256": digest(project),
        "source": "saved_flp",
        "notes": len(decoded),
        "patterns": len(state["patterns"]),
        "playlist_items": len(clips),
        "bars": max(c["start"] + c["duration"] for c in clips) / 384,
        "automation_quarter_beats": 32,
        "host_reopened": False,
    }


def reopen_check(original, resaved):
    if original.resolve() == resaved.resolve() or digest(original) == digest(resaved):
        raise ValueError(
            "Provide a separate file re-saved by FL Studio after reopening the original"
        )
    before = automation.inspect_automation(original)
    after = automation.inspect_automation(resaved)
    expected = next(c for c in before["clips"] if c["name"] == "Lead - Low Pass Cut")
    actual = next(c for c in after["clips"] if c["name"] == expected["name"])
    assert len(expected["points"]) == len(actual["points"])
    for p, q in zip(expected["points"], actual["points"]):
        assert (
            abs(p["native_position"] - q["native_position"]) < 1e-5
            and abs(p["value"] - q["value"]) < 1e-5
        )
    assert {
        l["target_address"]
        for l in before["target_links"]
        if l["channel_id"] == expected["channel_id"]
    } == {
        l["target_address"]
        for l in after["target_links"]
        if l["channel_id"] == actual["channel_id"]
    }
    items = arrangement.inspect_playlist(resaved)["arrangements"][0]["clips"]
    assert any(
        c["kind"] == "channel"
        and c["source_id"] == actual["channel_id"]
        and c["duration"] == 3072
        for c in items
    )
    return {
        "evidence": "operator_supplied_host_resave",
        "sha256": after["sha256"],
        "envelope_preserved": True,
        "separate_visual_and_audition_check_required": True,
    }


def live_a(expected_title):
    if not expected_title.strip():
        raise ValueError(
            "Provide a nonempty Project Info title of a disposable FL project"
        )
    bridge = Bridge.from_env()
    try:
        old = bridge.call("get_project_state")
        if (
            old["title"] != expected_title
            or old["transport"]["playing"]
            or old["transport"]["recording"]
        ):
            raise RuntimeError(
                "Open the named disposable project, stop playback and disarm recording"
            )
        scope = {"expected_project": old["project_token"]}
        bpm = old["timing"]["bpm"]
        target = 128 if abs(bpm - 128) > 0.01 else 129
        try:
            bridge.call("set_tempo", dict(scope, bpm=target))
            assert abs(bridge.call("get_project_timing", scope)["bpm"] - target) < 0.002
            bridge.call("set_transport", dict(scope, action="play"))
            assert bridge.call("get_transport_state", scope)["playing"]
            bridge.call("set_transport", dict(scope, action="pause"))
            assert not bridge.call("get_transport_state", scope)["playing"]
        finally:
            try:
                bridge.call("set_transport", dict(scope, action="stop"))
            finally:
                bridge.call("set_tempo", dict(scope, bpm=bpm))
        return {
            "source": "live",
            "project_title": expected_title,
            "bpm_tested": target,
            "restored_bpm": bpm,
        }
    finally:
        bridge.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "--project", type=Path, required=True, help="An FLP produced by generate_house_project"
    )
    p.add_argument("--resaved", type=Path)
    p.add_argument("--live-a-title")
    p.add_argument("--before", type=Path)
    p.add_argument("--after", type=Path)
    p.add_argument("--kick", type=Path)
    p.add_argument("--bass", type=Path)
    a = p.parse_args()
    report = {"file_checks": file_checks(a.project)}
    if a.live_a_title:
        report["test_a"] = live_a(a.live_a_title)
    if a.resaved:
        report["test_c_resaved"] = reopen_check(a.project, a.resaved)
    if any([a.before, a.after, a.kick, a.bass]):
        if not all([a.before, a.after, a.kick, a.bass]):
            p.error("Supply --before --after --kick --bass together")
        from fl_agent.audio import compare_audio
        from fl_agent.mix import detect_frequency_masking

        report["test_d_audio"] = {
            "comparison": compare_audio(str(a.before), str(a.after)),
            "masking": detect_frequency_masking(str(a.kick), str(a.bass)),
            "provenance": "operator_supplied_renders",
            "verify_actual_routing_and_plugins_separately": True,
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
