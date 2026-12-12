import hashlib
import struct
from pathlib import Path

import pytest

from fl_agent import effects, generator
from fl_agent.arrangement import ProjectFile
from fl_agent.flp_events import Event, encode, number, read_events, string


@pytest.mark.parametrize(
    "key,name,minimum,maximum",
    [(192, "volume", 0, 14000), (193, "pan", -6400, 6400), (194, "stereo separation", -64, 64)],
)
def test_mixer_param_bounds_during_decode_and_encode(key, name, minimum, maximum):
    header = b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96)

    def read(value):
        row = struct.pack("<4sBBHi", bytes(4), key, 31, 0x7040, value)
        return effects.MixerFile(header, [Event(199, b"24.2.99.4720\0"), Event(225, row)])

    for valid in (minimum, maximum):
        mixer = read(valid)
        project = ProjectFile(mixer.finish())
        assert struct.unpack("<4sBBHi", project.events[1].data)[-1] == valid
    for invalid in (minimum - 1, maximum + 1):
        with pytest.raises(ValueError, match=name):
            read(invalid)
        mixer = read(minimum)
        mixer.params[0] = (*mixer.params[0][:4], invalid)
        with pytest.raises(ValueError, match=name):
            mixer.finish()


def test_mixer_copies_retarget_native_plugin_coordinates(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    source, destination = tmp_path / "Source.flp", tmp_path / "Edited.flp"
    header = b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96)
    slots = (1, 5, 9)
    params = b"".join(
        struct.pack("<4sBBHi", bytes(4), key, 31, 0x7080 + slot, 0)
        for slot in slots
        for key in (0, 1)
    ) + struct.pack("<4sBBHi", bytes(4), 192, 31, 0x7080, 12800)
    source.write_bytes(
        encode(
            header,
            [
                Event(199, b"24.2.99.4720\0"), Event(225, params),
                Event(236, b""), Event(236, b""), Event(236, b""),
                *(number(98, slot) for slot in range(10)),
                Event(235, b"\x01"), Event(236, b""),
            ],
        )
    )
    donors = {
        "eq": [string(201, "EQ"), Event(212, bytes(8) + b"eq settings"), Event(213, b"eq state")],
        "verb": [
            string(201, "Reverb"),
            Event(212, struct.pack("<II", 1, 3) + b"verb settings"),
            Event(213, b"verb state"),
        ],
    }
    monkeypatch.setattr(effects, "_preset", donors.__getitem__)
    edits = [
        {"op": "load", "track": 2, "slot": 1, "preset": "eq"},
        {"op": "load", "track": 2, "slot": 5, "preset": "verb"},
        {"op": "swap", "track": 2, "slot": 1, "other_slot": 5},
        {"op": "swap", "track": 2, "slot": 5, "other_slot": 9},
    ]
    before = source.read_bytes()
    effects.apply_edits(source, destination, hashlib.sha256(before).hexdigest(), edits, False)
    assert source.read_bytes() == before
    events = read_events(destination)[1]
    assert [event.data for event in events if event.id == 212] == [
        struct.pack("<II", 2, 1) + b"verb settings",
        struct.pack("<II", 2, 9) + b"eq settings",
    ]
    assert [event.data for event in events if event.id == 213] == [b"verb state", b"eq state"]
    assert donors["verb"][1].data == struct.pack("<II", 1, 3) + b"verb settings"

    donors["verb"][1] = Event(212, b"short")
    failed = source.with_name("Rejected.flp")
    with pytest.raises(ValueError, match="slot coordinates"):
        effects.apply_edits(source, failed, hashlib.sha256(before).hexdigest(), edits, False)
    assert not failed.exists()


@pytest.fixture
def house(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    try:
        generator.templates()
    except ValueError:
        pytest.skip("Supported FL Studio factory templates unavailable")
    build = generator.generate("session")
    return Path(build["project"]), build["sha256"]


def test_factory_fx_state_roundtrip_and_sidechain(house):
    src, digest = house
    dest = src.with_name("mix.flp")
    eq = "Fruity Parametric EQ 2/40Hz cut.fst"
    verb = "Fruity Reeverb 2/Small Studio.fst"
    assert eq in effects.list_presets() and verb in effects.list_presets()
    edits = [
        {"op": "load", "track": 5, "slot": 0, "preset": eq},
        {"op": "load", "track": 5, "slot": 1, "preset": verb},
        {"op": "bypass", "track": 5, "slot": 1, "bypass": True},
        {"op": "swap", "track": 5, "slot": 1, "other_slot": 0},
        {"op": "fader", "track": 4, "raw_value": 10500},
        {"op": "sidechain", "source_track": 2, "track": 5, "slot": 2},
    ]
    preview = effects.apply_edits(src, dest, digest, edits, True)
    assert preview["output"] is None and not dest.exists()
    stored = effects.apply_edits(src, dest, digest, edits, False)
    assert (
        src.read_bytes() != dest.read_bytes()
        and hashlib.sha256(src.read_bytes()).hexdigest() == digest
    )
    assert stored["sha256"] == preview["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
    _, _, m = effects._read(dest)
    slots = m.describe(5)["slots"]
    assert [(s["plugin"], s["enabled"]) for s in slots] == [
        ("Fruity Reeverb 2", False),
        ("Fruity Parametric EQ 2", True),
        ("Patcher", True),
    ]
    for slot, preset in zip(slots, (verb, eq, effects.DUCKER)):
        _, data = effects.read_events(effects._preset_dir() / preset)
        original_payload = next(e.data for e in data if e.id == 213)
        assert slot["state_sha256"] == hashlib.sha256(original_payload).hexdigest()
        start, end = m._slot(5, slot["slot"])
        coordinates = next(e.data for e in m.events[start:end] if e.id == 212)
        assert struct.unpack_from("<II", coordinates) == (5, slot["slot"])
    assert m.describe(2)["routes"] == [0, 5]
    assert m.describe(2)["explicit_send_values"] == {5: 0}
    assert m.describe(4)["fader_raw"] == 10500
    with pytest.raises(ValueError):
        effects.apply_edits(
            dest,
            src.with_name("another.flp"),
            stored["sha256"],
            [{"op": "sidechain", "source_track": 2, "track": 6, "slot": 2}],
            False,
        )


def test_sample_replacement_and_atomic_failure(house):
    src, digest = house
    output = src.with_name("sample.flp")
    sample = src.with_name("Clap.wav")
    edits = [{"op": "sample", "channel_id": 1, "path": str(sample)}]
    effects.apply_edits(src, output, digest, edits, False)
    assert generator.inspect_generated(output)["assets"].count(str(sample)) == 2
    dest = src.with_name("conflict.flp")
    with pytest.raises(ValueError):
        effects.apply_edits(
            src,
            dest,
            digest,
            edits + [{"op": "bypass", "track": 3, "slot": 0, "bypass": True}],
            False,
        )
    assert not dest.exists()


def test_unrecognized_or_linked_effect_slots_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    try:
        _, factory = generator.templates()
    except ValueError:
        pytest.skip("Supported factory project unavailable")
    copy = tmp_path / "source.flp"
    copy.write_bytes(factory.read_bytes())
    with pytest.raises(ValueError, match="remote link"):
        effects.apply_edits(
            copy,
            tmp_path / "changed.flp",
            hashlib.sha256(copy.read_bytes()).hexdigest(),
            [{"op": "swap", "track": 1, "slot": 6, "other_slot": 8}],
            False,
        )


def test_real_serum_fx_identity_in_new_generated_project(house):
    from fl_agent import presets

    src, digest = house
    try:
        installed = presets._scan_root("Effects").parent
    except ValueError as exc:
        pytest.skip(str(exc))
    effect = installed / "Effects/VST3/Serum 2 FX.fst"
    if not effect.is_file():
        pytest.skip("Serum 2 FX VST3 scan unavailable")
    dest = src.with_name("SerumFX.flp")
    change = {"op": "load_vst_effect", "track": 1, "slot": 0, "preset": str(effect)}
    saved = effects.apply_edits(src, dest, digest, [change], False)
    slot = saved["inserts"][0]["slots"][0]
    assert slot["enabled"] and slot["plugin"] == "Fruity Wrapper"
    ident = slot["wrapped_plugin"]
    assert (ident["plugin"], ident["vendor"]) == ("Serum2", "Xfer Records")
    assert ident["vst_guid_hex"] == "58455356736673516572756d20322066"
    assert ident["state_kind"] == "plugin_identity_only" and saved["host_reopened"] is False
    assert saved["vst_inputs"][0]["scan_record"] == str(effect)
    _, original = effects.read_events(effect)
    _, loaded = effects.read_events(dest)
    preset_state = next(e.data for e in original if e.id == 213)
    assert sum(e.id == 213 and e.data == preset_state for e in loaded) == 1
    assert slot["state_sha256"] == hashlib.sha256(preset_state).hexdigest()
    with pytest.raises(ValueError, match="private plugin state"):
        effects.apply_edits(
            src,
            src.with_name("NoNamedPatch.flp"),
            digest,
            [dict(change, require_program=True)],
            False,
        )
    instrument = installed / "Generators/VST3/Serum 2.fst"
    if instrument.is_file():
        copied = src.with_name("instrument.fst")
        copied.write_bytes(instrument.read_bytes())
        with pytest.raises(ValueError, match="absent from Installed/Effects"):
            effects.apply_edits(
                src, src.with_name("Reject.flp"), digest, [dict(change, preset=str(copied))], False
            )


@pytest.mark.parametrize(
    "tag,code,scan_dir", [(51, b"ABCD", "VST2"), (52, bytes(range(16)), "VST3")]
)
def test_vst_captured_effect_checks_id_vendor_and_preserves_state(
    tmp_path, monkeypatch, tag, code, scan_dir
):
    src = tmp_path / "Project.flp"
    # Master, one insert with ten empty slots, and the trailing insert boundary.
    params = b"".join(struct.pack("<4sBBHi", bytes(4), k, 31, 0x7040, v)
                      for k, v in [(0, 0), (192, 12000)])
    events = [
        Event(199, b"24.2.99.4720\0"), Event(225, params), Event(236, b""), Event(236, b""),
        *(number(98, slot) for slot in range(10)), Event(235, b"\x01"), Event(236, b""),
    ]
    src.write_bytes(encode(b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96), events))
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    db = tmp_path / "Installed"
    monkeypatch.setenv("FL_AGENT_PLUGIN_DB", str(db))
    scan = db / "Effects" / scan_dir
    scan.mkdir(parents=True)

    def write(path, name, vendor, state):
        chunks = [(tag, code), (54, name), (56, vendor), (53, state)]
        payload = struct.pack("<I", 8) + b"".join(
            struct.pack("<IQ", k, len(v)) + v for k, v in chunks
        )
        path.write_bytes(
            encode(
                b"FLhd" + struct.pack("<IHHH", 6, 0x30, 2, 96),
                [string(201, "Fruity Wrapper"), Event(212, bytes(8) + b"wrapper"), Event(213, payload)],
            )
        )

    fst = tmp_path / "capture.fst"
    change = {
        "op": "load_vst_effect",
        "track": 1,
        "slot": 0,
        "preset": str(fst),
        "require_program": True,
    }
    dest = tmp_path / "Output.flp"
    write(scan / "database.fst", b"Effect", b"Developer", b"")
    for name, vendor in [(b"Effect", b"Other"), (b"Other", b"Developer")]:
        write(fst, name, vendor, b"opaque")
        with pytest.raises(ValueError, match="absent from Installed/Effects"):
            effects.apply_edits(src, dest, digest, [change], False)
        assert not dest.exists()
    write(fst, b"Effect", b"Developer", b"opaque")
    output = effects.apply_edits(src, dest, digest, [change], False)
    ident = output["inserts"][0]["slots"][0]["wrapped_plugin"]
    assert ident["private_state_sha256"] == hashlib.sha256(b"opaque").hexdigest()
    _, written = read_events(dest)
    assert next(e.data for e in written if e.id == 212) == struct.pack("<II", 1, 0) + b"wrapper"
