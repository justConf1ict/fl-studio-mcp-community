import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import mido
import numpy as np
import pytest
import soundfile as sf

from fl_agent import cli, instruments as audio, upright as piano
from fl_agent.session import compose_session


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("FL_AGENT_SOUND_KIT", str(tmp_path / "kit.json"))
    # Short controlled signals for frequency, round-robin and stereo assertions only.
    t = np.arange(16000) / 32000
    for name, hz in (("soft", 220), ("loud", 330), ("other", 440)):
        sf.write(tmp_path / (name + ".flac"), np.sin(2 * np.pi * t * hz) * .2, 32000)

    def zone(name, velocity):
        file = tmp_path / (name + ".flac")
        return {"file": file.name, "root": 60, "velocity": velocity,
                "sha256": hashlib.sha256(file.read_bytes()).hexdigest()}

    rows = [zone("soft", 40), zone("loud", 100), zone("other", 100)]
    (tmp_path / "bank.json").write_text(json.dumps(rows))
    kit = {"Keys": {"bank": "bank.json", "pan": -.75, "peak_db": 0},
           "Hits": {"samples": ["soft.flac", "other.flac"], "peak_db": 0}}
    (tmp_path / "kit.json").write_text(json.dumps(kit))
    return tmp_path


def event(pitch=60, velocity=1, start=0, duration=96):
    return {"pitch": pitch, "velocity": velocity, "start": start, "duration": duration}


def pitch(wave, second=0):
    start = round(audio.RATE * second)
    segment = wave[start:start + audio.RATE // 5, 0]
    return np.abs(np.fft.rfft(segment)).argmax() * audio.RATE / len(segment)


def test_bank_pitch_velocity_variants_stem_sum_and_midi(studio):
    roles = audio.list_instruments()["roles"]
    assert roles["Keys"]["source"] == "bank" and roles["Hits"]["files_present"]
    plan = {"Keys": [event(60, .3), event(60, 1, 96), event(60, 1, 192), event(72, 1, 288)],
            "Hits": [event(36, 1), event(36, .75, 96)]}
    result = audio.render_score("renders/take", plan, 120)
    assert 0 < result["stereo"]["mono_fold_loss_db"] < 1
    assert 0 < result["master_trim"] < 1
    mixed, rate = sf.read(result["wav"])
    assert rate == 44100 and mixed.shape == (rate * 3, 2)
    assert np.max(abs(mixed)) == pytest.approx(10 ** (-2 / 20), abs=1e-6)
    keys, hits = [sf.read(studio / "renders/take" / s["file"])[0] for s in result["stems"]]
    np.testing.assert_allclose(keys + hits, mixed, atol=1e-6)
    np.testing.assert_allclose(keys[:, 1], keys[:, 0] / 2)
    assert [pitch(keys, i / 2) for i in range(4)] == [220, 330, 440, 660]
    assert [pitch(hits, i / 2) for i in range(2)] == [220, 440]
    assert not any(s["quiet_event_indices"] for s in result["stems"])
    midi = mido.MidiFile(result["midi"])
    assert midi.type == 1 and midi.ticks_per_beat == 96 and midi.length == pytest.approx(2)
    assert [t.name for t in midi.tracks] == ["", "Keys", "Hits"]
    assert [m.note for m in midi.tracks[1] if m.type == "note_on"] == [60, 60, 60, 72]
    assert [m.type for m in midi.tracks[1] if m.type.startswith("note")] == ["note_on", "note_off"] * 4
    with pytest.raises(FileExistsError):
        audio.render_score("renders/take", plan, 120)
    assert json.loads((studio / "renders/take/render.json").read_text()) == result


def test_plugin_transpose_midi_and_quiet_windows(studio, monkeypatch):
    kit = {"Bass": {"plugin": "bass.vst3", "key_range": [40, 56], "transpose": 12, "preset": "bass.vstpreset"}}
    (studio / "kit.json").write_text(json.dumps(kit))
    (studio / "bass.vst3").touch()
    assert not audio.list_instruments()["roles"]["Bass"]["files_present"]
    (studio / "bass.vstpreset").touch()

    def probe(path, *, preset, output_wav, notes, timeout):
        assert Path(path).name == "bass.vst3" and Path(preset).name == "bass.vstpreset"
        assert [n["pitch"] for n in notes] == [40, 47]
        wave = np.zeros((audio.RATE, 2))
        wave[2] = .5
        sf.write(output_wav, wave, audio.RATE)
        return {"name": "Bass"}

    monkeypatch.setattr(audio, "probe_vst", probe)
    with pytest.raises(ValueError, match="outside configured range"):
        audio.render_score("bass", {"Bass": [event(27)]}, 120)
    result = audio.render_score("bass", {"Bass": [event(28), event(35, start=96)]}, 120)
    assert result["stems"][0]["quiet_event_indices"] == [1]
    assert [m.note for m in mido.MidiFile(result["midi"]) if m.type == "note_on"] == [40, 47]


@pytest.mark.parametrize("notes", [
    [event(73)], [event(60, 0)], [event(60, 1, 96 * 60)], [event(60, 2)],
    [event(60, duration=0)], [], [event()] * 257,
])
def test_bad_performance_never_leaves_a_partial_take(studio, notes):
    with pytest.raises(ValueError):
        audio.render_score("take", {"Hits": [event()], "Keys": notes}, 120)
    assert not (studio / "take").exists() and not list(studio.glob("score-*"))


def test_bank_hash_and_directory_confinement(studio):
    (studio / "loud.flac").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="integrity"):
        audio.render_score("take", {"Keys": [event()]}, 100)
    sub = studio / "bank"
    sub.mkdir()
    rows = [{"file": "../other.flac", "velocity": 77, "root": 60}]
    (sub / "bank.json").write_text(json.dumps(rows))
    (studio / "kit.json").write_text(json.dumps({"Keys": {"bank": "bank/bank.json"}}))
    with pytest.raises(ValueError, match="stay in"):
        audio.render_score("take", {"Keys": [event()]}, 100)
    with pytest.raises(ValueError, match="outside"):
        audio.render_score("../escape", {"Keys": [event()]}, 100)
    assert not (studio / "take").exists()


@pytest.mark.parametrize("config", [
    {"samples": []}, {"samples": [1]}, {"bank": "bank.json", "samples": ["a"]},
    {"plugin": "bass.vst3", "key_range": [55, 20]}, {"bank": "bank.json", "transpose": -2},
    {"plugin": "bass.vst3", "preset": None}, {"samples": ["a"], "pan": float("nan")},
])
def test_bad_kit_rejected_while_listing(studio, config):
    (studio / "kit.json").write_text(json.dumps({"Keys": config}))
    with pytest.raises(ValueError):
        audio.list_instruments()


def piano_archive(studio, monkeypatch, fault=None):
    payload = (studio / "soft.flac").read_bytes()
    files = [f"{p}{n}_{v}_RR{r}.flac" for p in "CG" for n in range(1, 7)
             for v, r in [("pp", 1), ("mf", 1), ("mf", 2), ("f", 1)]][:47]
    if fault == "name":
        files[0] = "../escape.flac"
    manifest = json.dumps([{"file": name, "root": 60, "velocity": 80,
                            "sha256": hashlib.sha256(payload).hexdigest()} for name in files]).encode()
    if fault != "manifest":
        monkeypatch.setattr(piano, "MANIFEST", hashlib.sha256(manifest).hexdigest())
    path = studio / "piano.zip"
    with ZipFile(path, "w") as z:
        z.writestr(piano.PREFIX + "bank.json", manifest)
        z.writestr("../../outside", b"never extract")
        for name in files:
            z.writestr(piano.PREFIX + name, b"invalid" if fault == "sample" else payload)
    return path


def test_fetch_piano_and_custom_score_cli(studio, monkeypatch, capsys):
    monkeypatch.delenv("FL_AGENT_SOUND_KIT")
    with pytest.raises(ValueError, match="fetch-piano"):
        audio.list_instruments()
    archive = piano_archive(studio, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["fl-agent", "fetch-piano", "--archive", str(archive)])
    assert cli.main() == 0 and json.loads(capsys.readouterr().out)["recordings"] == 47
    archive.unlink()
    assert piano.fetch_piano(archive)["status"] == "verified"  # local repeat, no network
    assert set(audio.list_instruments()["roles"]) == {"Keys"}
    (studio / "notes.json").write_text(json.dumps({"tracks": {"Keys": [event()]}, "bpm": 120}))
    monkeypatch.setattr(sys, "argv", ["fl-agent", "session", "demo", "--score", "notes.json"])
    assert cli.main() == 0 and Path(json.loads(capsys.readouterr().out)["wav"]).is_file()
    sample = next((studio / "instruments/upright").glob("*.flac"))
    sample.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Different or incomplete piano"):
        piano.fetch_piano(archive)
    assert sample.read_bytes() == b"changed"


@pytest.mark.parametrize("fault", ["manifest", "sample", "name"])
def test_fetch_piano_rejects_bad_archives(studio, monkeypatch, fault):
    with pytest.raises(ValueError):
        piano.fetch_piano(piano_archive(studio, monkeypatch, fault))
    assert not list((studio / "instruments").iterdir())
    assert not (studio / "escape.flac").exists()


def test_offline_example_arrangements_are_ready_for_instruments():
    for arrangement, size, count in [("piano", 1, 116), ("band", 7, 240)]:
        score = compose_session(arrangement)
        assert len(score["tracks"]) == size and sum(map(len, score["tracks"].values())) == count
        for notes in score["tracks"].values():
            events = audio._events(notes, 60 / (score["bpm"] * score["ppq"]))
            assert len(events) <= 128
            ends = {}
            for note in notes:
                assert note["start"] >= ends.get(note["pitch"], 0)
                ends[note["pitch"]] = note["start"] + note["duration"]


def test_house_audition_expands_repeated_saved_clips(studio, monkeypatch):
    from fl_agent import preview

    state = {"ppq": 96, "bpm": 128, "notes": {7: [
        {"channel": 1, "pitch": 60, "velocity_raw": 96, "tick": 12, "duration": 48},
        {"channel": 1, "pitch": 64, "velocity_raw": 80, "tick": 80, "duration": 48},
    ]}, "playlist": [
        {"kind": "channel", "id": 4, "start": 0, "length": 96},
        {"kind": "pattern", "id": 7, "start": 0, "length": 96},
        {"kind": "pattern", "id": 7, "start": 96, "length": 72},
    ]}
    monkeypatch.setattr(preview, "inspect_generated", lambda path: state)
    result = preview.instrument_score(studio)
    assert result["ppq"] == 96 and result["bpm"] == 128
    assert result["tracks"]["Kick"] == [
        event(60, .75, 12, 48), event(64, .625, 80, 16), event(60, .75, 108, 48)]
