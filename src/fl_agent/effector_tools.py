"""MCP tools for discovering, programming and tweaking live EffectorIsCode VST3 instances."""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .projects import local

CMAJOR_STARTER_CODE = """\
processor StarterLowpass
{
    input stream float<2> in;
    output stream float<2> out;
    input event float cutoff [[ name: "Cutoff", min: 100.0, max: 12000.0, init: 500.0, unit: "Hz" ]];
    float fc = 500.0f;
    float<2> s1 = 0.0f;
    float<2> s2 = 0.0f;
    event cutoff (float v) { fc = v; }
    void main()
    {
        loop
        {
            let sampleRate = float (processor.frequency);
            let cutoffHz = min (fc, 0.45f * sampleRate);
            let alpha = 1.0f - exp (-6.2831853f * cutoffHz / sampleRate);
            s1 += (in - s1) * alpha;
            s2 += (s1 - s2) * alpha;
            out <- s2;
            advance();
        }
    }
}
"""


def discovery_dir() -> Path:
    override = os.getenv("EFFECTOR_DISCOVERY_DIR", "").strip()
    if override:
        return Path(override)
    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "EffectorIsCode" / "instances"
    return Path(tempfile.gettempdir()) / "EffectorIsCode" / "instances"


def presets_dir() -> Path:
    return local("presets/effector_is_code", existing=False)


def _preset_files() -> dict[str, tuple[Path, str]]:
    """Read bundled patches from the checkout, even with a separate music workspace."""
    bundled = Path(__file__).resolve().parents[2] / "presets/effector_is_code"
    folder = presets_dir()
    locations = [(bundled, "factory")]
    if folder != bundled:
        locations.append((folder, "workspace"))  # Presets saved by earlier versions.
    locations.append((local(folder / "user", existing=False), "user"))
    files = {}
    for directory, source in locations:
        for path in directory.glob("*.json"):
            if path.is_file() and not path.is_symlink():
                files[path.stem.lower()] = (path, source)
    return files


def _slugify(name: str) -> str:
    slug = re.sub(r"[^\w-]+", "_", name.strip().lower()).strip("_")
    if not slug:
        raise ValueError("Use a preset name containing letters or digits.")
    return slug


def _validate_mix(mix: float) -> None:
    if type(mix) not in (int, float) or not 0 <= mix <= 1:
        raise ValueError("Mix must be a number from 0 (dry) to 1 (wet).")


def _read_preset(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict) or doc.get("version", 1) != 1:
        raise ValueError("Expected an EffectorIsCode version 1 preset.")
    if not isinstance(doc.get("cmajor_code"), str) or not doc["cmajor_code"].strip():
        raise ValueError("Preset is missing Cmajor source.")
    if not isinstance(doc.get("ui_manifest", {}), dict):
        raise ValueError("Preset ui_manifest must be an object.")
    values = doc.get("param_values", {})
    if not isinstance(values, dict) or any(
        type(value) not in (float, int) or not math.isfinite(value) for value in values.values()
    ):
        raise ValueError("Preset parameters must be finite numbers.")
    if "mix" in doc:
        _validate_mix(doc["mix"])
    return doc


def _http_json(
    host: str,
    port: int,
    token: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {token}"}
        body: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
        return resp.status, data
    finally:
        conn.close()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259  # STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _probe_instance(path: Path, *, summary: bool) -> dict[str, Any] | None:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        instance_id = meta["instance_id"]
        port = meta["port"]
        token = meta["token"]
        pid = meta.get("pid")
        if (
            not isinstance(instance_id, str)
            or not instance_id
            or instance_id.lower() != path.stem.lower()
            or meta.get("host", "127.0.0.1") != "127.0.0.1"
            or type(port) is not int
            or not 0 < port <= 65535
            or not isinstance(token, str)
            or not token
        ):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        # A partially written or unrelated file is not evidence of a dead plugin.
        return None

    try:
        endpoint = "/state?summary=1" if summary else "/state"
        status, state = _http_json("127.0.0.1", port, token, "GET", endpoint, timeout=0.8)
        if (
            status == 200
            and isinstance(state, dict)
            and state.get("ok") is True
            and state.get("instance_id") == instance_id
            and isinstance(state.get("params", []), list)
        ):
            return {"meta": meta, "state": state, "path": path}
    except (OSError, ValueError, http.client.HTTPException):
        pass

    if type(pid) is int and 0 < pid <= 0x7FFFFFFF and not _pid_alive(pid):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def _scan_instances(paths: list[Path], *, summary: bool = True) -> list[dict[str, Any]]:
    def probe(path: Path) -> dict[str, Any] | None:
        return _probe_instance(path, summary=summary)

    if len(paths) <= 1:
        return [entry for path in paths if (entry := probe(path))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [entry for entry in pool.map(probe, paths) if entry is not None]


def _resolve_instance(instance_id: str, *, summary: bool = True) -> dict[str, Any]:
    needle = instance_id.strip().lower()
    if not needle:
        raise ValueError("instance_id must not be empty.")

    paths = sorted(discovery_dir().glob("*.json"))
    # Never redirect an unavailable exact ID to a different instance with that label.
    for path in paths:
        if path.stem.lower() == needle:
            entry = _probe_instance(path, summary=summary)
            if entry is None:
                raise RuntimeError(f"EffectorIsCode instance '{needle}' is unavailable.")
            return entry

    entries = _scan_instances(paths, summary=summary)
    if not entries:
        raise RuntimeError(
            "NO_LIVE_EFFECTOR_INSTANCE: No running EffectorIsCode VST3 instances found. "
            "Load EffectorIsCode.vst3 on an FL Studio mixer track first."
        )

    matches = [
        entry
        for entry in entries
        if entry["meta"]["instance_id"].lower().startswith(needle)
        or str(entry["state"].get("label", "")).lower() == needle
        or str(entry["state"].get("track_name", "")).lower() == needle
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        ids = [m["meta"]["instance_id"] for m in matches]
        raise ValueError(f"Ambiguous instance_id '{instance_id}'; matches: {ids}")

    available = [
        f"{e['meta']['instance_id']} ({e['state'].get('label', '')})" for e in entries
    ]
    raise ValueError(
        f"EffectorIsCode instance '{instance_id}' not found. Live instances: {available}"
    )


def list_effector_instances() -> dict[str, Any]:
    """List every running EffectorIsCode VST3 instance across FL Studio mixer tracks."""
    entries = _scan_instances(sorted(discovery_dir().glob("*.json")))
    items = []
    for entry in entries:
        st = entry["state"]
        items.append(
            {
                "instance_id": st["instance_id"],
                "label": st.get("label", ""),
                "track_name": st.get("track_name", ""),
                "effect_name": st.get("effect_name", ""),
                "theme": st.get("theme", "peach"),
                "visualizer": st.get("visualizer", "waveform"),
                "status": st.get("status", "running"),
                "mix": st.get("mix", 1.0),
                "bypass": st.get("bypass", False),
                "param_count": st.get("param_count", len(st.get("params", []))),
                "input_rms_db": st.get("input_rms_db", -90.0),
                "output_rms_db": st.get("output_rms_db", -90.0),
                "safety_faults": st.get("safety_faults", 0),
                "ipc_port": entry["meta"]["port"],
            }
        )
    return {
        "count": len(items),
        "discovery_dir": str(discovery_dir()),
        "instances": items,
    }


def get_effector_instance(instance_id: str) -> dict[str, Any]:
    """Return full state, active Cmajor source code, UI manifest, and parameters for one instance."""
    entry = _resolve_instance(instance_id, summary=False)
    state = dict(entry["state"])
    state.pop("ok", None)
    return state


def deploy_effector_code(
    instance_id: str,
    cmajor_code: str,
    ui_manifest: dict[str, Any] | None = None,
    label: str | None = None,
    param_values: dict[str, float] | None = None,
    mix: float | None = None,
) -> dict[str, Any]:
    """Compile trusted Cmajor code and crossfade on success. Check compiled and diagnostics."""
    if mix is not None:
        _validate_mix(mix)
    entry = _resolve_instance(instance_id)
    meta = entry["meta"]
    payload: dict[str, Any] = {"cmajor_code": cmajor_code}
    if ui_manifest is not None:
        payload["ui_manifest"] = ui_manifest
    if label is not None:
        payload["label"] = label
    if param_values is not None:
        payload["param_values"] = param_values
    if mix is not None:
        payload["mix"] = mix

    status, data = _http_json(
        str(meta.get("host") or "127.0.0.1"),
        int(meta["port"]),
        str(meta["token"]),
        "POST",
        "/deploy",
        payload=payload,
        timeout=15.0,
    )

    if not isinstance(data, dict) or data.get("instance_id", meta["instance_id"]) != meta["instance_id"]:
        raise RuntimeError("Unexpected EffectorIsCode deployment reply.")
    if status == 200 and data.get("ok") is True:
        result = {
            "compiled": True,
            "instance_id": data.get("instance_id", meta["instance_id"]),
            "effect_name": data.get("effect_name", ""),
            "compile_ms": data.get("compile_ms", 0),
            "params": data.get("params", []),
        }
        if mix is not None:
            if "mix" in data:
                result["mix"] = data["mix"]
            else:
                # Older plugins need a second request. The original label may have changed.
                reply = _update_instance(meta, {"mix": mix})
                result["mix"] = reply["updated"]["mix"]
        return result

    # Return structured compiler diagnostics without crashing the MCP call so the Agent can self-fix
    return {
        "compiled": False,
        "instance_id": meta["instance_id"],
        "error": data.get("error", f"Compile failed (HTTP {status})"),
        "diagnostics": data.get("diagnostics", []),
    }


def set_effector_params(
    instance_id: str,
    params: dict[str, float] | None = None,
    mix: float | None = None,
    bypass: bool | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """Set parameters in their displayed units, mix (0 dry to 1 wet), bypass or label."""
    payload: dict[str, Any] = {}
    if params is not None:
        payload["params"] = params
    if mix is not None:
        _validate_mix(mix)
        payload["mix"] = float(mix)
    if bypass is not None:
        payload["bypass"] = bool(bypass)
    return _update_instance(_resolve_instance(instance_id)["meta"], payload, label)


def _update_instance(meta: dict, payload: dict, label: str | None = None) -> dict[str, Any]:
    host = str(meta.get("host") or "127.0.0.1")
    port = int(meta["port"])
    token = str(meta["token"])

    result: dict[str, Any] = {"instance_id": meta["instance_id"]}

    def post(endpoint: str, body: dict[str, Any]) -> dict[str, Any]:
        status, data = _http_json(host, port, token, "POST", endpoint, body)
        if status != 200 or not isinstance(data, dict) or data.get("ok") is not True:
            reason = data.get("error", "Rejected") if isinstance(data, dict) else "Invalid response"
            raise RuntimeError(f"EffectorIsCode {endpoint} failed (HTTP {status}): {reason}")
        return data

    if label is not None:
        ldata = post("/label", {"label": label})
        result["label"] = ldata.get("label", label)

    if payload:
        pdata = post("/params", payload)
        result["updated"] = pdata.get("updated", {})
        result["unknown"] = pdata.get("unknown", [])

    return result


def list_effector_presets() -> dict[str, Any]:
    """List factory and personal patches by slug, including any invalid files."""
    items = []
    invalid = []
    for slug, (path, source) in sorted(_preset_files().items()):
        try:
            doc = _read_preset(path)
            items.append(
                {
                    "slug": slug,
                    "source": source,
                    "name": doc.get("name", path.stem),
                    "description": doc.get("description", ""),
                    "effect_name": doc.get("ui_manifest", {}).get("effect_name", ""),
                    "theme": doc.get("ui_manifest", {}).get("theme", "peach"),
                    "path": str(path),
                }
            )
        except (OSError, ValueError, OverflowError) as exc:
            invalid.append({"slug": slug, "error": str(exc)})
    return {"count": len(items), "presets_dir": str(presets_dir()), "presets": items, "invalid": invalid}


def save_effector_preset(
    instance_id: str,
    name: str,
    description: str = "",
) -> dict[str, Any]:
    """Save the active patch as a new personal preset. Choose a unique name to avoid overwrites."""
    slug = _slugify(name)
    if slug in _preset_files():
        raise FileExistsError(f"Preset '{slug}' already exists. Choose a different name.")
    target = local(presets_dir() / "user" / f"{slug}.json", existing=False)
    state = get_effector_instance(instance_id)
    param_values = {p["id"]: p["value"] for p in state.get("params", [])}
    doc = {
        "version": 1,
        "name": name.strip(),
        "slug": slug,
        "description": description.strip(),
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "cmajor_code": state.get("cmajor_code", ""),
        "ui_manifest": state.get("ui_manifest", {}),
        "mix": state.get("mix", 1.0),
        "param_values": param_values,
    }
    content = json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(content + "\n")
    return {"saved": True, "slug": slug, "path": str(target)}


def load_effector_preset(
    instance_id: str,
    name: str,
    label: str | None = None,
) -> dict[str, Any]:
    """Deploy a trusted factory or personal preset using the slug from list_effector_presets."""
    slug, doc = read_preset(name)
    deployed = deploy_preset(instance_id, doc, label)
    deployed["preset"] = slug
    return deployed


def read_preset(name: str) -> tuple[str, dict]:
    slug = _slugify(name)
    found = _preset_files().get(slug)
    if found is None:
        raise FileNotFoundError(f"Preset '{name}' not found. Check list_effector_presets.")
    return slug, _read_preset(found[0])


def deploy_preset(instance_id: str, doc: dict, label: str | None = None) -> dict:
    return deploy_effector_code(
        instance_id=instance_id,
        cmajor_code=doc["cmajor_code"],
        ui_manifest={"groups": {}, "xy_pads": [], **doc.get("ui_manifest", {})},
        label=label,
        param_values=doc.get("param_values"),
        mix=doc.get("mix"),
    )


def get_cmajor_dsp_guide() -> dict[str, Any]:
    """Return a runnable Cmajor stereo starter and the plugin control limits."""
    return {
        "language": "Cmajor",
        "themes": ["peach", "mint", "sky", "lavender", "butter", "rose"],
        "visualizers": ["waveform", "spectrum", "dynamics", "stereo"],
        "max_params": 16,
        "cmajor_code": CMAJOR_STARTER_CODE,
        "guide": f"Deploy this stereo starter with deploy_effector_code.\n\n```cmajor\n{CMAJOR_STARTER_CODE}```\n",
    }


def register(tool):
    from .effector_preview import audition_effector_preset

    tool(name="audition_effector_preset")(audition_effector_preset)
    tool(name="list_effector_instances")(list_effector_instances)
    tool(name="get_effector_instance")(get_effector_instance)
    tool(name="deploy_effector_code")(deploy_effector_code)
    tool(name="set_effector_params")(set_effector_params)
    tool(name="list_effector_presets")(list_effector_presets)
    tool(name="save_effector_preset")(save_effector_preset)
    tool(name="load_effector_preset")(load_effector_preset)
    tool(name="get_cmajor_dsp_guide")(get_cmajor_dsp_guide)
