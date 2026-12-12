"""Unit tests for EffectorIsCode MCP tools, discovery, auth and preset library."""

from __future__ import annotations

import http.server
import json
import os
import threading
from pathlib import Path

import pytest

from fl_agent import effector_tools, server


class _MockEffectorServer:
    def __init__(self, discovery_dir: Path, instance_id: str, label: str, token: str):
        self.discovery_dir = discovery_dir
        self.instance_id = instance_id
        self.token = token
        self.state = {
            "ok": True,
            "instance_id": instance_id,
            "label": label,
            "track_name": label,
            "effect_name": "Pastel Tone",
            "subtitle": "Starter",
            "theme": "peach",
            "visualizer": "waveform",
            "status": "running",
            "mix": 1.0,
            "bypass": False,
            "safety_faults": 0,
            "safety_clipped": False,
            "input_rms_db": -18.0,
            "output_rms_db": -16.0,
            "cmajor_code": "processor PastelTone { input stream float<2> in; output stream float<2> out; }",
            "ui_manifest": {"effect_name": "Pastel Tone", "theme": "peach", "visualizer": "waveform"},
            "params": [
                {"slot": 0, "id": "drive", "name": "Drive", "value": 4.0, "min": 0.0, "max": 24.0, "unit": "dB"}
            ],
        }
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {owner.token}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"ok":false,"error":"Unauthorized"}')
                    return False
                return True

            def _send_json(self, code: int, payload: dict):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if not self._auth():
                    return
                if self.path in ("/state", "/state?summary=1"):
                    self._send_json(200, owner.state)
                elif self.path == "/health":
                    self._send_json(200, {"ok": True, "instance_id": owner.instance_id})
                else:
                    self._send_json(404, {"ok": False})

            def do_POST(self):
                if not self._auth():
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                if self.path == "/deploy":
                    code = body.get("cmajor_code", "")
                    if "SYNTAX_ERROR" in code:
                        self._send_json(
                            422,
                            {
                                "ok": False,
                                "error": "compile failed",
                                "diagnostics": [{"line": 1, "column": 5, "message": "unexpected token"}],
                            },
                        )
                        return
                    owner.state["cmajor_code"] = code
                    if "ui_manifest" in body:
                        owner.state["ui_manifest"] = body["ui_manifest"]
                        owner.state["effect_name"] = body["ui_manifest"].get("effect_name", "Custom")
                        owner.state["theme"] = body["ui_manifest"].get("theme", "peach")
                    if "label" in body:
                        owner.state["label"] = body["label"]
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "instance_id": owner.instance_id,
                            "effect_name": owner.state["effect_name"],
                            "compile_ms": 42,
                            "params": owner.state["params"],
                        },
                    )
                elif self.path == "/params":
                    updated = {}
                    if "mix" in body:
                        owner.state["mix"] = body["mix"]
                        updated["mix"] = body["mix"]
                    if "bypass" in body:
                        owner.state["bypass"] = body["bypass"]
                        updated["bypass"] = body["bypass"]
                    unknown = []
                    for k, v in (body.get("params") or {}).items():
                        matched = False
                        for p in owner.state["params"]:
                            if p["id"].lower() == k.lower() or p["name"].lower() == k.lower():
                                p["value"] = float(v)
                                updated[p["id"]] = float(v)
                                matched = True
                        if not matched:
                            unknown.append(k)
                    self._send_json(200, {"ok": True, "updated": updated, "unknown": unknown})
                elif self.path == "/label":
                    owner.state["label"] = body["label"]
                    self._send_json(200, {"ok": True, "label": body["label"]})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        self.discovery_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "instance_id": self.instance_id,
            "pid": os.getpid(),
            "host": "127.0.0.1",
            "port": self.port,
            "token": self.token,
            "label": self.state["label"],
        }
        (self.discovery_dir / f"{self.instance_id}.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        return self

    def __exit__(self, exc_type, exc, tb):
        self.httpd.shutdown()
        self.httpd.server_close()
        (self.discovery_dir / f"{self.instance_id}.json").unlink(missing_ok=True)


def test_discovery_prunes_stale_and_lists_multiple_instances(tmp_path, monkeypatch):
    disc = tmp_path / "instances"
    disc.mkdir()
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(disc))

    # Write a stale discovery file with an impossible dead PID
    stale_file = disc / "dead-instance.json"
    stale_file.write_text(
        json.dumps({"instance_id": "dead-instance", "pid": 9999999, "port": 1, "token": "bad"}),
        encoding="utf-8",
    )

    with _MockEffectorServer(disc, "inst-bass-001", "Insert 1 · Bass", "tok-a"), \
         _MockEffectorServer(disc, "inst-vocal-002", "Insert 3 · Vocal", "tok-b"):
        listed = effector_tools.list_effector_instances()
        assert listed["count"] == 2
        ids = {item["instance_id"] for item in listed["instances"]}
        assert ids == {"inst-bass-001", "inst-vocal-002"}
        assert not stale_file.exists()


def test_deploy_params_and_preset_roundtrip(tmp_path, monkeypatch):
    disc = tmp_path / "instances"
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(disc))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))

    with _MockEffectorServer(disc, "inst-1111-aaaa", "Insert 2 · Lead", "tok-xyz"):
        # Deploy valid code using prefix resolution
        res = effector_tools.deploy_effector_code(
            instance_id="inst-1111",
            cmajor_code="processor ShimmerLead { input stream float<2> in; output stream float<2> out; }",
            ui_manifest={"effect_name": "Shimmer Lead", "theme": "lavender", "visualizer": "stereo"},
            label="Insert 2 · Shimmer",
        )
        assert res["compiled"] is True
        assert res["effect_name"] == "Shimmer Lead"

        # Deploy broken code returns structured diagnostics cleanly
        bad = effector_tools.deploy_effector_code("inst-1111", "SYNTAX_ERROR")
        assert bad["compiled"] is False
        assert bad["diagnostics"][0]["line"] == 1

        # Adjust named params + mix
        upd = effector_tools.set_effector_params(
            "Insert 2 · Shimmer",
            params={"drive": 11.5, "nonexistent": 1.0},
            mix=0.75,
        )
        assert upd["updated"]["drive"] == pytest.approx(11.5)
        assert upd["updated"]["mix"] == pytest.approx(0.75)
        assert upd["unknown"] == ["nonexistent"]

        # Save and reload preset
        saved = effector_tools.save_effector_preset("inst-1111", "My Shimmer Preset", "Soft vocal tail")
        assert saved["saved"] is True
        presets = effector_tools.list_effector_presets()
        by_slug = {p["slug"]: p for p in presets["presets"]}
        assert by_slug["my_shimmer_preset"]["source"] == "user"
        assert by_slug["warm_tape_saturator"]["source"] == "factory"

        reloaded = effector_tools.load_effector_preset("inst-1111", "My Shimmer Preset")
        assert reloaded["compiled"] is True
        assert reloaded["preset"] == "my_shimmer_preset"


def test_preset_reload_after_rename_and_no_unintended_overwrites(tmp_path, monkeypatch):
    disc = tmp_path / "instances"
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(disc))
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    with _MockEffectorServer(disc, "fx-lead", "Track 1", "tok") as fx:
        fx.state["label"] = "Original"
        # Simulate an older bundle that accepts /deploy but needs /params for mix.
        reloaded = effector_tools.load_effector_preset("Original", "warm_tape_saturator", "Renamed")
        assert fx.state["label"] == "Renamed"
        assert reloaded["mix"] == fx.state["mix"] == pytest.approx(0.9)
        saved = effector_tools.save_effector_preset("Renamed", "主唱 01")
        target = Path(saved["path"])
        assert saved["slug"] == "主唱_01" and target.parent.name == "user"
        original = target.read_bytes()
        with pytest.raises(FileExistsError):
            effector_tools.save_effector_preset("Renamed", "主唱 01", "Accidental overwrite")
        assert target.read_bytes() == original
        with pytest.raises(FileExistsError):
            effector_tools.save_effector_preset("Renamed", "warm tape saturator")
        assert effector_tools.load_effector_preset("Renamed", "主唱 01")["compiled"]


def test_invalid_preset_does_not_partially_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    folder = tmp_path / "presets/effector_is_code"
    assert effector_tools.list_effector_presets()["count"] > 0
    assert not folder.exists()
    folder.mkdir(parents=True)
    (folder / "broken.json").write_text("{")
    (folder / "invalid.json").write_text('{"cmajor_code":"example", "mix":2}')
    def reject(*args, **kwargs):
        pytest.fail("Invalid presets must be rejected before deployment")

    monkeypatch.setattr(effector_tools, "deploy_effector_code", reject)
    for slug in ("broken", "invalid"):
        with pytest.raises(ValueError):
            effector_tools.load_effector_preset("fx", slug)
    assert {p["slug"] for p in effector_tools.list_effector_presets()["invalid"]} == {"invalid", "broken"}


def test_deploy_applies_mix_in_one_request_with_current_bundle(monkeypatch):
    meta = {"port": 1234, "token": "secret", "instance_id": "fx"}
    monkeypatch.setattr(effector_tools, "_resolve_instance", lambda _: {"meta": meta})
    calls = []

    def request(host, port, token, method, path, payload, **kwargs):
        calls.append(path)
        assert payload["mix"] == 0.35
        return 200, {"ok": True, "instance_id": "fx", "mix": 0.35}

    monkeypatch.setattr(effector_tools, "_http_json", request)
    result = effector_tools.deploy_effector_code("fx", "source", mix=0.35)
    assert result["mix"] == 0.35
    assert calls == ["/deploy"]


def test_mcp_server_registers_effector_tools():
    tool_names = set(server.mcp._tool_manager._tools.keys())
    expected = {
        "list_effector_instances",
        "get_effector_instance",
        "deploy_effector_code",
        "set_effector_params",
        "list_effector_presets",
        "save_effector_preset",
        "load_effector_preset",
        "get_cmajor_dsp_guide",
    }
    assert expected.issubset(tool_names)
    assert "list_effector_instances_tool" not in tool_names
    guide = effector_tools.get_cmajor_dsp_guide()
    assert guide["language"] == "Cmajor"
    assert "peach" in guide["themes"]


def test_targeted_probe_and_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("EFFECTOR_DISCOVERY_DIR", str(tmp_path))
    for name in ("fx-a", "fx-b", "wrong", "broken", "remote"):
        meta = {"instance_id": name, "port": 1234, "token": name}
        if name == "remote":
            meta["host"] = "example.invalid"
        (tmp_path / f"{name}.json").write_text(json.dumps(meta))

    calls = []

    def request(host, port, token, method, path, **kwargs):
        calls.append((token, path))
        assert token != "remote"
        if token == "broken":
            raise json.JSONDecodeError("bad", "", 0)
        state = {"ok": True, "instance_id": "other" if token == "wrong" else token, "label": "wrong"}
        if path == "/state?summary=1":
            return 200, dict(state, param_count=3)
        return 200, dict(state, cmajor_code="source")

    monkeypatch.setattr(effector_tools, "_http_json", request)
    assert effector_tools.get_effector_instance("FX-B")["cmajor_code"] == "source"
    assert calls == [("fx-b", "/state")]
    calls.clear()
    items = effector_tools.list_effector_instances()["instances"]
    assert [(i["instance_id"], i["param_count"]) for i in items] == [("fx-a", 3), ("fx-b", 3)]
    assert all(path == "/state?summary=1" for _, path in calls)
    with pytest.raises(ValueError, match="Ambiguous"):
        effector_tools.set_effector_params("fx-", mix=0.4)
    with pytest.raises(RuntimeError, match="unavailable"):
        effector_tools.set_effector_params("wrong", mix=0.4)


@pytest.mark.parametrize("status,kwargs", [(401, {"label": "new"}), (200, {"mix": 0.3})])
def test_rejected_write_is_reported(monkeypatch, status, kwargs):
    meta = {"port": 1234, "token": "secret", "instance_id": "fx"}
    monkeypatch.setattr(effector_tools, "_resolve_instance", lambda _: {"meta": meta})
    monkeypatch.setattr(
        effector_tools, "_http_json", lambda *args: (status, {"ok": False, "error": "denied"})
    )
    with pytest.raises(RuntimeError, match="denied"):
        effector_tools.set_effector_params("fx", **kwargs)
