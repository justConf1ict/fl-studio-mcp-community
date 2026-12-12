import os
import runpy
import struct
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fl_agent import score_tools
from fl_agent.arrangement import ClipEdit, ProjectFile, edit_playlist, inspect_playlist, publish_copy
from fl_agent.automation import (
    EnvelopeEdit,
    create_automation_clip,
    generate_curve,
    inspect_automation,
    link_automation_target,
    rewrite_automation,
)
from fl_agent.composition import (
    Note,
    Timing,
    arpeggiate,
    edit_notes,
    house_plan,
    voice_chords,
)
from fl_agent.piano import queue_score, score_result


def test_musical_units_and_seed():
    t = Timing(ppq=120, numerator=6, denominator=8, bpm=120)
    assert [t.ticks(1, u) for u in ("bars", "beats", "ticks", "seconds")] == [360, 60, 1, 240]
    plan = house_plan()
    assert plan == house_plan()
    assert house_plan(seed=99)["tracks"]["Lead"] != plan["tracks"]["Lead"]
    assert len(plan["tracks"]) == 6 and plan["bars"] == 16
    for name, rows in plan["tracks"].items():
        assert rows, name
        assert max(n["start"] + n["duration"] for n in rows) <= 16 * 4 * 96
    song = house_plan("song")
    assert [s["start_bar"] for s in song["sections"]] == [1, 9, 17, 33, 41, 57]
    assert song["bars"] == 64


def test_short_video_cues():
    from fl_agent.composition import video_timing

    plan = house_plan("short", seed=63)
    timing = video_timing(plan)
    assert timing["score_seconds"] == 15
    assert timing["cues"] == [
        {"name": "Build-up", "seconds": 0},
        {"name": "Breakdown", "seconds": 3.75},
        {"name": "Drop", "seconds": 5.625},
    ]
    for role in ("Kick", "Bass"):
        beats = {note["start"] / plan["ppq"] for note in plan["tracks"][role]}
        assert not any(8 <= beat < 12 for beat in beats)
        assert any(12 <= beat < 13 for beat in beats)


def test_transform_and_voicing():
    note = Note(pitch=60, start=23, duration=24, velocity=0.8)
    assert edit_notes([note], grid=24, swing=1, transpose=12) == [
        {"start": 36, "duration": 24, "pitch": 72, "velocity": 0.8}
    ]
    chords = voice_chords([[9, 0, 4], [5, 9, 0]])
    assert len(set(chords[0]) & set(chords[1])) == 2
    assert [n["pitch"] for n in arpeggiate([60, 64, 67], 4)] == [60, 64, 67, 60]
    with pytest.raises(ValueError):
        edit_notes([note], transpose=99)


@pytest.mark.parametrize("shape", ["linear", "exponential", "s", "pulse", "step", "periodic"])
def test_curve(shape):
    points = generate_curve(shape, 0, 1, count=17)
    edit = EnvelopeEdit(channel_id=5, points=points)
    assert edit.points[0].position == 0 and edit.points[-1].position == 1
    assert all(0 <= p.value <= 1 for p in edit.points)
    with pytest.raises(ValueError):
        EnvelopeEdit(channel_id=5, points=list(reversed(points)))


def event(key, payload):
    if key < 192:
        return bytes([key]) + payload
    n = len(payload)
    size = bytearray()
    while n >= 128:
        size.append(128 + n % 128)
        n //= 128
    return bytes([key]) + size + bytes([n]) + payload


def fixture_project(path):
    point_data = (
        bytes(17)
        + struct.pack("<I", 2)
        + struct.pack("<ddfIddfI", 0.0, 0.1, 0.0, 0, 32.0, 0.9, 0.0, 0)
    )
    row = bytearray(80)
    struct.pack_into("<IHHIH", row, 0, 0, 20480, 20481, 384, 499)
    struct.pack_into("<iiI", row, 24, 0, 384, 17)
    body = b"".join(
        [
            event(199, b"24.2.99.4720\0"),
            event(65, b"\x01\x00"),
            event(64, b"\x04\x00"),
            event(21, b"\x05"),
            event(203, "Filter\0".encode("utf-16-le")),
            event(234, point_data + b"opaque trailer"),
            event(99, b"\x00\x00"),
            event(233, row),
            event(250, b"opaque event"),
        ]
    )
    path.write_bytes(
        b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96) + b"FLdt" + struct.pack("<I", len(body)) + body
    )


def test_copy_edits(tmp_path):
    src, out, tmp = [tmp_path / n for n in ("source.flp", "automation.flp", "playlist.flp")]
    fixture_project(src)
    original = src.read_bytes()
    snapshot = inspect_automation(src)
    changes = [EnvelopeEdit(channel_id=4, points=generate_curve("s", 0.2, 0.85))]
    assert rewrite_automation(src, out, snapshot["sha256"], changes)["source"] == "offline_preview"
    assert not out.exists()
    rewrite_automation(src, out, snapshot["sha256"], changes, False)
    assert src.read_bytes() == original and b"opaque trailer" in out.read_bytes()
    edited = inspect_automation(out)["clips"][0]
    assert len(edited["points"]) == 33 and edited["native_span"] == 32
    with pytest.raises(FileExistsError):
        rewrite_automation(src, out, snapshot["sha256"], changes, False)
    with pytest.raises(ValueError):
        rewrite_automation(out, src, snapshot["sha256"], changes, False)
    edits = [
        ClipEdit(op="duplicate", index=0, start=384),
        ClipEdit(op="trim_end", index=1, duration=192),
    ]
    edit_playlist(src, tmp, snapshot["sha256"], 0, edits, False)
    items = inspect_playlist(tmp)["arrangements"][0]["clips"]
    assert len(items) == 2 and items[1]["duration"] == 192 and items[1]["start"] == 384
    raw = next(e.data for e in ProjectFile.read(tmp).events if e.key == 233)
    assert struct.unpack_from("<iI", raw, 80 + 28) == (192, 18)
    with pytest.raises(ValueError):
        ProjectFile(original[:-1])


@pytest.mark.parametrize("record_size", [32, 60, 80])
def test_playlist_record_sizes_and_track_bounds(tmp_path, record_size):
    path = tmp_path / "playlist.flp"
    fixture_project(path)
    project = ProjectFile.read(path)
    index = next(i for i, e in enumerate(project.events) if e.key == 233)
    first = struct.pack("<IHHIH", 0, 20480, 20481, 96, 499).ljust(record_size, b"\0")
    last = struct.pack("<IHHIH", 96, 20480, 2, 96, 0).ljust(record_size, b"\0")
    path.write_bytes(project.rewrite({index: first + last}))
    clips = inspect_playlist(path)["arrangements"][0]["clips"]
    assert [(c["track"], c["kind"], c["source_id"]) for c in clips] == [
        (1, "pattern", 1), (500, "channel", 2),
    ]
    path.write_bytes(project.rewrite({index: first + last[:-1]}))
    with pytest.raises(ValueError, match="Playlist record layout"):
        inspect_playlist(path)


def test_failed_staged_flp_readback_leaves_no_published_copy(tmp_path, monkeypatch):
    source, output = tmp_path / "source.flp", tmp_path / "copy.flp"
    fixture_project(source)
    original = source.read_bytes()
    project = ProjectFile.read(source)
    original_read = ProjectFile.read

    def read_corrupted_staging_file(path):
        assert Path(path) != source
        Path(path).write_bytes(original)
        return original_read(path)

    last = len(project.events) - 1
    edited = project.rewrite({last: b"new opaque event"})
    monkeypatch.setattr(ProjectFile, "read", read_corrupted_staging_file)
    with pytest.raises(OSError, match="Output verification failed"):
        publish_copy(source, output, edited, project.digest)
    assert source.read_bytes() == original
    assert list(tmp_path.iterdir()) == [source]


def test_piano_mailbox_executes_script_contract(tmp_path, monkeypatch):
    """In-process protocol regression with a test double; FL Studio is not running here."""

    class Score:
        PPQ = 96
        tsnum = 4
        tsden = 4

        def __init__(self):
            self.notes = []

        @property
        def noteCount(self):
            return len(self.notes)

        def getNote(self, i):
            return self.notes[i]

        def clearNotes(self, all):
            self.notes.clear()

        def addNote(self, n):
            self.notes.append(n)

    class Dialog:
        def __init__(self, *args):
            pass

        def addInputCombo(self, *args):
            pass

        def execute(self):
            return True

        def getInputValue(self, name):
            return 0

    host = SimpleNamespace(
        score=Score(),
        ScriptDialog=Dialog,
        Note=lambda: SimpleNamespace(number=0, time=0, length=1, velocity=0.8),
        Utils=SimpleNamespace(ShowMessage=lambda *args: None),
    )
    script = Path(__file__).parents[1] / "piano_roll" / "Agent Score.pyscript"
    monkeypatch.setitem(sys.modules, "flpianoroll", host)
    monkeypatch.setenv("FL_AGENT_PIANO_DIR", str(tmp_path))
    read = queue_score(tmp_path, "read", "A/Pattern 1/Kick", 96)
    assert read["status"] == "waiting_for_host"
    runpy.run_path(str(script))
    result = score_result(tmp_path, read["request_id"])
    assert result["status"] == "host_readback"
    rid = str(uuid4())
    kw = {
        "mailbox": tmp_path,
        "action": "replace",
        "target": "A/Pattern 1/Kick",
        "ppq": 96,
        "notes": [Note(pitch=60, start=0, duration=96, velocity=0.9)],
        "expected_hash": result["score_hash"],
        "request_id": rid,
    }
    queue_score(**kw)
    runpy.run_path(str(script))
    assert score_result(tmp_path, rid)["notes"][0]["pitch"] == 60
    assert queue_score(**kw)["status"] == "host_readback"
    assert len(host.score.notes) == 1
    with pytest.raises(ValueError):
        queue_score(**dict(kw, target="Other"))


def test_factory_automation_copy_if_installed(tmp_path):
    """Optional on-disk integration with a local Image-Line factory template."""
    roots = [Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Image-Line"]
    matches = sorted(
        roots[0].glob("FL Studio */Data/Templates/Utility/SFX transitions/SFX transitions.flp")
    )
    if not matches:
        pytest.skip("SFX transitions factory template unavailable")
    src = matches[-1]
    data = inspect_automation(src)
    clip = next(c for c in data["clips"] if c["name"] == "Low Pass Cut")
    dest = tmp_path / "automation-copy.flp"
    playlist_before = inspect_playlist(src)["arrangements"]
    rewrite_automation(
        src,
        dest,
        data["sha256"],
        [EnvelopeEdit(channel_id=clip["channel_id"], points=generate_curve("s", 0.17, 0.92, 9))],
        False,
    )
    readback = inspect_automation(dest)
    assert (
        next(c for c in readback["clips"] if c["channel_id"] == clip["channel_id"])["points"][-1][
            "value"
        ]
        == 0.92
    )
    assert inspect_playlist(dest)["arrangements"] == playlist_before


def test_factory_create_and_relink(tmp_path):
    base = Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Image-Line"
    candidates = base.glob("FL Studio */Data/Templates/Utility/SFX transitions/SFX transitions.flp")
    src = next((p for p in candidates if ProjectFile.read(p).version == "24.2.99.4720"), None)
    if src is None:
        pytest.skip("Supported SFX transitions factory revision unavailable")
    before = inspect_automation(src)
    proto = next(c["channel_id"] for c in before["clips"] if c["name"] == "Low Pass Cut")
    target = next(l for l in before["target_links"] if l["channel_id"] == proto)
    created = tmp_path / "created.flp"
    result = create_automation_clip(
        src,
        created,
        before["sha256"],
        proto,
        target["link_index"],
        0,
        11,
        16 * 384,
        8 * 384,
        "Lead sweep",
        generate_curve("s", 0.1, 0.9),
        False,
    )
    assert result["placement"]["start"] == 6144 and result["placement"]["duration"] == 3072
    info = inspect_automation(created)
    assert len(info["clips"]) == len(before["clips"]) + 1
    matched = [c for c in info["clips"] if c["channel_id"] == result["channel_id"]]
    assert matched[0]["name"] == "Lead sweep" and matched[0]["native_span"] == 32
    redirected = tmp_path / "redirect.flp"
    linked = link_automation_target(
        created, redirected, info["sha256"], proto, target["link_index"], False
    )
    assert linked["binding"] == target


def assert_piano_roll_note_flags(blobs):
    # FL Studio writes 0x4000 at offset 4 in each ordinary 24-byte note record.
    flags = {value for blob in blobs for (value,) in struct.iter_unpack("<4xH18x", blob)}
    assert flags == {0x4000}


def test_house_generator_checks_saved_mixer_routing_and_tuning(tmp_path, monkeypatch):
    from fl_agent import generator
    from fl_agent.flp_events import Event, encode, number, read_events, string

    header = b"FLhd" + struct.pack("<IHHH", 6, 0, 1, 96)
    basic, sfx = tmp_path / "Basic.flp", tmp_path / "SFX.flp"
    version = Event(199, b"24.2.99.4720\0")
    neutral_levels = Event(219, b"\0" * 24)
    donor_levels = Event(219, struct.pack("<IIiII4x", 12, 34, -3491, 56, 78))
    tuned_donor = Event(219, donor_levels.data[:8] + bytes(4) + donor_levels.data[12:])
    basic.write_bytes(encode(header, [
        version, number(17, 4), number(18, 4), number(156, 120000), Event(216, b""),
        number(64, 0), number(21, 0), string(196, "donor.wav"), string(203, "Sampler"),
        number(145, 0), neutral_levels, number(99, 0), Event(233, b""),
    ]))
    playlist = b"".join(struct.pack("<6xH72x", item) for item in (4, 20481))
    sfx.write_bytes(encode(header, [
        version, Event(227, bytes.fromhex("00000400000000000880000008000000d5010000")),
        number(64, 0), number(21, 2), string(201, "MiniSynth"), string(203, "Riser"),
        number(145, 1), donor_levels, number(64, 4), string(203, "Cutoff"), number(145, 0),
        Event(234, bytes(21)), number(99, 0), Event(233, playlist),
    ]))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(generator, "templates", lambda: (basic, sfx))

    saved = generator.generate("tuned")
    saved_header, events = read_events(saved["project"])
    levels = [event for event in events if event.id == 219]
    assert levels == [tuned_donor] + [neutral_levels] * 5
    assert [event.number for event in events if event.id == 22] == list(range(1, 7))
    assert all(events[index - 1].id == 22 for index, event in enumerate(events) if event.id == 219)
    assert [event.number for event in events if event.id == 145] == [0] * 7
    assert sum(event == donor_levels for event in read_events(sfx)[1]) == 1

    events[events.index(tuned_donor)] = donor_levels
    corrupt = encode(saved_header, events)
    monkeypatch.setattr(generator, "compile_events", lambda *_: corrupt)
    with pytest.raises(RuntimeError, match="Lead.*pitch"):
        generator.generate("detuned")
    assert not (tmp_path / "flp" / "detuned").exists()

    events[events.index(donor_levels)] = tuned_donor
    events[events.index(number(22, 1))] = number(22, 2)
    corrupt = encode(saved_header, events)
    with pytest.raises(RuntimeError, match="Lead.*mixer routing"):
        generator.generate("misrouted")
    assert not (tmp_path / "flp" / "misrouted").exists()

    lead_levels = events.index(tuned_donor)
    events[lead_levels - 1:lead_levels + 1] = [tuned_donor, number(22, 1)]
    corrupt = encode(saved_header, events)
    with pytest.raises(RuntimeError, match="Lead.*mixer routing"):
        generator.generate("misordered")
    assert not (tmp_path / "flp" / "misordered").exists()


def test_dnb_score_drums_and_beds():
    from fl_agent.composition import dnb_plan, video_timing

    plan = dnb_plan()
    assert plan == dnb_plan()
    tracks = plan["tracks"]
    assert [n["start"] for n in tracks["Kick"][:2]] == [0, 240]
    assert [n["start"] for n in tracks["Clap"][:2]] == [97, 289]
    assert tracks["Hi-hat"] != dnb_plan(17)["tracks"]["Hi-hat"]
    assert video_timing(plan)["cues"][1]["seconds"] == pytest.approx(16 * 60 / 174)
    for role in ("Bass", "Chord"):
        note, = tracks[role]
        assert note["start"] == 0 and note["duration"] == 16 * 384


def test_dnb_kit_duration_and_native_readback(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf
    from fl_agent import generator
    from fl_agent.composition import dnb_plan

    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    short, bed = tmp_path / "hit.wav", tmp_path / "bed.wav"
    sf.write(short, np.zeros(800), 8000)
    sf.write(bed, np.zeros(round(8000 * 64 * 60 / 174)), 8000)
    kit = dict.fromkeys(("Kick", "Clap", "Hi-hat", "Bass", "Chord"), short)
    with pytest.raises(ValueError, match="Bass bed"):
        generator.build_score("bad", dnb_plan(), 63, kit)
    assert not (tmp_path / "flp" / "bad").exists()
    try:
        generator.templates()
    except ValueError:
        pytest.skip("Supported local templates unavailable")
    kit.update(Bass=bed, Chord=bed)
    saved = generator.build_score("dnb", dnb_plan(), 63, kit)
    assert saved["notes"] == 249
    assert generator.inspect_generated(saved["project"])["bpm"] == 174


def test_house_song_reuses_native_pattern_ids(tmp_path, monkeypatch):
    from fl_agent import generator

    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    try:
        generator.templates()
    except ValueError:
        pytest.skip("Supported local templates unavailable")
    generated = generator.generate("reusable-song", kind="song", seed=99)
    state = generator.inspect_generated(generated["project"])
    clips = [clip for clip in state["playlist"] if clip["kind"] == "pattern"]
    uses = Counter(clip["id"] for clip in clips)
    assert set(uses) == set(state["patterns"]) == set(state["notes"])
    assert len(uses) == generated["patterns"] <= 25
    assert len(uses) < len(clips) < 80
    assert any(count >= 4 for count in uses.values())
    assert sum(len(state["notes"][c["id"]]) for c in clips) == generated["notes"]
    assert generated["notes"] == sum(map(len, house_plan("song", seed=99)["tracks"].values()))
    assert generated["saved_notes"] < generated["notes"]
    assert {p["id"]: p["placements"] for p in generated["pattern_inventory"]["patterns"]} == uses
    named = {p["name"]: p for p in generated["pattern_inventory"]["patterns"]}
    assert named["Kick - Main"]["length_ticks"] == 4 * 4 * state["ppq"]
    assert named["Hi-hat - Main"]["length_ticks"] == 4 * 4 * state["ppq"]
    assert named["Clap - Build fill"]["sections"] == ["Build-up"]
    assert named["Clap - Build fill"]["placements"] == 1

    raw = next(e.data for e in ProjectFile.read(generated["project"]).events if e.key == 233)
    serials = [struct.unpack_from("<I", raw, i + 32)[0] for i in range(0, len(raw), 80)]
    assert len(serials) == len(set(serials)) == generated["playlist_clips"]


def test_score_tools_paths_and_native_generator(tmp_path, monkeypatch):
    from fl_agent import generator

    tools = {}

    def register(fn):
        tools[fn.__name__] = fn
        return fn

    score_tools.register(register)
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    with pytest.raises(ValueError):
        tools["inspect_saved_playlist"](str(Path(__file__)))
    try:
        generator.templates()
    except ValueError:
        pytest.skip("Supported local templates unavailable")
    generated = generator.generate("house")
    src = generated["project"]
    assert Path(src) == tmp_path / "flp" / "house" / "House.flp"
    assert_piano_roll_note_flags(e.data for e in ProjectFile.read(src).events if e.key == 224)
    auto = tools["get_automation_clips"](src)
    points = tools["get_automation_points"](src, auto["clips"][0]["channel_id"])
    cut = tools["delete_automation_point"](
        src, "cut.flp", auto["sha256"], points["channel_id"], 1, False
    )
    assert cut["points"] == len(points["points"]) - 1
    playlist = tools["inspect_saved_playlist"](src)["arrangements"][0]
    clip = next(c for c in playlist["clips"] if c["kind"] == "channel")
    sweep = tools["create_filter_sweep"](
        src,
        "sweep.flp",
        auto["sha256"],
        points["channel_id"],
        auto["target_links"][0]["link_index"],
        playlist["arrangement_id"],
        8,
        0,
        8 * 4 * 96,
        reset_value=0.5,
        dry_run=False,
    )
    assert sweep["placement"]["duration"] == clip["duration"] and sweep["points"] == 34
