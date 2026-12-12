"""Exercise the fingerprint guard and the first note table of the FL 26 reader."""
import hashlib
import struct

import pytest

from fl_agent import native_fl26_events as native
from fl_agent.generator import inspect_saved_layout


def native_sample(path, *, note_bytes=24):
    # Construct an independent test envelope with the documented version dispatch,
    # selector offsets, packed tempo/meter and a single note in the first pattern.
    before = bytearray(0x85 - 22)
    version = b"\xc7\x0c26.1.7.5654\0"
    before[:len(version)] = version
    before[-5:] = b"\x9c" + struct.pack("<I", 110000)
    after = bytearray(0x10F - 0x85 - 3)
    after[7:11] = bytes((17, 3, 18, 4))
    prefix = before + bytes((67, 1, 0)) + after

    note = struct.pack("<IHHIHH8B", 12, 0x4000, 0, 24, 64, 0, 0, 0, 0, 0, 64, 80, 0, 0)[:note_bytes]
    clip = struct.pack("<IHHIH", 0, 20480, 20481, 96, 499).ljust(88, b"\0")
    body = prefix + bytes((65, 1, 0, 224, len(note))) + note + bytes((233, len(clip))) + clip
    path.write_bytes(b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96) + b"FLdt"
                     + struct.pack("<I", len(body)) + body)
    return before, after


def test_native_first_pattern_and_placement(tmp_path, monkeypatch):
    path = tmp_path / "native.flp"
    before, after = native_sample(path)
    monkeypatch.setattr(native, "BEFORE_HASH", hashlib.sha256(before).hexdigest())
    monkeypatch.setattr(native, "AFTER_HASH", hashlib.sha256(after).hexdigest())
    state = inspect_saved_layout(path)
    assert (state["bpm"], state["ppq"], state["time_signature"]) == (110, 96, [3, 4])
    assert state["selected_pattern"] == 1
    assert state["notes"] == {1: [{"tick": 12, "duration": 24, "channel": 0, "pitch": 64,
                                  "velocity_raw": 80}]}
    assert state["playlist"] == [{"id": 1, "kind": "pattern", "start": 0, "length": 96, "lane": 1}]


def test_version_string_alone_does_not_enable_native_parser(tmp_path):
    path = tmp_path / "unknown.flp"
    native_sample(path)
    with pytest.raises(ValueError, match="preamble fingerprint"):
        inspect_saved_layout(path)


def test_native_rejects_incomplete_note_records(tmp_path, monkeypatch):
    path = tmp_path / "short-note.flp"
    before, after = native_sample(path, note_bytes=21)
    monkeypatch.setattr(native, "BEFORE_HASH", hashlib.sha256(before).hexdigest())
    monkeypatch.setattr(native, "AFTER_HASH", hashlib.sha256(after).hexdigest())

    with pytest.raises(ValueError, match="Pattern note.*24 bytes"):
        inspect_saved_layout(path)
