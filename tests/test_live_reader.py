import base64
import pickle

import pytest

from fl_agent import live_reader as reader
from fl_agent.bridge import BridgeError


def test_strict_flapi_data():
    assert reader._json_string(base64.b64encode(pickle.dumps('["Kick",0.8]'))) == [
        "Kick",
        0.8,
    ]
    with pytest.raises(ValueError):
        reader._json_string(base64.b64encode(pickle.dumps(ValueError("bad result"))))


@pytest.mark.parametrize(
    "bad", [[True], [-1], [126], [], [1, 1], list(range(9)), ["0"], [{}]]
)
def test_index_validation_before_connecting(bad):
    with pytest.raises(ValueError, match="indices"):
        reader.read_live_snapshot(bad)


class BridgeStub:
    def __init__(self, ping):
        self.ping = ping
        self.closed = False

    def call(self, op, args=None):
        if op == "ping":
            if isinstance(self.ping, Exception):
                raise self.ping
            return {"project_token": "project", "api_version": 45, "fl_version": "26"}
        values = {
            "get_project_state": {
                "title": "Song",
                "mixer_insert_count": 125,
                "channel_count": 16,
            },
            "get_mixer_tracks": {"items": [{"name": "Drums", "volume": 0.5}]},
            "get_route": {"destination": 0, "enabled": True, "level": 0.8},
        }
        return {"project_token": "project", **values[op]}

    def close(self):
        self.closed = True


def test_bridge_precedes_fallback(monkeypatch):
    bridge = BridgeStub(None)
    monkeypatch.setattr(reader.Bridge, "from_env", lambda: bridge)
    result = reader.read_live_snapshot([1], [0])
    assert result["controller"] == "FL Studio Agent" and result["title"] == "Song"
    assert result["mixer"][0]["routes"] == [
        {"destination": 0, "enabled": True, "level": 0.8}
    ]
    assert bridge.closed


def test_only_unavailable_bridge_can_fall_back(monkeypatch):
    bridge = BridgeStub(BridgeError("MIDI_TIMEOUT", "No heartbeat"))
    monkeypatch.setattr(reader.Bridge, "from_env", lambda: bridge)
    monkeypatch.setattr(
        reader, "_flapi", lambda tracks, destinations: {"controller": "Flapi"}
    )
    result = reader.read_live_snapshot([1], [0])
    assert result["primary_bridge_error"]["code"] == "MIDI_TIMEOUT" and bridge.closed
    bridge.ping = BridgeError("PROTOCOL_MISMATCH", "unexpected protocol")
    with pytest.raises(BridgeError, match="unexpected protocol"):
        reader.read_live_snapshot([1], [0])
