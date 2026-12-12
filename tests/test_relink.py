from pathlib import Path
import hashlib
import json
import struct
import wave

import pytest

from fl_agent.arrangement import ProjectFile
from fl_agent.flp_events import Event, encode, number, read_events, string
from fl_agent.presets import apply_wrapper_preset
from fl_agent.relink import relink_samples


def moved_project(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    target = tmp_path / "MovedSong"
    target.mkdir()
    hashes = {}
    events = [Event(199, b"24.2.99.4720\0")]
    for channel, name in [(1, "Kick"), (2, "Clap"), (3, "Hi-hat"), (5, "Bass"), (6, "Chord")]:
        filename = name + ".wav"
        sample = target / filename
        with wave.open(str(sample), "wb") as wav:
            wav.setparams((1, 2, 44100, 1, "NONE", "not compressed"))
            wav.writeframes(struct.pack("<h", channel))
        hashes[filename] = hashlib.sha256(sample.read_bytes()).hexdigest()
        events.extend([number(64, channel), string(196, "old/" + filename)])
    (target / "build.json").write_text(json.dumps({"asset_sha256": hashes}), encoding="utf-8")
    project = target / "source.flp"
    project.write_bytes(encode(b"FLhd" + struct.pack("<IHHH", 6, 0, 7, 96), events))
    return project


def test_relink_only_path_events(tmp_path, monkeypatch):
    project = moved_project(tmp_path, monkeypatch)
    destination = project.with_name("Portable.flp")
    dry = relink_samples(str(project), str(destination))
    assert dry["status"]=="preview" and not destination.exists()
    result = relink_samples(str(project), str(destination), False)
    assert result["status"]=="verified_saved_file" and result["verified_asset_count"] == 5
    assert result["output_sha256"] == dry["output_sha256"] == ProjectFile.read(destination).digest
    assert all(Path(item["to"]).parent == project.parent for item in result["paths"])
    a, b = ProjectFile.read(project), ProjectFile.read(destination)
    assert a.header == b.header and len(a.events)==len(b.events)
    assert [e.encoded for e in a.events if e.key!=196] == [e.encoded for e in b.events if e.key!=196]
    with pytest.raises(ValueError):
        relink_samples(str(project), str(destination), False)


@pytest.mark.parametrize("damaged_wrapper", [False, True])
def test_relink_with_a_wrapper_preset_replacing_a_sampler(tmp_path, monkeypatch, damaged_wrapper):
    project = moved_project(tmp_path, monkeypatch)
    header, events = read_events(project)
    events[1:1] = [
        number(156, 128000), number(17, 4), number(18, 4),
        Event(227, bytes.fromhex("00000400000000000880000008000000d5010000")),
    ]
    events[-1:-1] = [number(21, 0), string(201, ""), Event(212, bytes(52)),
                     number(41, 0), string(203, "Chord")]
    project.write_bytes(encode(header, events + [number(99, 0)]))

    database = tmp_path / "Installed"
    monkeypatch.setenv("FL_AGENT_PLUGIN_DB", str(database))
    preset = database / "Generators" / "VST3" / "Test.fst"
    preset.parent.mkdir(parents=True)
    fields = [(52, bytes(range(16))), (54, b"Test VST3"), (53, b"captured program")]
    payload = struct.pack("<I", 8) + b"".join(
        struct.pack("<IQ", tag, len(value)) + value for tag, value in fields
    )
    preset_header = b"FLhd" + struct.pack("<IHHH", 6, 0x30, 2, 96)
    preset.write_bytes(encode(preset_header, [string(201, "Fruity Wrapper"),
                                             Event(212, bytes(52)), Event(213, payload)]))

    wrapped = project.with_name("Wrapped.flp")
    result = apply_wrapper_preset(str(project), str(preset), str(wrapped), channel=6, dry_run=False)
    assert result["status"] == "verified_saved_file"
    destination = project.with_name("Portable.flp")
    if damaged_wrapper:
        _, events = read_events(wrapped)
        damaged = [Event(213, payload[:-1]) if event.id == 213 else event for event in events]
        wrapped.write_bytes(encode(header, damaged))
        with pytest.raises(ValueError, match="Missing generated sampler references: Chord.wav"):
            relink_samples(str(wrapped), str(destination), dry_run=False)
        assert not destination.exists()
        return

    original = wrapped.read_bytes()
    receipt = relink_samples(str(wrapped), str(destination), dry_run=False)
    assert receipt["status"] == "verified_saved_file"
    assert {Path(path["to"]).name for path in receipt["paths"]} == {
        "Kick.wav", "Clap.wav", "Hi-hat.wav", "Bass.wav",
    }
    assert wrapped.read_bytes() == original
    assert any(event.id == 213 and event.data == payload for event in read_events(destination)[1])


def test_require_original_asset_content(tmp_path, monkeypatch):
    project = moved_project(tmp_path, monkeypatch)
    (project.parent/"Chord.wav").write_bytes(b"renamed but different")
    dest = project.with_name("Copy.flp")
    with pytest.raises(ValueError, match="mismatched local source WAV"):
        relink_samples(str(project),str(dest),False)
    assert not dest.exists()
    report = project.with_name("build.json")
    meta = json.loads(report.read_text())
    meta["asset_sha256"].pop("Bass.wav")
    report.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="all five"):
        relink_samples(str(project),str(dest))


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("defect", ["missing", "duplicate", "duplicate_replaces_missing"])
def test_relink_rejects_malformed_sampler_coverage(tmp_path, monkeypatch, dry_run, defect):
    project = moved_project(tmp_path, monkeypatch)
    header, events = read_events(project)
    if defect in {"missing", "duplicate_replaces_missing"}:
        events.pop()
    if defect in {"duplicate", "duplicate_replaces_missing"}:
        events.extend([number(64, 1), string(196, "old/Kick.wav")])
    original = encode(header, events)
    project.write_bytes(original)
    destination = project.with_name("Copy.flp")

    message = "Missing" if defect == "missing" else "Duplicate"
    with pytest.raises(ValueError, match=f"{message} .*sampler reference"):
        relink_samples(str(project), str(destination), dry_run)

    assert project.read_bytes() == original
    assert not destination.exists()
