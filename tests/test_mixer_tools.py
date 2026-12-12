"""Mixer batches through the real bridge, including partial failure and stale observations."""

import asyncio
import json

import pytest

from fl_agent import mixer_tools as scenes
from fl_agent.bridge import BridgeError


@pytest.fixture
def mixer(bridged, tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    bridge, host, state = bridged
    desk = host.mixer
    desk.getTrackCount = lambda: 10
    state.update(
        routes={(1, 0): .8, (2, 1): 0, (3, 0): .8}, names=["Master", "鼓", "Keys", "Bass"] + [""] * 7,
        channel=1, plugin="Space", level=.8, mix=.3, edits=0, active=True, stereo=0, muted=False,
    )
    host.project_state = lambda: {"channel_count": 1, "mixer_insert_count": 10}
    host.channels.getChannelName = lambda *_: "Kick"
    host.channels.getTargetFxTrack = lambda *_: state["channel"]
    host.channels.getChannelType = lambda *_: 0
    host.channels.setTargetFxTrack = lambda _, t, flag: state.update(channel=t)
    host.plugins.isValid = lambda t, s, flag: (t, s) == (1, 9)
    host.plugins.getPluginName = lambda *_: state["plugin"]
    desk.getTrackName = lambda t: state["names"][t]
    desk.setTrackName = lambda t, v: state["names"].__setitem__(t, v)
    desk.getTrackVolume = lambda t, mode=0: -3.25 if mode else state["level"]
    desk.setTrackVolume = lambda t, v: state.update(level=v, edits=state["edits"] + 1)
    desk.getTrackPan = lambda t: 0.0
    desk.setTrackPan = lambda t, v: None
    desk.getTrackStereoSep = lambda t: state["stereo"]
    desk.setTrackStereoSep = lambda t, v: state.update(stereo=v)
    desk.isTrackMuted = lambda t: state["muted"]
    desk.muteTrack = lambda t, v: state.update(muted=v)
    desk.isTrackSolo = desk.isTrackMuteLock = desk.isTrackArmed = lambda t: False
    desk.getTrackColor = lambda t: 0
    desk.setTrackColor = lambda t, value: None
    desk.isTrackSlotsEnabled = lambda t: state["active"]
    desk.enableTrackSlots = lambda t, value: state.update(active=value)
    desk.getPluginMixLevel = lambda t, s: state["mix"]
    desk.setPluginMixLevel = lambda t, s, value: state.update(mix=value)
    desk.getRouteSendActive = lambda a, b: (a, b) in state["routes"]
    desk.getRouteToLevel = lambda a, b: state["routes"][a, b]

    def connect(a, b, active, refresh):
        if active:
            state["routes"][a, b] = .8
        else:
            state["routes"].pop((a, b))
    desk.setRouteTo = connect
    desk.setRouteToLevel = lambda a, b, value: state["routes"].__setitem__((a, b), value)
    return bridge, host, state, bridge.call("ping")["project_token"]


VOLUME = {"control": "volume", "track": 1, "value": .65}
WET = {"control": "slot_mix", "track": 1, "slot": 9, "value": .21}


def test_snapshot_pages_channels_sends_and_diff(mixer):
    bridge, _, state, token = mixer
    a = scenes.capture(bridge)
    assert a["complete"] and len(a["tracks"]) == 11
    strip = a["tracks"][1]
    assert strip["volume_db"] == -3.25 and strip["channels"] == [{"channel": 0, "name": "Kick"}]
    assert strip["slots"] == [{"slot": 9, "plugin": "Space", "mix": .3}]
    assert a["review"] == [{"track": 2, "name": "Keys", "observations": ["sidechain_only"]}]
    state["routes"][1, 3] = .1
    b = scenes.capture(bridge, expected_project=token)
    assert b["review"][0]["observations"] == ["master_and_parallel_send"]
    diff = scenes.compare(a["snapshot_id"], b["snapshot_id"])
    assert diff["count"] == 1 and diff["changes"][0]["field"] == "sends"
    c = scenes.capture(bridge, [2, 1])
    with pytest.raises(ValueError, match="same set"):
        scenes.compare(a["snapshot_id"], c["snapshot_id"])


def test_batch_can_be_reversed_without_replaying(mixer):
    bridge, _, state, token = mixer
    changes = [
        VOLUME, WET, {"control": "effects", "track": 1, "value": False},
        {"control": "name", "track": 1, "value": "Drum Bus"},
        {"control": "send", "track": 2, "destination": 1, "value": None},
        {"control": "send", "track": 1, "destination": 2, "value": 0},
        {"control": "channel", "channel": 0, "value": 3},
        {"control": "stereo", "track": 1, "value": -.22},
    ]
    before = scenes.capture(bridge)
    plan = scenes.preview(bridge, changes, token)["plan_id"]
    assert scenes.apply_plan(bridge, plan, token)["status"] == "preview"
    assert state["edits"] == 0
    receipt = scenes.apply_plan(bridge, plan, token, False)
    assert receipt["changed"] == len(changes) and state["mix"] == .21
    assert state["channel"] == 3 and state["names"][1] == "Drum Bus"
    assert (2, 1) not in state["routes"] and state["routes"][1, 2] == 0
    assert scenes.apply_plan(bridge, plan, token, False)["source"] == "cached_receipt"
    assert state["edits"] == 1
    scenes.apply_plan(bridge, receipt["undo_plan_id"], token, False)
    assert scenes.compare(before["snapshot_id"], scenes.capture(bridge)["snapshot_id"])["count"] == 0


@pytest.mark.parametrize("key,new", [("level", .99), ("plugin", "Replaced")])
def test_stale_preview_or_undo_never_moves_other_faders(mixer, key, new):
    bridge, _, state, token = mixer
    plan = scenes.preview(bridge, [VOLUME, WET], token)["plan_id"]
    state[key] = new
    with pytest.raises(BridgeError) as err:
        scenes.apply_plan(bridge, plan, token, False)
    assert err.value.code == "STALE_MIXER"
    assert state["edits"] == 0 and state[key] == new


def test_undo_respects_subsequent_edits(mixer):
    bridge, _, state, token = mixer
    key = scenes.preview(bridge, [VOLUME, WET], token)["plan_id"]
    receipt = scenes.apply_plan(bridge, key, token, False)
    state["mix"] = .85
    with pytest.raises(BridgeError) as err:
        scenes.apply_plan(bridge, receipt["undo_plan_id"], token, False)
    assert err.value.code == "STALE_MIXER" and state["level"] == .65


@pytest.mark.parametrize("can_restore", [True, False])
def test_failed_second_write_reports_actual_recovery(mixer, can_restore):
    bridge, host, state, token = mixer
    def reject(t, s, value):
        if value == .21:
            state["mix"] = .52
            raise RuntimeError("write failed after a partial update")
        if can_restore:
            state["mix"] = value
    host.mixer.setPluginMixLevel = reject
    plan = scenes.preview(bridge, [VOLUME, WET], token)["plan_id"]
    with pytest.raises(BridgeError) as error:
        scenes.apply_plan(bridge, plan, token, False)
    assert error.value.code == "MIXER_EDIT_FAILED"
    assert state["level"] == .8
    assert error.value.details["rollback_verified"] is can_restore
    assert error.value.details["unresolved"] == ([] if can_restore else [WET])


def test_batch_rejects_indirect_cycle_before_mutation(mixer):
    bridge, _, state, token = mixer
    with pytest.raises(BridgeError) as err:
        scenes.preview(bridge, [
            {"track": 1, "control": "send", "destination": 3, "value": .7},
            {"track": 3, "control": "send", "destination": 2, "value": .5},
        ], token)
    assert err.value.code == "ROUTING_CYCLE"
    assert len(state["routes"]) == 3


@pytest.mark.parametrize("edits", [
    [VOLUME, VOLUME], [dict(VOLUME, value=True)], [dict(WET, slot=10)],
    [dict(WET, slot=0)], [dict(VOLUME, control="mute", value=1)],
    [{"track": 0, "control": "send", "destination": 2, "value": 0}],
    [{"channel": 1, "control": "channel", "value": 0}],
])
def test_controller_rejects_invalid_edits(mixer, edits):
    bridge, _, state, token = mixer
    with pytest.raises(BridgeError):
        scenes.preview(bridge, edits, token)
    assert state["edits"] == 0


def test_missing_acknowledgement_blocks_retries(mixer, monkeypatch):
    bridge, _, state, token = mixer
    key = scenes.preview(bridge, [VOLUME], token)["plan_id"]
    real = bridge.call
    def lost(op, *args, **kwargs):
        real(op, *args, **kwargs)
        raise BridgeError("MIDI_TIMEOUT", "Reply lost")
    monkeypatch.setattr(bridge, "call", lost)
    with pytest.raises(BridgeError, match="Reply lost"):
        scenes.apply_plan(bridge, key, token, False)
    with pytest.raises(BridgeError) as err:
        scenes.apply_plan(bridge, key, token, False)
    assert err.value.code == "PLAN_ALREADY_ATTEMPTED" and state["edits"] == 1


def test_mcp_schema_and_actual_tool_dispatch(mixer, monkeypatch):
    from fl_agent import server
    bridge, _, state, token = mixer
    monkeypatch.setattr(server, "bridge", bridge)

    async def check():
        tools = {tool.name: tool for tool in await server.mcp.list_tools()}
        assert {"capture_mixer_snapshot", "compare_mixer_snapshots", "preview_mixer_edits",
                "apply_mixer_edits"} <= tools.keys()
        async def call(name, args):
            response = await server.mcp.call_tool(name, args)
            return response[1] if isinstance(response, tuple) else json.loads(response[0].text)

        result = await call("preview_mixer_edits", {
            "changes": [VOLUME, WET, {"track": 2, "control": "send", "destination": 1, "value": None}],
            "expected_project": token})
        receipt = await call("apply_mixer_edits", {
            "plan_id": result["data"]["plan_id"], "expected_project": token, "dry_run": False})
        assert receipt["data"]["changed"] == 3 and state["level"] == .65
    asyncio.run(check())
