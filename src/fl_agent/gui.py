"""Windows accessibility controls, scoped to an identifiable working FLP copy."""

from __future__ import annotations

from collections import deque
from functools import wraps
import json
import math
import os
from pathlib import Path
import re
import time
import uuid

from .projects import local, new_copy


class GuiError(Exception):
    def __init__(self, code: str, message: str, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _database_root() -> Path:
    override = os.getenv("FL_AGENT_PLUGIN_DB")
    if override:
        path = Path(override)
    else:
        documents = Path.home() / "Documents"
        if os.name == "nt":
            from ctypes import create_unicode_buffer, windll
            buf = create_unicode_buffer(1024)
            if windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:
                documents = Path(buf.value)
        path = documents / "Image-Line/FL Studio/Presets/Plugin database/Installed"
    if path.name.casefold() != "installed" or not path.is_dir():
        raise GuiError("PLUGIN_DATABASE_UNAVAILABLE", "Set FL_AGENT_PLUGIN_DB to FL Studio's Installed directory",
                       {"path": str(path)})
    return path.resolve(strict=True)


def list_installed_plugins(query: str = "", offset: int = 0, limit: int = 100) -> dict:
    """Discover FL's scan records. Individual plugin and library availability requires the host."""
    if not isinstance(query, str) or len(query) > 256 or type(offset) is not int or offset < 0:
        raise GuiError("INVALID_ARGUMENT", "Invalid query or offset")
    if type(limit) is not int or not 1 <= limit <= 256:
        raise GuiError("INVALID_ARGUMENT", "limit must be 1..256")
    root = _database_root()
    entries = []
    for folder_name, kind in (("Effects", "effect"), ("Generators", "instrument")):
        base = root / folder_name
        for entry in base.rglob("*.fst"):
            if not entry.is_file() or not entry.resolve().is_relative_to(root) or query.casefold() not in entry.stem.casefold():
                continue
            parts = entry.relative_to(base).parts
            entries.append({"name": entry.stem, "kind": kind, "format": parts[0] if len(parts) > 1 else None,
                            "database_entry": str(entry)})
    entries.sort(key=lambda x: (x["name"].casefold(), x["kind"], x["database_entry"]))
    end = offset + limit
    return {"source": "fl_plugin_database", "database": str(root), "items": entries[offset:end],
            "total": len(entries), "next_offset": end if end < len(entries) else None,
            "load_verified": False}


def _receipt_path(copy: Path):
    return local(Path("runs") / "gui-copies" / (copy.stem + ".json"), existing=False)


def prepare_gui_copy(project: str) -> dict:
    """Create an identifiable GUI work copy beside the source to preserve relative asset paths."""
    source = local(project)
    with source.open("rb") as stream:
        if stream.read(4) != b"FLhd":
            raise GuiError("INVALID_PROJECT", "Expected an FLP project")
    dest = source.with_name(f"AgentCopy-{uuid.uuid4().hex}.flp")
    receipt = new_copy(source, dest)
    marker = _receipt_path(dest)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("x", encoding="utf-8") as out:
            json.dump(receipt, out, ensure_ascii=False)
    except Exception:
        dest.unlink()
        raise
    return receipt


def _work_copy(project: str) -> Path:
    path = local(project)
    if not re.fullmatch(r"AgentCopy-[a-f0-9]{32}\.flp", path.name):
        raise GuiError("COPY_REQUIRED", "Use prepare_gui_copy and open its unique FLP in FL Studio")
    marker = _receipt_path(path)
    if not marker.is_file():
        raise GuiError("COPY_REQUIRED", "No working-copy receipt")
    record = json.loads(marker.read_text(encoding="utf-8"))
    if str(path) != record.get("copy") or record.get("source") == str(path):
        raise GuiError("COPY_REQUIRED", "Working-copy receipt does not match the FLP")
    return path


class _Foreground:
    def __init__(self):
        if os.name != "nt":
            raise GuiError("WINDOWS_REQUIRED", "Windows UI Automation is required")
        try:
            import win32api
            import win32gui
            import win32process
            from pywinauto import Desktop
        except (ImportError, OSError) as exc:
            raise GuiError("UIA_UNAVAILABLE", str(exc)) from exc

        self.gui = win32gui
        self.hwnd = win32gui.GetForegroundWindow()
        if not self.hwnd:
            raise GuiError("HOST_NOT_FOREGROUND", "No foreground window")
        _, self.pid = win32process.GetWindowThreadProcessId(self.hwnd)
        handle = win32api.OpenProcess(0x1000, False, self.pid)
        try:
            from ctypes import byref, c_uint32, c_void_p, create_unicode_buffer, windll
            buffer = create_unicode_buffer(32768)
            capacity = c_uint32(len(buffer))
            if not windll.kernel32.QueryFullProcessImageNameW(c_void_p(int(handle)), 0, buffer, byref(capacity)):
                raise GuiError("WINDOW_IDENTITY_UNAVAILABLE", "Unable to read foreground executable path")
            exe = Path(buffer.value).resolve(strict=True)
        finally:
            handle.Close()
        configured = os.getenv("FL_STUDIO_EXE")
        vendor_root = Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Image-Line"
        allowed_location = exe == Path(configured).resolve() if configured else exe.is_relative_to(vendor_root)
        if exe.name.casefold() not in {"fl64.exe", "fl.exe"} or not allowed_location:
            raise GuiError("HOST_NOT_FOREGROUND", "Foreground executable is outside the configured FL Studio installation")
        if win32gui.GetClassName(self.hwnd) == "#32770" or not win32gui.IsWindowEnabled(self.hwnd):
            raise GuiError("MODAL_WINDOW", "FL Studio has a dialog or disabled foreground window")
        self.owner_chain = []
        cursor = self.hwnd
        while cursor and cursor not in self.owner_chain:
            if win32process.GetWindowThreadProcessId(cursor)[1] != self.pid:
                raise GuiError("WINDOW_IDENTITY_UNAVAILABLE", "Foreign dialog or owner")
            if not win32gui.IsWindowEnabled(cursor):
                raise GuiError("MODAL_WINDOW", "FL Studio's owner window is disabled")
            self.owner_chain.append(cursor)
            cursor = win32gui.GetWindow(cursor, 4)  # GW_OWNER
        self.window = Desktop(backend="uia").window(handle=self.hwnd).wrapper_object()
        self.identity = {"pid": self.pid, "hwnd": int(self.hwnd), "title": win32gui.GetWindowText(self.hwnd),
                         "executable": str(exe)}

    def assert_copy(self, path: Path):
        # Match the complete unique basename in FL's native title or owner title.
        # A matching accessible browser item says nothing about the active project.
        token = re.compile(r"(?<![\w-])" + re.escape(path.stem) + r"(?:\.flp)?(?=$|[\s*|–—])", re.I)
        if not any(token.search(self.gui.GetWindowText(hwnd)) for hwnd in self.owner_chain):
            raise GuiError("ACTIVE_PROJECT_UNVERIFIED", "FL's window title does not identify the prepared copy")

    def active(self):
        if self.gui.GetForegroundWindow() != self.hwnd or not self.gui.IsWindowEnabled(self.hwnd):
            raise GuiError("FOCUS_CHANGED", "Foreground window changed before verification")

    def elements(self, budget):
        pending = deque(self.window.children())
        count = 0
        while pending and count < budget:
            node = pending.popleft()
            count += 1
            if node.element_info.process_id != self.pid:
                continue
            yield node
            pending.extend(node.children())
        if pending and budget == 2048:
            raise GuiError("UI_TREE_TOO_LARGE", "Unable to establish a unique target in this window")


def _selector(node):
    info = node.element_info
    return {"role": info.control_type, "name": info.name, "automation_id": info.automation_id}


_SELECT = {"ListItem", "TreeItem", "RadioButton", "TabItem"}


def _value(node, role):
    if role in _SELECT:
        return bool(node.iface_selection_item.CurrentIsSelected)
    if role == "CheckBox":
        return int(node.iface_toggle.CurrentToggleState)
    if role == "Slider":
        return float(node.iface_range_value.CurrentValue)
    raise GuiError("UIA_PATTERN_UNSUPPORTED", "Supported roles are selection items, CheckBox and Slider")


def _foreground():
    try:
        return _Foreground()
    except GuiError:
        raise
    except Exception as exc:
        raise GuiError("WINDOW_IDENTITY_UNAVAILABLE", str(exc)) from exc


def _uia_thread(fn):
    """Initialize COM on the actual MCP worker thread for the duration of this call."""
    @wraps(fn)
    def run(*args, **kwargs):
        if os.name != "nt":
            return fn(*args, **kwargs)
        try:
            import pythoncom
        except ImportError as exc:
            raise GuiError("UIA_UNAVAILABLE", "Install Windows UI Automation dependencies") from exc
        initialized = False
        try:
            try:
                pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
                initialized = True
            except pythoncom.com_error as exc:
                if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE means COM is already initialized.
                    raise
            return fn(*args, **kwargs)
        finally:
            if initialized:
                pythoncom.CoUninitialize()
    return run


@_uia_thread
def inspect_gui(project_copy: str | None = None, limit: int = 100) -> dict:
    if type(limit) is not int or not 1 <= limit <= 256:
        raise GuiError("INVALID_ARGUMENT", "limit must be 1..256")
    fg = _foreground()
    if project_copy is not None:
        fg.assert_copy(_work_copy(project_copy))
    rows = []
    try:
        for node in fg.elements(limit):
            row = _selector(node)
            if row["role"] in _SELECT | {"CheckBox", "Slider"}:
                try:
                    row["value"] = _value(node, row["role"])
                except Exception:
                    row["value"] = None
            rows.append(row)
        fg.active()
    except GuiError:
        raise
    except Exception as exc:
        raise GuiError("UIA_TREE_UNAVAILABLE", str(exc)) from exc
    return {"source": "windows_uia", "window": fg.identity, "elements": rows, "scanned_at_most": limit,
            "project_copy": project_copy}


def _control(fg, selector):
    matches = [node for node in fg.elements(2048) if _selector(node) == selector]
    if len(matches) != 1 or not matches[0].is_enabled() or not matches[0].is_visible():
        raise GuiError("GUI_TARGET_UNVERIFIED", "Need exactly one visible, enabled matching control",
                       {"matches": len(matches)})
    return matches[0]


@_uia_thread
def set_gui_control(project_copy: str, expected_window: dict, selector: dict, before, after,
                    dry_run: bool = True) -> dict:
    if type(dry_run) is not bool:
        raise GuiError("INVALID_ARGUMENT", "dry_run must be a boolean")
    path = _work_copy(project_copy)
    if not isinstance(selector, dict) or set(selector) != {"role", "name", "automation_id"}:
        raise GuiError("INVALID_ARGUMENT", "Use an exact selector from inspect_gui")
    if not all(isinstance(s, str) for s in selector.values()) or not (selector["name"] or selector["automation_id"]):
        raise GuiError("INVALID_ARGUMENT", "The target needs a name or automation ID")
    role = selector["role"]
    if role in _SELECT:
        if type(before) is not bool or after is not True:
            raise GuiError("INVALID_ARGUMENT", "Use a boolean prior selection and true to select")
    elif role == "CheckBox":
        if type(before) not in (int, bool) or before not in (0, 1) or type(after) not in (int, bool) or after not in (0, 1):
            raise GuiError("INVALID_ARGUMENT", "Expected a two-state checkbox")
    elif role == "Slider":
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (before, after)):
            raise GuiError("INVALID_ARGUMENT", "Expected finite slider values")
    else:
        raise GuiError("UIA_PATTERN_UNSUPPORTED", "Control lacks a supported semantic setter")
    attempted = False
    def frame():
        current = _foreground()
        current.assert_copy(path)
        if current.identity != expected_window:
            raise GuiError("FOCUS_CHANGED", "Foreground window differs from inspected window")
        return current
    try:
        fg = frame()
        target = _control(fg, selector)
        observed = _value(target, role)
        if observed != before:
            raise GuiError("GUI_STATE_CHANGED", "Control no longer has expected value", {"observed": observed})
        if role == "Slider":
            range_control = target.iface_range_value
            if range_control.CurrentIsReadOnly or not range_control.CurrentMinimum <= after <= range_control.CurrentMaximum:
                raise GuiError("INVALID_ARGUMENT", "Value outside writable host slider range")
        receipt = {"window": fg.identity, "selector": selector, "before": observed, "requested": after,
                   "source": "windows_uia", "dry_run": dry_run}
        fg.active()
        if dry_run:
            return dict(receipt, status="preview")
        if observed != after:
            attempted = True
            if role in _SELECT:
                target.iface_selection_item.Select()
            elif role == "CheckBox":
                target.iface_toggle.Toggle()
            else:
                range_control.SetValue(float(after))
        deadline = time.monotonic() + 1.0
        while True:
            fresh = frame()
            actual = _value(_control(fresh, selector), role)
            fresh.active()
            if actual == after:
                return dict(receipt, observed=actual, status="verified_ui_state")
            if time.monotonic() >= deadline:
                raise GuiError("GUI_READBACK_FAILED", "UI state did not reach the requested value",
                               {"observed": actual})
            time.sleep(0.05)
    except GuiError as exc:
        exc.details["action_attempted"] = attempted
        raise
    except Exception as exc:
        raise GuiError("UIA_PATTERN_UNAVAILABLE", str(exc), {"action_attempted": attempted}) from exc
