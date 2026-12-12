"""Drive one installed VST3 in a disposable native process and publish verified outputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

from .projects import local


class VstError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _binary(plugin):
    common = Path(os.environ.get("CommonProgramFiles", "C:/Program Files/Common Files")) / "VST3"
    roots = [common] + [Path(p) for p in os.getenv("FL_AGENT_VST3_ROOTS", "").split(os.pathsep) if p]
    path = Path(plugin).resolve(strict=True)
    if path.is_dir():
        path = (path / "Contents/x86_64-win" / path.name).resolve(strict=True)
    if path.suffix.lower() != ".vst3" or not path.is_file() or not any(
            path.is_relative_to(r.resolve()) for r in roots):
        raise VstError("PLUGIN_PATH", "Choose an installed VST3 under Common Files/VST3 or FL_AGENT_VST3_ROOTS")
    return str(path)


def _labs_metadata(preset: bytes):
    # Read only the plugin's own META family/name fields from its standard VST3 Comp chunk.
    if len(preset) < 56 or preset[:4] != b"VST3":
        return {}
    table, = struct.unpack_from("<Q", preset, 40)
    if table + 8 > len(preset) or preset[table:table + 4] != b"List":
        return {}
    count, = struct.unpack_from("<I", preset, table + 4)
    if count > 128 or table + 8 + 20 * count > len(preset):
        return {}
    for i in range(count):
        part, start, length = struct.unpack_from("<4sQQ", preset, table + 8 + 20 * i)
        if part != b"Comp" or length > 8_000_000 or start + length > table:
            continue
        chunk = preset[start:start + length]
        begin = chunk.find(b"<?xml")
        end = chunk.find(b"</Labs>", begin + 1)
        if begin < 0 or end < begin:
            continue
        xml = chunk[begin:end + 7]
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            continue
        try:
            root = ElementTree.fromstring(xml)
        except ElementTree.ParseError:
            continue
        meta = root.find("META")
        if root.tag == "Labs" and meta is not None:
            return {k: meta.get(k) for k in ("family", "name") if meta.get(k)}
    return {}


def _identify(instance, expected):
    meta = _labs_metadata(instance.preset_data) if instance.name.casefold() == "labs" else {}
    if expected and not any(value.casefold() == expected.casefold() for value in meta.values()):
        raise VstError("PRESET_UNVERIFIED", "The reported family or patch name does not match",
                       {"expected": expected, "observed": meta})
    return meta


def _midi(notes):
    if notes is None:
        notes = [{"pitch": 60, "velocity": 96, "start": 0.15, "duration": 0.8}]
    if not isinstance(notes, list) or not 1 <= len(notes) <= 128:
        raise VstError("INVALID_ARGUMENT", "Provide 1–128 MIDI notes")
    messages = []
    for note in notes:
        if not isinstance(note, dict):
            raise VstError("INVALID_ARGUMENT", "Expected a note object")
        key, vel = note.get("pitch"), note.get("velocity")
        start, length = note.get("start"), note.get("duration")
        if type(key) is not int or not 0 <= key <= 127 or type(vel) is not int or not 1 <= vel <= 127:
            raise VstError("INVALID_ARGUMENT", "MIDI pitch must be 0..127 and velocity 1..127")
        if any(type(v) not in (float, int) or not math.isfinite(v) for v in (start, length)):
            raise VstError("INVALID_ARGUMENT", "Note times must be finite seconds")
        if start < 0 or length <= 0 or start + length > 30:
            raise VstError("INVALID_ARGUMENT", "Each note must end within the 30-second preview")
        messages.extend([(bytes([0x90, key, vel]), start), (bytes([0x80, key, 0]), start + length)])
    messages.sort(key=lambda m: (m[1], m[0][0]))
    return messages, messages[-1][1] + 1.0


def _parameter(key, param):
    return {"key": key, "name": param.name, "value": float(param.raw_value),
            "display": param.string_value, "unit": param.label}


def _run_native(req, folder):
    stage = folder / "stage.txt"
    stage.write_text("importing_pedalboard", encoding="ascii")
    try:
        from pedalboard import load_plugin
    except ImportError as exc:
        raise VstError("VST_BACKEND_REQUIRED", "Install the optional Pedalboard dependency") from exc
    stage.write_text("loading_plugin", encoding="ascii")
    instance = load_plugin(req["plugin"])
    if "effector" in req:
        from .effector_preview import render_preset

        return render_preset(req, instance, folder)
    if req["preset"]:
        preset = Path(req["preset"])
        with preset.open("rb") as stream:
            header = stream.read(48)
        if len(header) != 48 or header[:4] != b"VST3" or header[8:40] != instance.preset_data[8:40]:
            raise VstError("PRESET_CLASS_MISMATCH", "Preset and plugin must have the same VST3 class ID")
        instance.load_preset(str(preset))
    if req["capture"]:
        stage.write_text("native_preset_browser", encoding="ascii")
        instance.show_editor()
    stage.write_text("reading_preset", encoding="ascii")
    metadata = _identify(instance, req["expected_preset"])
    stage.write_text("reading_parameters", encoding="ascii")
    params = instance.parameters
    query = req["query"].casefold()
    keys = [k for k, p in params.items() if query in k.casefold() or query in p.name.casefold()]
    changes = req["changes"]
    for key, value in changes.items():
        if key not in params:
            raise VstError("PARAMETER_UNAVAILABLE", "Parameter key is absent", {"key": key})
        if type(value) not in (float, int) or not 0 <= value <= 1:
            raise VstError("INVALID_ARGUMENT", "Use a normalized parameter value in 0..1", {"key": key})
    before = {k: _parameter(k, params[k]) for k in changes}
    for key, value in changes.items():
        params[key].raw_value = value
    reads = [_parameter(k, params[k]) for k in changes]
    for row in reads:
        if abs(row["value"] - changes[row["key"]]) > 0.0001:
            raise VstError("PARAMETER_MISMATCH", "Plugin returned a different normalized value", row)
    offset, limit = req["offset"], req["limit"]
    result = {"source": "isolated_pedalboard_vst3", "plugin": req["plugin"],
              "name": instance.name, "manufacturer": instance.manufacturer_name, "version": instance.version,
              "instrument": instance.is_instrument, "effect": instance.is_effect, "parameter_count": len(params),
              "matched_parameters": len(keys), "next_offset": offset + limit if offset + limit < len(keys) else None,
              "parameters": [_parameter(k, params[k]) for k in keys[offset:offset + limit]],
              "before": before, "changes_readback": reads, "preset_metadata": metadata,
              "loaded_preset_file": req["preset"], "expected_preset": req["expected_preset"]}
    if req["capture"]:
        saved = instance.preset_data
        (folder / "capture.vstpreset").write_bytes(saved)
        fresh = load_plugin(req["plugin"])
        fresh.load_preset(str(folder / "capture.vstpreset"))
        result["reloaded_preset_metadata"] = _identify(fresh, req["expected_preset"])
        instance = fresh
    if req["output"]:
        stage.write_text("rendering_midi", encoding="ascii")
        if not instance.is_instrument:
            raise VstError("NOT_INSTRUMENT", "MIDI audition requires an instrument VST3")
        import numpy as np
        import soundfile as sf
        messages, duration = _midi(req["notes"])
        rate = 44100
        audio = instance(messages, duration, rate, num_channels=2, buffer_size=512)
        if audio.ndim != 2 or audio.shape[0] != 2 or not audio.shape[1] or not np.isfinite(audio).all():
            raise VstError("INVALID_AUDIO", "Plugin returned invalid stereo audio")
        peak = float(np.max(np.abs(audio)))
        rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
        if peak <= 1e-7:
            raise VstError("SILENT_INSTRUMENT", "No measurable output in the requested audition", {"peak": peak})
        sf.write(str(folder / "audition.wav"), audio.T, rate, format="WAV", subtype="FLOAT")
        with sf.SoundFile(folder / "audition.wav") as check:
            if (check.frames, check.channels, check.samplerate) != (audio.shape[1], 2, rate):
                raise VstError("INVALID_AUDIO", "WAV header and plugin output differ")
        result["audio"] = {"frames": audio.shape[1], "sample_rate": rate, "peak": peak,
                           "rms": rms, "channels": 2, "note_count": len(messages) // 2}
    stage.write_text("releasing_plugin", encoding="ascii")
    return result


def _dest(name, extension):
    p = local(name, existing=False)
    if p.suffix.casefold() != extension or p.exists() or not p.parent.is_dir():
        raise VstError("OUTPUT_EXISTS_OR_INVALID", "Choose an unused output filename in an existing workspace folder")
    return p


def probe_vst(plugin: str, *, query: str = "", offset: int = 0, limit: int = 32, changes: dict | None = None,
              preset: str | None = None, output_wav: str | None = None, notes: list | None = None,
              timeout: int = 60, expected_preset: str | None = None, capture_preset: str | None = None) -> dict:
    if type(timeout) is not int or not 1 <= timeout <= (900 if capture_preset else 180):
        raise VstError("INVALID_ARGUMENT", "Invalid native process timeout")
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 128:
        raise VstError("INVALID_ARGUMENT", "Invalid parameter page (limit 1..128)")
    if not isinstance(query, str) or len(query) > 256 or (changes is not None and
            (not isinstance(changes, dict) or len(changes) > 32)):
        raise VstError("INVALID_ARGUMENT", "Invalid parameter query or changes")
    binary = _binary(plugin)
    if preset and Path(preset).suffix.casefold() != ".vstpreset":
        raise VstError("NATIVE_BROWSER_REQUIRED", "Load vendor-native patches in the plugin's own browser first")
    if expected_preset is not None and (not isinstance(expected_preset, str) or not expected_preset.strip()):
        raise VstError("INVALID_ARGUMENT", "Expected preset must be a nonempty patch or family name")
    if notes is not None:
        _midi(notes)
        if not output_wav:
            raise VstError("INVALID_ARGUMENT", "Audition notes require output_wav")
    output = _dest(output_wav, ".wav") if output_wav else None
    capture = _dest(capture_preset, ".vstpreset") if capture_preset else None
    req = {"plugin": binary, "query": query, "offset": offset, "limit": limit, "changes": changes or {},
           "expected_preset": expected_preset, "preset": str(local(preset)) if preset else None,
           "output": bool(output), "capture": bool(capture), "notes": notes}
    return run_isolated(req, timeout, output=output, capture=capture)


def run_isolated(req, timeout, *, output=None, capture=None, comparison=None):
    """Keep native plugin failures away from stdio and publish only completed files."""
    root = local("runs", existing=False)
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vst-", dir=root) as tmp:
        folder = Path(tmp)
        (folder / "request.json").write_text(json.dumps(req, allow_nan=False), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   EFFECTOR_DISCOVERY_DIR=str(folder / "instances"))
        try:
            proc = subprocess.run([sys.executable, "-m", "fl_agent.vst_probe", "--worker", str(folder)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env=env, timeout=timeout,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            stage = folder / "stage.txt"
            last_stage = stage.read_text(encoding="ascii") if stage.is_file() else "starting_worker"
            raise VstError("VST_TIMEOUT", "Isolated plugin process timed out and was stopped",
                           {"last_stage": last_stage, "seconds": timeout}) from exc
        result_path = folder / "result.json"
        if proc.returncode or not result_path.is_file():
            raise VstError("VST_PROCESS_FAILED", "Isolated plugin process exited", {"exit_code": proc.returncode})
        response = json.loads(result_path.read_text(encoding="utf-8"))
        if "error" in response:
            error = response["error"]
            raise VstError(error["code"], error["message"], error.get("details"))
        publications = []
        try:
            for dest, filename in ((capture, "capture.vstpreset"), (output, "audition.wav"),
                                   (comparison, "comparison.wav")):
                if dest is not None:
                    if os.name == "nt":
                        os.rename(folder / filename, dest)
                    else:
                        os.link(folder / filename, dest)
                    publications.append(dest)
        except Exception:
            for path in publications:
                path.unlink()
            raise
        if output:
            response["audio"]["path"] = str(output)
            with output.open("rb") as stream:
                response["audio"]["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        if capture:
            response["captured_preset"] = str(capture)
        if comparison:
            response["comparison"]["path"] = str(comparison)
        return response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--plugin")
    parser.add_argument("--query", default="")
    parser.add_argument("--preset")
    parser.add_argument("--expected-preset")
    parser.add_argument("--capture-preset")
    parser.add_argument("--output-wav")
    parser.add_argument("--changes", default=os.environ.get("FL_AGENT_PROBE_CHANGES", "{}"))
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()
    if args.worker is not None:
        try:
            req = json.loads((args.worker / "request.json").read_text(encoding="utf-8"))
            result = _run_native(req, args.worker)
        except Exception as exc:
            result = {"error": {"code": getattr(exc, "code", "PLUGIN_HOST_ERROR"),
                                "message": str(exc)[:512], "details": getattr(exc, "details", {})}}
        (args.worker / "result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
        (args.worker / "stage.txt").write_text("exiting_worker", encoding="ascii")
    else:
        try:
            result = probe_vst(args.plugin, query=args.query, preset=args.preset, expected_preset=args.expected_preset,
                               capture_preset=args.capture_preset, output_wav=args.output_wav,
                               changes=json.loads(args.changes), timeout=args.timeout)
        except Exception as exc:
            print(json.dumps({"code": getattr(exc, "code", "PLUGIN_HOST_ERROR"), "message": str(exc),
                              "details": getattr(exc, "details", {})}, ensure_ascii=True), file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
