"""Serial, bounded, request/reply transport for two distinct loopMIDI ports."""

from collections import deque
from contextlib import contextmanager, suppress
import math
import os
import re
import threading
import time
import uuid

from . import protocol


class BridgeError(Exception):
    def __init__(self, code, message, request_id=None, details=None):
        super().__init__(message)
        self.code = code
        self.request_id = request_id
        self.details = {} if details is None else details


def _port_index(ports, wanted):
    matches = [i for i, name in enumerate(ports)
               if name == wanted or re.sub(r" \d+$", "", name) == wanted]
    if len(matches) != 1:
        raise BridgeError("MIDI_PORT_UNAVAILABLE", f"Expected one port named {wanted!r}",
                          details={"available": ports, "matches": len(matches)})
    return matches[0]


class Bridge:
    def __init__(self, out_name="FL Agent Commands", in_name="FL Agent Replies", timeout=3.0):
        if not math.isfinite(timeout) or not 0.1 <= timeout <= 30:
            raise ValueError("MIDI timeout must be between 0.1 and 30 seconds")
        if not out_name or not in_name or out_name == in_name:
            raise ValueError("Use two separately named MIDI ports")
        self.out_name = out_name
        self.in_name = in_name
        self.timeout = timeout
        self._in = self._out = None
        self._gate = threading.Condition()
        self._queue = deque()

    @classmethod
    def from_env(cls):
        return cls(os.getenv("FL_AGENT_MIDI_OUT", "FL Agent Commands"),
                   os.getenv("FL_AGENT_MIDI_IN", "FL Agent Replies"),
                   float(os.getenv("FL_AGENT_MIDI_TIMEOUT", "3")))

    @contextmanager
    def _turn(self):
        ticket = object()
        with self._gate:
            if len(self._queue) >= 32:
                raise BridgeError("QUEUE_FULL", "Too many pending MIDI requests")
            self._queue.append(ticket)
            if not self._gate.wait_for(lambda: self._queue[0] is ticket, self.timeout * 3):
                self._queue.remove(ticket)
                raise BridgeError("QUEUE_TIMEOUT", "Request expired before dispatch")
        try:
            yield
        finally:
            with self._gate:
                self._queue.popleft()
                self._gate.notify_all()

    def _disconnect(self):
        for port in (self._out, self._in):
            if port is not None:
                with suppress(Exception):
                    port.close_port()
        self._in = self._out = None

    def close(self):
        with self._turn():
            self._disconnect()

    def _connect(self):
        if self._in is not None:
            return
        try:
            import rtmidi
        except ImportError as exc:
            raise BridgeError("MIDI_BACKEND_UNAVAILABLE", "Install python-rtmidi for the live bridge") from exc
        try:
            self._in = rtmidi.MidiIn(queue_size_limit=512)
            self._out = rtmidi.MidiOut()
            inp = _port_index(self._in.get_ports(), self.in_name)
            out = _port_index(self._out.get_ports(), self.out_name)
            self._in.ignore_types(sysex=False, timing=True, active_sense=True)
            self._in.open_port(inp)
            self._out.open_port(out)
        except Exception:
            self._disconnect()
            raise

    def _exchange(self, op, args, request_id):
        tag = uuid.uuid4().hex[:12]
        req = {"op": op, "args": args, "id": request_id, "v": protocol.VERSION}
        try:
            packets = protocol.frames(req, tag, protocol.REQUEST)
        except (ValueError, TypeError) as exc:
            raise BridgeError("INVALID_ARGUMENT", str(exc), request_id) from exc
        self._connect()
        for packet in packets:
            self._out.send_message(list(packet))
        deadline = time.monotonic() + self.timeout
        receiver = protocol.Receiver()
        while time.monotonic() < deadline:
            message = self._in.get_message()
            if message is None:
                time.sleep(0.003)
                continue
            raw = bytes(message[0])
            if (raw.startswith(protocol.MAGIC) and len(raw) >= 22 and raw[5] != protocol.VERSION
                    and raw[6] == protocol.RESPONSE and raw[7:19] == tag.encode("ascii")):
                raise BridgeError("PROTOCOL_MISMATCH", "Bridge and controller use different protocol versions", request_id,
                                  {"bridge_version": protocol.VERSION, "controller_version": raw[5]})
            packet = protocol.parse(raw, protocol.RESPONSE)
            if packet is None or packet[0] != tag:
                continue
            response = receiver.feed(packet)
            if response is None:
                continue
            if response.get("id") != request_id or response.get("v") != protocol.VERSION:
                raise BridgeError("PROTOCOL_MISMATCH", "Response envelope does not match request", request_id)
            if response.get("ok") is not True:
                err = response.get("error", {})
                raise BridgeError(err.get("code", "CONTROLLER_ERROR"), err.get("message", "Controller error"),
                                  request_id, err.get("details"))
            data = response.get("data")
            if not isinstance(data, dict):
                raise BridgeError("INVALID_REPLY", "Controller reply lacks structured data", request_id)
            return data
        raise BridgeError("MIDI_TIMEOUT", f"No controller reply to {op} within {self.timeout:g}s", request_id,
                          {"operation": op, "delivery": "unknown", "hint": "Check controller, port numbers and FL dialogs."})

    def call(self, op: str, args: dict | None = None, *, request_id: str | None = None) -> dict:
        """Read a fresh heartbeat before mutations; never replay a mutation automatically."""
        rid = uuid.uuid4().hex if request_id is None else request_id
        if not isinstance(rid, str) or not 1 <= len(rid) <= 100:
            raise BridgeError("INVALID_ARGUMENT", "Request ID must be 1–100 characters")
        if not isinstance(op, str) or not op or (args is not None and not isinstance(args, dict)):
            raise BridgeError("INVALID_ARGUMENT", "Expected operation name and argument object", rid)
        arguments = dict(args or {})
        try:
            with self._turn():
                try:
                    if op != "ping" and not op.startswith("get_"):
                        heartbeat = self._exchange("ping", {}, uuid.uuid4().hex)
                        arguments.setdefault("expected_project", heartbeat["project_token"])
                    return self._exchange(op, arguments, rid)
                except BridgeError as exc:
                    if exc.code in {"MIDI_TIMEOUT", "INVALID_REPLY", "PROTOCOL_MISMATCH"}:
                        self._disconnect()
                    raise
                except Exception as exc:
                    self._disconnect()
                    raise BridgeError("MIDI_IO_ERROR", str(exc), rid,
                                      {"delivery": "unknown"}) from exc
        except BridgeError as exc:
            exc.request_id = rid
            raise
