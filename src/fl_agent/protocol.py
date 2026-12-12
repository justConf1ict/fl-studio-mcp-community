"""Framing shared verbatim with FL Studio's embedded MIDI controller."""

import json


MAGIC = b"\xf0\x7dFLA"
VERSION = 1
REQUEST = 1
RESPONSE = 2
CHUNK = 512
MAX_PARTS = 120


def frames(value, tag, direction):
    """Use only 7-bit data bytes. Each frame fits one Windows MIDI buffer."""
    if len(tag) != 12 or any(c not in "0123456789abcdef" for c in tag):
        raise ValueError("Invalid frame tag")
    body = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    count = (len(body) + CHUNK - 1) // CHUNK
    if not 1 <= count <= MAX_PARTS:
        raise ValueError("Message exceeds the protocol size limit")
    header = MAGIC + bytes([VERSION, direction]) + tag.encode("ascii")
    return [header + bytes([part, count]) + body[part * CHUNK:(part+1) * CHUNK] + b"\xf7"
            for part in range(count)]


def parse(frame, direction):
    if not frame.startswith(MAGIC) or len(frame) < 23 or len(frame) > CHUNK + 22:
        return None
    if frame[5] != VERSION or frame[6] != direction or frame[-1] != 247:
        return None
    tag = frame[7:19].decode("ascii")
    part, count = frame[19:21]
    if any(c not in "0123456789abcdef" for c in tag) or not 0 <= part < count <= MAX_PARTS:
        return None
    return tag, part, count, frame[21:-1]


class Receiver:
    def __init__(self):
        self.pending = {}

    def feed(self, packet):
        tag, part, count, body = packet
        if tag not in self.pending:
            if len(self.pending) >= 8:
                self.pending.pop(next(iter(self.pending)))
            self.pending[tag] = [None] * count
        parts = self.pending[tag]
        if len(parts) != count or (parts[part] is not None and parts[part] != body):
            del self.pending[tag]
            raise ValueError("Conflicting frames")
        parts[part] = body
        if None in parts:
            return None
        del self.pending[tag]
        value = json.loads(b"".join(parts).decode("ascii"))
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value
