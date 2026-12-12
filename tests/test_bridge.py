"""Wire and FL-controller contract tests."""

from types import SimpleNamespace

import pytest

from fl_agent import protocol as wire
from fl_agent.bridge import BridgeError, _port_index


def test_fragmentation_unicode_and_interleaving():
    value = {"name": "控制器 🎹" * 100}
    tag = "abcdef987654"
    packets = wire.frames(value, tag, wire.RESPONSE)
    assert len(packets) > 1
    rx = wire.Receiver()
    for packet in reversed(packets[1:]):
        assert max(packet[1:-1]) < 128
        assert rx.feed(wire.parse(packet, wire.RESPONSE)) is None
    assert rx.feed(wire.parse(packets[0], wire.RESPONSE)) == value
    assert wire.parse(packets[0], wire.REQUEST) is None
    with pytest.raises(ValueError):
        wire.frames({"payload": "x" * 100000}, tag, wire.REQUEST)


def test_matching_windows_ports_and_ambiguity():
    assert _port_index(["device", "FL Agent Replies 1"], "FL Agent Replies") == 1
    for available in ([], ["FL Agent Replies 0", "FL Agent Replies 1"]):
        with pytest.raises(BridgeError, match="Expected one") as err:
            _port_index(available, "FL Agent Replies")
        assert err.value.details["available"] == available


def test_request_dedup_and_project_load(bridged):
    bridge, controller, state = bridged
    token = bridge.call("ping")["project_token"]
    args = {"bpm": 128.333, "expected_project": token}
    assert bridge.call("set_tempo", args, request_id="stable")["bpm"] == 128.333
    assert bridge.call("set_tempo", args, request_id="stable")["source"] == "cached_receipt"
    assert state["writes"] == 1
    with pytest.raises(BridgeError) as conflict:
        bridge.call("set_tempo", {"bpm": 111}, request_id="stable")
    assert conflict.value.code == "REQUEST_ID_CONFLICT"
    controller.OnProjectLoad(100)
    with pytest.raises(BridgeError) as stale:
        bridge.call("set_tempo", args)
    assert stale.value.code == "STALE_PROJECT"
    assert state["writes"] == 1


def test_play_pause_is_idempotent(bridged):
    bridge, _, state = bridged
    for action in ("play", "play", "pause", "pause"):
        data = bridge.call("set_transport", {"action": action})
        assert data["playing"] is (action == "play")
    assert not state["playing"]


@pytest.mark.parametrize(("attributes", "expected"), [
    ({"pmeFlags": 0, "pmeflags": 3}, 0),
    ({"pmeFlags": 6}, 6),
    ({"pmeflags": 4}, 4),
    ({}, 2),
])
def test_sysex_event_flag_spelling_and_missing_flags(host, attributes, expected):
    controller, state = host
    replies = []
    controller.device.midiOutSysex = replies.append
    def request(op, args, rid):
        envelope = {"op": op, "args": args, "id": rid, "v": wire.VERSION}
        tag = "0123456789ab"
        raw, = wire.frames(envelope, tag, wire.REQUEST)
        event = SimpleNamespace(sysex=raw, handled=False, **attributes)
        controller.OnSysEx(event)
        assert event.handled
        data = wire.Receiver().feed(wire.parse(replies.pop(), wire.RESPONSE))
        assert data["ok"] and data["id"] == rid
        return data["data"]

    ping = request("ping", {}, "one")
    state["playing"] = True
    def pause(command, value, flags, scope):
        assert (command, value, flags, scope) == (10, 1, expected, 8)
        state["playing"] = False
    controller.transport.globalTransport = pause
    result = request("set_transport", {"action": "pause", "expected_project": ping["project_token"]}, "two")
    assert result["playing"] is False


def test_route_inactive_sidechain_and_disconnect(bridged):
    bridge, controller, _ = bridged
    mixer = controller.mixer
    state = {"active": False, "level": 1.0}
    mixer.getTrackCount = lambda: 8
    mixer.getRouteSendActive = lambda *_: state["active"]
    def level(*_):
        if not state["active"]:
            raise RuntimeError("FL cannot read an inactive send")
        return state["level"]
    mixer.getRouteToLevel = level
    mixer.setRouteTo = lambda src, dst, active, refresh: state.update(active=bool(active))
    mixer.setRouteToLevel = lambda src, dst, value: state.update(level=value)
    addr = {"source": 1, "destination": 2}
    assert bridge.call("get_route", addr)["level"] is None
    on = bridge.call("set_route", dict(addr, enabled=True, level=0))
    assert on["enabled"] and on["level"] == 0
    off = bridge.call("set_route", dict(addr, enabled=False))
    assert off["enabled"] is False and off["level"] is None


def test_meter_snapshot_through_bridge(bridged):
    bridge, controller, state = bridged
    enabled = []
    controller.device.setHasMeters = lambda: enabled.append(True)
    controller.midi.PEAK_L, controller.midi.PEAK_R = 0, 1
    controller.mixer.getTrackCount = lambda: 8
    controller.mixer.getTrackPeaks = lambda track, mode: {0: (0.3, 1.1), 8: (0.8, 0)}[track][mode]
    controller.OnInit()
    controller.OnUpdateMeters()
    state["playing"] = True
    sample = bridge.call("get_mixer_levels", {"tracks": [8, 0]})
    assert enabled == [True] and sample["playing"] and sample["meter_update"] == 1
    assert sample["tracks"] == [8, 0] and sample["lr"] == [[0.8, 0], [0.3, 1.1]]
    assert sample["position_ticks"] == 96 and sample["song_mode"]
    for bad in ([], [8,8], [9], [True]):
        with pytest.raises(BridgeError) as error:
            bridge.call("get_mixer_levels", {"tracks": bad})
        assert error.value.code == "INVALID_ARGUMENT"


def test_parameter_batch_preflight_and_quantized_rollback(bridged):
    bridge, _, state = bridged
    args = {"index": 0, "slot": -1, "plugin_name": "Fixture",
            "changes": [{"index": 0, "name": "cutoff", "value": 0.8},
                        {"index": 1, "name": "filter mode", "value": 0.876}]}
    with pytest.raises(BridgeError) as err:
        bridge.call("set_plugin_parameters_batch", args)
    assert err.value.code == "BATCH_FAILED"
    assert err.value.details["rollback"] == "verified"
    assert state["values"] == [0.2, 0.3]
    args["changes"][1]["name"] = "incorrect"
    with pytest.raises(BridgeError) as err:
        bridge.call("set_plugin_parameters_batch", args)
    assert err.value.code == "STALE_TARGET"
    assert state["values"] == [0.2, 0.3]


def test_timeout_before_write_and_reconnect(bridged, monkeypatch):
    bridge, _, state = bridged
    original = (bridge._in, bridge._out)
    bridge.timeout = 0.1
    monkeypatch.setattr(bridge._in, "get_message", lambda: None)
    with pytest.raises(BridgeError) as err:
        bridge.call("set_tempo", {"bpm": 130})
    assert err.value.code == "MIDI_TIMEOUT"
    assert state["writes"] == 0
    assert bridge._in is None and bridge._out is None
    monkeypatch.undo()
    monkeypatch.setattr(bridge, "_connect", lambda: (setattr(bridge, "_in", original[0]),
                                                     setattr(bridge, "_out", original[1])))
    assert bridge.call("ping")["ready"]
