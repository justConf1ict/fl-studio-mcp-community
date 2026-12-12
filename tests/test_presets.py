import hashlib
from pathlib import Path
import struct

import pytest

from fl_agent.flp_events import Event, encode, number, read_events, string
from fl_agent.generator import inspect_generated
from fl_agent.presets import apply_wrapper_preset, inspect_wrapper_preset, list_vendor_presets


def _fixture(directory, state=b"", identity=None, fourcc=False, binary=None):
    """Synthetic Fruity Wrapper fixture. Kept independent of purchased plugin data."""
    fields = [(51 if fourcc else 52, identity or bytes.fromhex("535453564c666c626162730000000000")),
              (54, b"LABS"), (56, b"Spitfire Audio")]
    if state:
        fields.append((53,state))
    if binary is not None:
        fields.append((55, str(binary).encode("utf-8") + b"\0"))
    payload = struct.pack("<I",8)
    for key, data in fields:
        payload += struct.pack("<IQ",key,len(data)) + data
    return _write_wrapper(directory, payload)


def _write_wrapper(directory, payload):
    events = [string(201, "Fruity Wrapper"), Event(212, bytes(52)), Event(213, payload)]
    path = directory/"snapshot.fst"
    path.write_bytes(encode(b"FLhd" + struct.pack("<IHHH", 6, 0x30, 2, 48), events))
    return str(path)


def test_v12_effect_inspection_preserves_private_state(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    effects = tmp_path / "Installed" / "Effects" / "VST3"
    effects.mkdir(parents=True)
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(workspace))
    monkeypatch.setenv("FL_AGENT_PLUGIN_DB", str(effects.parent.parent))
    state = b'{"effect_name":"Example"}\0JUCEPrivateData\xff'
    fields = [(1, bytes(20)), (2, bytes(25)), (30, bytes(16)), (31, bytes(12)),
              (32, bytes(12)), (50, struct.pack("<IIII", 7, 0, 0, 0)),
              (52, bytes(range(16))), (54, b"EffectorIsCode"), (56, b"EffectorIsCode")]
    identity = struct.pack("<I", 12) + b"".join(
        struct.pack("<IQ", tag, len(data)) + data for tag, data in fields
    )
    state_chunk = struct.pack("<IQ", 53, len(state)) + state
    preset = Path(_write_wrapper(effects, identity + state_chunk))
    original = preset.read_bytes()
    result = inspect_wrapper_preset(str(preset))
    assert result["plugin"] == "EffectorIsCode"
    assert result["private_state_sha256"] == hashlib.sha256(state).hexdigest()
    assert result["host_loaded"] is False
    assert preset.read_bytes() == original

    for payload, error in [
        (identity + state_chunk + struct.pack("<IQ", 99, 0), "final chunk"),
        (identity + state_chunk[:-1], "Truncated"),
    ]:
        with pytest.raises(ValueError, match=error):
            inspect_wrapper_preset(_write_wrapper(effects, payload))


def _database(tmp_path, monkeypatch, identity=None, fourcc=False, role="Generators"):
    db = tmp_path/"Installed"
    folder = db/role/("VST" if fourcc else "VST3")
    folder.mkdir(parents=True)
    _fixture(folder, identity=identity, fourcc=fourcc)
    monkeypatch.setenv("FL_AGENT_PLUGIN_DB", str(db))


@pytest.fixture
def sampler_project(tmp_path):
    note = struct.pack("<IHHIHH8B", 0, 0x4000, 6, 12, 60, 0, 0, 0, 0, 0, 64, 100, 0, 0)
    clip = struct.pack("<IHHIH", 0, 20480, 20481, 96, 499).ljust(80, b"\0")
    events = [
        Event(199, b"24.2.99.4720\0"), number(156, 120000), number(17, 4), number(18, 4),
        number(65, 1), string(193, "Pattern"), Event(224, note),
        Event(227, bytes.fromhex("00000400000000000880000008000000d5010000")),
        number(64, 6), number(21, 0), string(201, ""), Event(212, bytes(52)), number(41, 0),
        string(203, "Chord"), string(196, "Chord.wav"), number(99, 0), Event(233, clip),
    ]
    src = tmp_path / "sampler.flp"
    src.write_bytes(encode(b"FLhd" + struct.pack("<IHHH", 6, 0, 7, 96), events))
    return src


def test_preset_state_roundtrip_on_copy(tmp_path, monkeypatch, sampler_project):
    monkeypatch.setenv("FL_AGENT_WORKSPACE",str(tmp_path))
    _database(tmp_path, monkeypatch)
    src = sampler_project
    original = src.read_bytes()
    dest = tmp_path/"instrument.flp"
    fst = _fixture(tmp_path, b"synthetic-opaque-program-data\x00\xff")
    preset = inspect_wrapper_preset(fst)
    assert preset["state_kind"] == "captured_plugin_data"
    planned = apply_wrapper_preset(str(src),fst,str(dest))
    assert planned["status"] == "preview" and not dest.exists()
    saved = apply_wrapper_preset(str(src),fst,str(dest),dry_run=False)
    assert saved["host_loaded"] is False and saved["private_state_sha256"] == preset["private_state_sha256"]
    assert saved["status"] == "verified_saved_file"
    before, after = inspect_generated(src), inspect_generated(dest)
    for field in ("notes","playlist","patterns","automation","links","ppq","bpm"):
        assert before[field] == after[field]
    assert src.read_bytes() == original
    with pytest.raises(ValueError):
        apply_wrapper_preset(str(src),fst,str(dest),dry_run=False)
    with pytest.raises(ValueError, match="Lead"):
        apply_wrapper_preset(str(src),fst,str(tmp_path/"lead.flp"),channel=0,dry_run=False)


def test_captured_vst3_bundle_requires_inner_binary(tmp_path, monkeypatch, sampler_project):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    _database(tmp_path, monkeypatch)
    bundle = tmp_path / "Test.vst3"
    binary = bundle / "Contents" / "x86_64-win" / bundle.name
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"MZ")
    destination = tmp_path / "loaded.flp"

    fst = _fixture(tmp_path, binary=bundle)
    with pytest.raises(ValueError, match="inner VST3 binary"):
        apply_wrapper_preset(str(sampler_project), fst, str(destination), dry_run=False)
    assert not destination.exists()

    fst = _fixture(tmp_path, binary=binary)
    result = apply_wrapper_preset(str(sampler_project), fst, str(destination), dry_run=False)
    assert result["status"] == "verified_saved_file"
    _, events = read_events(destination)
    assert any(e.id == 213 and str(binary).encode("utf-8") in e.data for e in events)


def test_database_identity_without_program(tmp_path, monkeypatch, sampler_project):
    monkeypatch.setenv("FL_AGENT_WORKSPACE",str(tmp_path))
    fst = _fixture(tmp_path)
    record = inspect_wrapper_preset(fst)
    assert record["plugin"] == "LABS" and record["vendor"] == "Spitfire Audio"
    assert record["state_kind"] == "plugin_identity_only"
    assert record["private_state_sha256"] is None
    with pytest.raises(ValueError,match="named patch"):
        apply_wrapper_preset(str(sampler_project),fst,str(tmp_path/"copy.flp"),require_program=True)
    (tmp_path/"invalid.zpreset").write_bytes(b"vendor preset")
    with pytest.raises(ValueError, match="fst"):
        inspect_wrapper_preset(str(tmp_path/"invalid.zpreset"))


def test_vendor_search_order_and_types(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_LABS_LIBRARY",str(tmp_path))
    monkeypatch.setenv("FL_AGENT_SERUM2_LIBRARY",str(tmp_path))
    for name in ("LABS_Soft_Piano.zpreset","Soft Piano.zpreset","Soft Piano.fxp","Soft.SerumPreset"):
        (tmp_path/name).write_bytes(b"fixture")
    out = list_vendor_presets("LABS","soft piano",limit=1)
    assert out["total"] == 2 and out["next_offset"]==1 and out["host_loaded"] is False
    assert out["items"][0]["name"]=="Soft Piano"
    assert list_vendor_presets("Serum 2","soft")["total"]==1


@pytest.mark.parametrize(("identity","fourcc"), [(bytes(range(16)),False), (b"Z123",True)])
def test_discover_uncatalogued_instrument_ids(tmp_path, monkeypatch, identity, fourcc, sampler_project):
    monkeypatch.setenv("FL_AGENT_WORKSPACE",str(tmp_path))
    _database(tmp_path, monkeypatch, identity=identity, fourcc=fourcc, role="Effects")
    project = str(sampler_project)
    fst = _fixture(tmp_path,b"program",identity=identity,fourcc=fourcc)
    dest = tmp_path/"FourthInstrument.flp"
    with pytest.raises(ValueError,match="absent from Installed/Generators"):
        apply_wrapper_preset(project,fst,str(dest),dry_run=False,require_program=True)
    _database(tmp_path, monkeypatch, identity=identity, fourcc=fourcc)
    result = apply_wrapper_preset(project,fst,str(dest),dry_run=False,require_program=True)
    assert Path(result["generator_scan_record"]).is_file()
    assert result["status"] == "verified_saved_file"
