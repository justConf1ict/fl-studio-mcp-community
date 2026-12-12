"""Fake FL controller modules behind the real framed MIDI bridge."""

from collections import deque
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from fl_agent import protocol as wire
from fl_agent.bridge import Bridge


@pytest.fixture
def host(monkeypatch):
    state = {"bpm": 120.25, "writes": 0, "values": [0.2, 0.3], "playing": False}
    def tempo(event, raw, flags):
        assert (event, flags) == (123, 33)
        state["writes"] += 1
        state["bpm"] = raw / 1000

    def parameter(value, p, index, slot, pickup, use_global):
        state["values"][p] = round(value, 1) if p == 1 else value

    def global_transport(cmd, value, flags, scope):
        assert (cmd, value, flags, scope) == (10, 1, 6, 8)
        state["playing"] = not state["playing"]

    modules = {
        "general": {"getVersion": lambda: 44, "safeToEdit": lambda: True, "processRECEvent": tempo},
        "mixer": {"getCurrentTempo": lambda mode: round(state["bpm"] * 1000)},
        "ui": {"getVersion": lambda: "script test", "isClosing": lambda: False, "isInPopupMenu": lambda: False},
        "midi": {"SONGLENGTH_ABSTICKS": 2, "FPT_Play": 10, "GT_Global": 8, "PL_LoadOk": 100, "PME_System": 2,
                 "REC_Tempo": 123, "REC_UpdateValue": 1, "REC_UpdateControl": 32},
        "transport": {"start": lambda: state.update(playing=True), "isPlaying": lambda: state["playing"],
                      "isRecording": lambda: False, "getLoopMode": lambda: 1, "getSongPos": lambda mode: 96,
                      "globalTransport": global_transport},
        "plugins": {"isValid": lambda *_: True, "getPluginName": lambda *_: "Fixture",
                    "getParamCount": lambda *_: 2, "getParamName": lambda p, *_: ("cutoff", "filter mode")[p],
                    "getParamValue": lambda p, *_: state["values"][p], "setParamValue": parameter,
                    "getParamValueString": lambda p, *_: str(state["values"][p])},
        "channels": {"channelCount": lambda *_: 1}, "playlist": {}, "patterns": {}, "device": {},
    }
    for name, attrs in modules.items():
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))
    monkeypatch.setitem(sys.modules, "fl_agent_protocol", wire)
    script = Path(__file__).parents[1] / "controller/FLAgent/device_FLAgent.py"
    spec = spec_from_file_location("fl_agent_mixer", script.with_name("fl_agent_mixer.py"))
    helper = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "fl_agent_mixer", helper)
    spec.loader.exec_module(helper)
    spec = spec_from_file_location("test_controller", script)
    controller = module_from_spec(spec)
    spec.loader.exec_module(controller)
    return controller, state


@pytest.fixture
def bridged(host, monkeypatch):
    controller, state = host
    replies = deque()
    controller.device.midiOutSysex = lambda msg: replies.append((msg, 0.0))

    class FakeOut:
        def send_message(self, packet):
            controller.OnSysEx(SimpleNamespace(sysex=bytes(packet), pmeflags=6, handled=False))

        def close_port(self):
            pass

    class FakeIn:
        def get_message(self):
            return replies.popleft() if replies else None

        def close_port(self):
            pass
    bridge = Bridge()
    bridge._out = FakeOut()
    bridge._in = FakeIn()
    return bridge, controller, state
