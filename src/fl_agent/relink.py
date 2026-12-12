"""Rebind a moved generated FLP to its local, content-verified source WAVs."""

import json
from pathlib import PureWindowsPath

from .arrangement import ProjectFile, publish_copy
from .flp_events import Event
from .generator import CHANNELS
from .presets import _channel_bounds, _inspect_events, _one
from .projects import digest, local


def _verified_assets(folder, manifest):
    expected = {name + ".wav" for name in CHANNELS if name != "Lead"}
    hashes = manifest.get("asset_sha256")
    if not isinstance(hashes, dict) or set(hashes) != expected:
        raise ValueError("build.json must contain SHA-256 values for all five original sampler WAVs.")
    assets = {}
    for name in sorted(expected):
        sample = local(folder / name)
        if sample.parent != folder or digest(sample) != hashes[name]:
            raise ValueError(f"Missing or mismatched local source WAV: {name}")
        assets[name] = sample
    return assets


def _has_wrapper_replacement(events, channel, filename):
    try:
        first, last = _channel_bounds(events, channel)
        block = events[first:last]
        if _one(block, 21).number != 2:
            return False
        name = _one(block, 203).data.decode("utf-16-le").rstrip("\0")
        if name != filename.removesuffix(".wav"):
            return False
        _inspect_events(block)
    except (ValueError, StopIteration):
        return False
    return True


def relink_samples(project: str, destination: str, dry_run: bool = True) -> dict:
    """Verify build.json and five sibling WAVs, then rewrite only native sampler path events."""
    src, dest = local(project), local(destination, existing=False)
    if dest.suffix.casefold() != ".flp" or dest.exists() or not dest.parent.is_dir():
        raise ValueError("Choose a new .flp in an existing workspace folder.")
    folder = src.parent
    manifest_path = local(folder / "build.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("Expected a generated build.json object.")
    assets = _verified_assets(folder, manifest)
    source = ProjectFile.read(src)
    if source.version != "24.2.99.4720":
        raise ValueError("Relinking supports the generated example format only.")
    channel_names = {value: name + ".wav" for name, value in CHANNELS.items() if name != "Lead"}
    channel, replacements, paths = None, {}, []
    seen = set()
    for i, event in enumerate(source.events):
        if event.key == 64:
            channel = int.from_bytes(event.data, "little")
        elif event.key == 196:
            old = event.data.decode("utf-16-le").rstrip("\0")
            name = PureWindowsPath(old).name
            if channel_names.get(channel) != name:
                raise ValueError(f"Unknown sampler reference for channel {channel}: {name}")
            if channel in seen:
                raise ValueError(f"Duplicate sampler reference for channel {channel}: {name}")
            seen.add(channel)
            new = str(assets[name])
            replacements[i] = (new + "\0").encode("utf-16-le")
            paths.append({"channel": channel, "from": old, "to": new, "sha256": manifest["asset_sha256"][name]})
    if missing := channel_names.keys() - seen:
        events = [Event(event.key, event.data) for event in source.events]
        unexplained = [channel_names[index] for index in sorted(missing)
                       if not _has_wrapper_replacement(events, index, channel_names[index])]
        if unexplained:
            raise ValueError(f"Missing generated sampler references: {', '.join(unexplained)}")
    if not paths:
        raise ValueError("No generated sampler references were found.")
    raw = source.rewrite(replacements)
    checked = ProjectFile(raw)
    if len(checked.events) != len(source.events) or checked.header != source.header:
        raise RuntimeError("FLP sample path readback failed.")
    for i, (original, out) in enumerate(zip(source.events, checked.events)):
        if i in replacements:
            if out.key != 196 or out.data != replacements[i]:
                raise RuntimeError("FLP sample path readback failed.")
        elif out.encoded != original.encoded:
            raise RuntimeError("An unrelated FLP event changed during relinking.")
    result = {"source": "saved_file", "project": str(src), "destination": str(dest), "paths": paths,
              "verified_asset_count": len(assets), "source_sha256": source.digest,
              "output_sha256": checked.digest, "host_reopened": False}
    if dry_run:
        return {**result, "status": "preview"}
    # Detect a user editing source assets while the request was in flight.
    _verified_assets(folder, manifest)
    publish_copy(src, dest, raw, source.digest)
    return {**result, "status": "verified_saved_file"}
