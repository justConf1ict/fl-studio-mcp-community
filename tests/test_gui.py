from types import SimpleNamespace
import sys

import pytest

from fl_agent import gui


def test_scan_plugin_database_is_file_evidence(tmp_path, monkeypatch):
    db = tmp_path / "Plugin database/Installed"
    folder = db / "Generators/VST3"
    folder.mkdir(parents=True)
    (folder / "LABS.fst").write_bytes(b"catalog entry")
    (folder / "Serum.fst").write_bytes(b"catalog entry")
    (folder / "unscanned.dll").write_bytes(b"plugin")
    monkeypatch.setenv("FL_AGENT_PLUGIN_DB", str(db))
    rows = gui.list_installed_plugins("labs")
    assert rows["total"] == 1 and not rows["load_verified"]
    assert rows["items"] == [{"name": "LABS", "kind": "instrument", "format": "VST3",
                              "database_entry": str(folder / "LABS.fst")}]
    assert gui.list_installed_plugins("", 0, 1)["next_offset"] == 1


def test_copy_receipt_required(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    source = tmp_path / "song.flp"
    source.write_bytes(b"FLhdtest")
    result = gui.prepare_gui_copy(str(source))
    copy = gui._work_copy(result["copy"])
    assert copy.read_bytes() == source.read_bytes() and copy.parent == source.parent
    with pytest.raises(gui.GuiError) as err:
        gui._work_copy(str(source))
    assert err.value.code == "COPY_REQUIRED"


class SelectionControl:
    element_info = SimpleNamespace(control_type="ListItem", name="Soft Piano", automation_id="patch42")
    def __init__(self):
        self.iface_selection_item = self
        self.CurrentIsSelected = False
        self.calls = 0

    def Select(self):
        self.CurrentIsSelected = True
        self.calls += 1

    def is_visible(self):
        return True

    def is_enabled(self):
        return True


@pytest.fixture
def ui(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setitem(sys.modules, "pythoncom", SimpleNamespace(COINIT_MULTITHREADED=0,
                        CoInitializeEx=lambda mode: None, CoUninitialize=lambda: None))
    source = tmp_path / "project.flp"
    source.write_bytes(b"FLhdtest")
    project = gui.prepare_gui_copy(str(source))["copy"]
    control = SelectionControl()
    window = {"hwnd": 99, "pid": 1, "title": "FL Studio fixture", "executable": "FL64.exe"}
    fg = SimpleNamespace(identity=window, active=lambda: None, assert_copy=lambda _: None,
                         elements=lambda _: iter([control]))
    monkeypatch.setattr(gui, "_foreground", lambda: fg)
    return project, window, gui._selector(control), control, fg


def test_ui_preview_and_readback(ui):
    project, window, selector, control, _ = ui
    assert gui.set_gui_control(project, window, selector, False, True)["status"] == "preview"
    assert control.calls == 0
    assert gui.set_gui_control(project, window, selector, False, True, False)["observed"] is True
    assert control.calls == 1
    with pytest.raises(gui.GuiError) as err:
        gui.set_gui_control(project, window, selector, False, True, False)
    assert err.value.code == "GUI_STATE_CHANGED"
    assert control.calls == 1


def test_ui_ambiguous_and_wrong_foreground(ui):
    project, window, selector, control, fg = ui
    fg.elements = lambda _: iter([control, control])
    with pytest.raises(gui.GuiError) as err:
        gui.set_gui_control(project, window, selector, False, True, False)
    assert err.value.code == "GUI_TARGET_UNVERIFIED" and control.calls == 0
    with pytest.raises(gui.GuiError) as err:
        gui.set_gui_control(project, dict(window, pid=2), selector, False, True, False)
    assert err.value.code == "FOCUS_CHANGED" and control.calls == 0


def test_native_title_must_identify_exact_working_copy(tmp_path):
    from pathlib import Path
    fg = gui._Foreground.__new__(gui._Foreground)
    fg.owner_chain = [199]
    fg.gui = SimpleNamespace(GetWindowText=lambda _: "LABS - FL Studio 2026")
    path = Path("AgentCopy-999.flp")
    with pytest.raises(gui.GuiError):
        fg.assert_copy(path)
    fg.gui.GetWindowText = lambda _: "Other-AgentCopy-999.flp - FL Studio 2026"
    with pytest.raises(gui.GuiError):
        fg.assert_copy(path)
    fg.gui.GetWindowText = lambda _: "AgentCopy-999.flp - FL Studio 2026"
    fg.assert_copy(path)
