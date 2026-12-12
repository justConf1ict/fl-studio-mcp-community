"""Lossless event framing for the FLhd/FLdt project layout used by the copy editor."""

from dataclasses import dataclass
from pathlib import Path
import struct


@dataclass(frozen=True)
class Event:
    id: int
    data: bytes

    @property
    def number(self):
        return int.from_bytes(self.data, "little")


def number(event_id, value):
    return Event(event_id, value.to_bytes(1 << (event_id // 64), "little"))


def string(event_id, value):
    return Event(event_id, (value + "\0").encode("utf-16-le"))


def read_events(path):
    source = Path(path)
    if source.stat().st_size > 256 * 1024**2:
        raise ValueError("FL project or preset exceeds 256 MiB")
    data = source.read_bytes()
    if len(data) < 22 or data[:8] != b"FLhd\x06\x00\x00\x00" or data[14:18] != b"FLdt":
        raise ValueError("Unsupported FLP header")
    if len(data) - 22 != struct.unpack_from("<I", data, 18)[0]:
        raise ValueError("FLP chunk length mismatch")
    events, pos = [], 22
    while pos < len(data):
        code = data[pos]
        pos += 1
        size = 1 << (code // 64)
        if code >= 192:
            size = 0
            for shift in (0, 7, 14, 21, 28):
                if pos >= len(data):
                    raise ValueError("Truncated FLP variable length")
                byte = data[pos]
                pos += 1
                size |= (byte & 127) << shift
                if byte < 128:
                    break
            else:
                raise ValueError("Invalid FLP variable length")
        if pos + size > len(data):
            raise ValueError("Truncated FLP event")
        events.append(Event(code, data[pos : pos + size]))
        pos += size
    return data[:14], events


def encode(header, events):
    payload = bytearray()
    for event in events:
        payload.append(event.id)
        size = len(event.data)
        if event.id >= 192:
            while size >= 128:
                payload.append((size & 127) | 128)
                size >>= 7
            payload.append(size)
        elif size != 1 << (event.id // 64):
            raise ValueError("Invalid fixed-width event")
        payload.extend(event.data)
    return header + b"FLdt" + struct.pack("<I", len(payload)) + payload
