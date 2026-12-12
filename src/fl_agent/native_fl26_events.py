"""Lossless event access for a verified FL Studio 26.1.7 envelope.

The ordinary FL event reader loses alignment in the build-specific preamble.
Preserve the two opaque spans around the known selected-pattern event byte
for byte. Accept only the fingerprinted envelope, including for derivatives.
"""

import hashlib
from pathlib import Path
import struct

from .flp_events import Event, encode

MAX_FILE_SIZE = 256 * 1024**2
SELECTION = 0x85
MUSIC_START = 0x10F
BEFORE_HASH = "a48f83b9034b2573dd467a43eafe97d56fc58a915a05a39fe7e627815e4d4b5f"
AFTER_HASH = "230b2a8ef07dbcf00cc09bc0a49481e9ef9be4e1385ce13806aef4f3ea5ce2ef"


def _check_prefix(events):
    if len(events) != 3 or [event.id for event in events] != [-1, 67, -1]:
        raise ValueError("Expected opaque prefix, native pattern selector, opaque prefix")
    before, selector, after = events
    if (hashlib.sha256(before.data).hexdigest() != BEFORE_HASH
            or hashlib.sha256(after.data).hexdigest() != AFTER_HASH):
        raise ValueError("Unsupported FLP preamble fingerprint")
    if len(selector.data) != 2 or not 1 <= selector.number <= 999:
        raise ValueError("Invalid selected pattern")


def decode_native(data):
    """Decode this envelope, exposing selector 67 and every musical event."""
    if not MUSIC_START + 3 <= len(data) <= MAX_FILE_SIZE:
        raise ValueError("Unsupported FLP size")
    if data[:8] != b"FLhd\x06\x00\x00\x00" or data[14:18] != b"FLdt":
        raise ValueError("Unsupported FLP header")
    if len(data) - 22 != struct.unpack_from("<I", data, 18)[0]:
        raise ValueError("FLP chunk length mismatch")
    events = [
        Event(-1, data[22:SELECTION]),
        Event(data[SELECTION], data[SELECTION + 1:SELECTION + 3]),
        Event(-1, data[SELECTION + 3:MUSIC_START]),
    ]
    _check_prefix(events)
    if data[MUSIC_START:MUSIC_START + 3] != b"\x41\x01\x00":
        raise ValueError("Expected physical start of pattern 1 after the known preamble")
    pos = MUSIC_START
    while pos < len(data):
        code = data[pos]
        pos += 1
        if code < 192:
            length = 1 << (code // 64)
        else:
            length = 0
            for shift in range(0, 35, 7):
                if pos >= len(data):
                    raise ValueError("Truncated native event length")
                octet = data[pos]
                pos += 1
                length |= (octet & 127) << shift
                if octet < 128:
                    break
            else:
                raise ValueError("Invalid native event length")
        end = pos + length
        if end > len(data):
            raise ValueError("Truncated native event payload")
        events.append(Event(code, data[pos:end]))
        pos = end
    return data[:14], events


def read_native(path):
    path = Path(path)
    if path.stat().st_size > MAX_FILE_SIZE:
        raise ValueError("FLP exceeds 256 MiB")
    return decode_native(path.read_bytes())


def encode_native(header, events):
    """Reassemble the fingerprinted prefix and encode the editable native tail."""
    _check_prefix(events[:3])
    before, selector, after = events[:3]
    if len(events) < 4 or events[3] != Event(65, b"\x01\x00"):
        raise ValueError("Expected first native pattern")
    prefix = before.data + bytes([selector.id]) + selector.data + after.data
    tail = encode(header, events[3:])[22:]
    return header + b"FLdt" + struct.pack("<I", len(prefix) + len(tail)) + prefix + tail


def project_timing(events):
    """Read the tempo and time signature packed in the two fingerprinted prefix spans."""
    _check_prefix(events[:3])
    before, _, after = events[:3]
    # The last five bytes before the selector are the DWORD tempo event.
    tempo = before.data[-5:]
    # The native time signature follows mode, shuffle and the saved pitch control.
    meter = after.data[7:11]
    if tempo[0] != 156 or meter[::2] != bytes((17, 18)):
        raise ValueError("Expected native tempo and time signature events")
    return int.from_bytes(tempo[1:], "little") / 1000, [meter[1], meter[3]]
