"""Discover vendor patches and transplant a captured FL generator wrapper into a new FLP."""

import hashlib
import argparse
import json
import os
from pathlib import Path, PureWindowsPath
import re
import struct

from .flp_events import encode, number, read_events
from .generator import CHANNELS, inspect_generated
from .projects import digest, local, workspace


_LIBRARIES = {
    "labs": ("FL_AGENT_LABS_LIBRARY", "Spitfire", ".zpreset"),
    "serum": ("FL_AGENT_SERUM_LIBRARY", "Documents/Xfer/Serum Presets/Presets", ".fxp"),
    "serum 2": ("FL_AGENT_SERUM2_LIBRARY", "Documents/Xfer/Serum 2 Presets/Presets", ".serumpreset"),
}


def _words(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def list_vendor_presets(plugin: str, query: str = "", limit: int = 50, offset: int = 0) -> dict:
    """Search the instrument's own library. File discovery does not open a plugin."""
    if plugin.casefold() not in _LIBRARIES:
        raise ValueError("Choose LABS, Serum or Serum 2.")
    if not 1 <= limit <= 256 or offset < 0:
        raise ValueError("Use limit 1..256 and a nonnegative offset.")
    key, default, ext = _LIBRARIES[plugin.casefold()]
    root = Path(os.getenv(key, str(Path.home()/default))).resolve()
    if not root.is_dir():
        raise ValueError(f"Library unavailable. Set {key} to the instrument's preset folder.")
    terms = _words(query)
    found = []
    for path in root.rglob("*"):
        if path.suffix.casefold() != ext or not path.is_file() or not path.resolve().is_relative_to(root):
            continue
        name = _words(path.stem)
        if terms in name:
            found.append((name != terms, name, str(path)))
    found.sort()
    page = found[offset:offset+limit]
    return {"source": "vendor_library_files", "plugin": plugin, "root": str(root), "total": len(found),
            "items": [{"name": Path(path).stem, "path": path, "format": ext} for _, _, path in page],
            "next_offset": offset+limit if offset+limit < len(found) else None, "host_loaded": False}


def _preset_path(preset, role="Generators"):
    candidate = Path(preset)
    path = (workspace()/candidate).resolve(strict=True)
    if path.suffix.casefold() != ".fst" or not path.is_file() or path.stat().st_size > 128*1024**2:
        raise ValueError("Select a Fruity Wrapper .fst up to 128 MiB.")
    if path.is_relative_to(workspace()):
        return local(path)
    roots = [Path(item).resolve() for item in os.getenv("FL_AGENT_PRESET_ROOTS", "").split(os.pathsep) if item]
    if any(path.is_relative_to(root) for root in roots):
        return path
    roles = ("Generators", "Effects") if role is None else (role,)
    installed = _scan_root()
    if any(path.is_relative_to((installed / kind).resolve()) for kind in roles):
        return path
    choices = " or ".join(f"Installed/{kind}" for kind in roles)
    raise ValueError(f"Choose an FST in the workspace, {choices} or FL_AGENT_PRESET_ROOTS.")


def _scan_root(role=None):
    from .gui import GuiError, _database_root
    try:
        installed = _database_root()
        return (installed / role).resolve() if role else installed
    except GuiError as exc:
        raise ValueError(str(exc)) from exc


def _one(events, code):
    subset = [e for e in events if e.id==code]
    if len(subset) != 1:
        raise ValueError(f"Expected one event {code}, found {len(subset)}.")
    return subset[0]


def _chunks(payload):
    version = int.from_bytes(payload[:4], "little")
    if len(payload) < 4 or version not in (8, 10, 12):
        raise ValueError("Unsupported Fruity Wrapper payload version.")
    pos, fields = 4, {}
    while pos < len(payload):
        if len(payload)-pos < 12:
            raise ValueError("Truncated Fruity Wrapper chunk header.")
        tag, size = struct.unpack_from("<IQ", payload, pos)
        pos += 12
        if size > len(payload)-pos:
            raise ValueError("Truncated Fruity Wrapper chunk.")
        if version == 12 and tag == 53 and pos + size != len(payload):
            raise ValueError("Fruity Wrapper v12 plugin state must be the final chunk.")
        if tag in (51,52,53,54,55,56):
            if tag in fields:
                raise ValueError("Ambiguous Fruity Wrapper field.")
            fields[tag] = payload[pos:pos+size]
        pos += size
    if not fields.get(54) or not (fields.get(51) or fields.get(52)):
        raise ValueError("Missing plugin identity in Fruity Wrapper.")
    return fields


def _inspect_events(events):
    if _one(events, 201).data.decode("utf-16-le").rstrip("\0").casefold() != "fruity wrapper":
        raise ValueError("Only single-plugin Fruity Wrapper FSTs are supported.")
    _one(events, 212)
    payload = _one(events, 213).data
    fields = _chunks(payload)
    if fields.get(52) and fields.get(55):
        raw_path = fields[55].decode("utf-8").rstrip("\0")
        binary = Path(raw_path)
        if (binary.is_absolute() and not raw_path.startswith(("\\\\", "//"))
                and binary.suffix.casefold() == ".vst3" and binary.is_dir()):
            raise ValueError("Wrapper points to a bundle directory. Capture it with the inner VST3 binary path.")
    state = fields.get(53, b"")
    return {"wrapper": "Fruity Wrapper", "plugin": fields[54].decode("utf-8").rstrip("\0"),
            "vendor": fields.get(56, b"").decode("utf-8").rstrip("\0"),
            "vst_guid_hex": fields.get(52, b"").hex() or None,
            "vst_fourcc_hex": fields.get(51, b"").hex() or None,
            "wrapper_sha256": hashlib.sha256(payload).hexdigest(), "private_state_bytes": len(state),
            "private_state_sha256": hashlib.sha256(state).hexdigest() if state else None,
            "state_kind": "captured_plugin_data" if state else "plugin_identity_only"}


def _fst(path, *, plugin_only=False):
    header, events = read_events(path)
    if int.from_bytes(header[8:10], "little") not in ((0x30,) if plugin_only else (0x20, 0x30)):
        raise ValueError("Expected a single FL plugin or channel state.")
    return events, _inspect_events(events)


def inspect_wrapper_preset(preset: str) -> dict:
    path = _preset_path(preset, role=None)
    _, result = _fst(path)
    return {"source": "fl_saved_preset", "path": str(path), "host_loaded": False, **result}


def _scanned_plugin(fst, identity, role):
    """Require a matching VST3 class or VST2 FourCC in the operator's role-specific scan."""
    root = _scan_root(role)
    if role=="Effects" and not all(identity[k].strip() for k in ("plugin","vendor")):
        raise ValueError("Effect wrapper lacks a readable plugin or vendor name.")
    guid = identity["vst_guid_hex"]
    fourcc = identity["vst_fourcc_hex"]
    if guid and len(guid) == 32 and guid not in {"00"*16, "ff"*16}:
        folders, field = ("VST3",), "vst_guid_hex"
    elif fourcc and len(fourcc) == 8 and fourcc not in {"00"*4, "ff"*4}:
        folders, field = ("VST", "VST2"), "vst_fourcc_hex"
    else:
        raise ValueError("Missing a valid VST3 class ID or VST2 FourCC.")
    for folder_name in folders:
        folder = root / folder_name
        if fst.is_relative_to(folder):
            return fst
        for record in folder.rglob("*.fst"):
            record = record.resolve()
            if not record.is_file() or not record.is_relative_to(folder) or record.stat().st_size > 128*1024**2:
                continue
            try:
                _, candidate = _fst(record)
            except (ValueError, OSError, IndexError, struct.error):
                continue
            if candidate[field] != identity[field]:
                continue
            if (field == "vst_fourcc_hex" or role == "Effects") and (candidate["plugin"], candidate["vendor"]) != (
                    identity["plugin"], identity["vendor"]):
                continue
            return record
    raise ValueError(f"Plugin identity is absent from Installed/{role}. Scan it in FL Plugin Manager.")


def _channel_bounds(events, channel):
    starts = [i for i,e in enumerate(events) if e.id == 64 and e.number == channel]
    if len(starts) != 1:
        raise ValueError("The channel is absent or ambiguous.")
    start = starts[0]
    end = next(i for i in range(start+1,len(events)) if events[i].id in (64,65,99))
    return start, end


def apply_wrapper_preset(project: str, preset: str, destination: str, channel: int = 6,
                         dry_run: bool = True, require_program: bool = False) -> dict:
    """Replace one generated sampler in a new FLP, preserving notes, routing and clip placements."""
    src = local(project)
    dest = local(destination, existing=False)
    fst = _preset_path(preset)
    if src.suffix.casefold() != ".flp" or dest.suffix.casefold() != ".flp" or dest.exists():
        raise ValueError("Select an existing FLP and a new .flp destination.")
    if channel not in [v for k,v in CHANNELS.items() if k != "Lead"]:
        raise ValueError("Choose a sampler channel from the generated score; Lead owns its automation.")
    checksum = digest(src)
    state = inspect_generated(src)
    if state["links"] != ["00000400000000000880000008000000d5010000"]:
        raise ValueError("Unknown automation targets in this FLP; only the generated Lead link is supported.")
    captured, expected = _fst(fst)
    if require_program and not expected["private_state_bytes"]:
        raise ValueError("A named patch requires an FL-captured FST with private program data.")
    record = _scanned_plugin(fst, expected, "Generators")
    hdr, events = read_events(src)
    first, last = _channel_bounds(events, channel)
    old = events[first:last]
    if _one(old, 21).number != 0 or _one(old, 201).data != b"\0\0" or any(e.id == 213 for e in old):
        raise ValueError("Target is not a generated Sampler.")
    expected_name = next(name for name, ch in CHANNELS.items() if ch == channel)
    label = _one(old, 203).data.decode("utf-16-le").rstrip("\0")
    sample_name = _one(old, 196).data.decode("utf-16-le").rstrip("\0").replace("\\","/").rsplit("/",1)[-1]
    if label != expected_name or sample_name != expected_name+".wav":
        raise ValueError("Target sampler does not match the generated channel and source sample.")
    if src.parent != dest.parent:
        for event in events[:first]+events[last:]:
            if event.id == 196 and event.data:
                sample = event.data.decode("utf-16-le").rstrip("\0")
                if (sample and not Path(sample).is_absolute() and not PureWindowsPath(sample).is_absolute()
                        and not sample.startswith("%")):
                    raise ValueError("Keep the output next to the source FLP to preserve relative sample paths.")
    replacements = {21:number(21,2), 201:_one(captured,201), 212:_one(captured,212)}
    changed = []
    for event in old:
        if event.id == 196:
            continue
        changed.append(replacements.get(event.id, event))
        if event.id == 41:  # generator placement verified against the MiniSynth channel
            changed.append(_one(captured,213))
    if _inspect_events(changed) != expected:
        raise RuntimeError("Prepared channel does not contain the expected wrapper state.")
    result = {"source": "saved_file", "project": str(src), "channel": channel, "preset": str(fst),
              "destination": str(dest), "input_sha256": checksum, "generator_scan_record": str(record),
              "host_loaded": False, **expected}
    if dry_run:
        return {**result,"status": "preview"}
    from .arrangement import publish_copy

    publish_copy(src, dest, encode(hdr, events[:first] + changed + events[last:]), checksum)
    try:
        actual_header, actual = read_events(dest)
        i,j = _channel_bounds(actual, channel)
        if (actual_header != hdr or actual[:i] != events[:first] or actual[j:] != events[last:]
                or actual[i:j] != changed or _inspect_events(actual[i:j]) != expected):
            raise RuntimeError("Saved project did not preserve the captured wrapper.")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return {**result, "status": "verified_saved_file", "output_sha256": digest(dest)}


def main():
    parser = argparse.ArgumentParser(description="Apply a scanned FL VST generator preset to a project copy.")
    parser.add_argument("project")
    parser.add_argument("preset")
    parser.add_argument("destination")
    parser.add_argument("--channel", type=int, default=6, help="Generated sampler channel; default is Chord (6).")
    parser.add_argument("--apply", action="store_true", help="Write and re-read the new FLP. Default previews.")
    parser.add_argument("--require-program", action="store_true", help="Reject identity-only database entries.")
    args = parser.parse_args()
    try:
        report = apply_wrapper_preset(args.project, args.preset, args.destination, args.channel,
                                      dry_run=not args.apply, require_program=args.require_program)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
