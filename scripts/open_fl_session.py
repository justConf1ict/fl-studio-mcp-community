"""Open a project on the Windows desktop. -CheckOnly never starts apps or sends MIDI."""

import argparse
import ctypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

import rtmidi
import win32con
import win32gui
import win32process
import win32ts

from fl_agent.cli import diagnose
from fl_agent.diagnostics import _settings

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = Path(os.getenv("FL_AGENT_WORKSPACE") or ROOT).resolve()
FL = Path(os.getenv("FL_STUDIO_EXE") or Path(os.environ["ProgramFiles"]) / "Image-Line/FL Studio 2026/FL64.exe")
LOOP = Path(os.environ["ProgramFiles(x86)"]) / "Tobias Erichsen/loopMIDI/loopMIDI.exe"
PORTS = ("FL Agent Commands", "FL Agent Replies")
CONFIGURED = (os.getenv("FL_AGENT_MIDI_OUT", PORTS[0]), os.getenv("FL_AGENT_MIDI_IN", PORTS[1]))


def running(*names):
    session = win32ts.ProcessIdToSessionId(os.getpid())
    return {pid for sid, pid, name, _ in win32ts.WTSEnumerateProcesses()
            if sid == session and name and name.lower() in names}


def fl_sessions():
    return running("fl64.exe", "fl64 (scaled).exe", "fl.exe", "fl (scaled).exe")


def sync_scripts(write):
    folder = _settings()
    mailbox = WORKSPACE / "runs/piano"
    files = {
        "Hardware/FLAgent/device_FLAgent.py": (ROOT / "controller/FLAgent/device_FLAgent.py").read_bytes(),
        "Hardware/FLAgent/fl_agent_mixer.py": (ROOT / "controller/FLAgent/fl_agent_mixer.py").read_bytes(),
        "Hardware/FLAgent/fl_agent_protocol.py": (ROOT / "src/fl_agent/protocol.py").read_bytes(),
        "Piano roll scripts/Agent Score.pyscript": (ROOT / "piano_roll/Agent Score.pyscript").read_bytes(),
        "Piano roll scripts/piano-mailbox.txt": str(mailbox).encode("utf-8"),
    }
    if write:
        mailbox.mkdir(parents=True, exist_ok=True)
    for filename, data in files.items():
        target = folder / filename
        if target.is_file() and target.read_bytes() == data:
            continue
        if not write or fl_sessions():
            print("Pending update:", target)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            backup = target.with_name(f"{target.name}.{uuid.uuid4().hex}.bak")
            shutil.copy2(target, backup)
            print("Backup:", backup)
        target.write_bytes(data)
        print("Updated:", target)


def missing():
    ports = (rtmidi.MidiOut().get_ports(), rtmidi.MidiIn().get_ports())
    return [p for p, names in zip(CONFIGURED, ports)
            if not any(name == p or re.sub(r" \d+$", "", name) == p for name in names)]


def add_port(pid, name):
    # Use only the matching loopMIDI Setup controls. No global clicks or keys.
    from pywinauto import Desktop

    window, = Desktop(backend="win32").windows(
        process=pid, class_name="TloopMIDIForm", visible_only=False
    )
    if not window.is_visible():
        win32gui.ShowWindow(window.handle, win32con.SW_SHOWNOACTIVATE)
    plus, = [b for b in window.descendants(class_name="TButton")
             if b.window_text() == "+" and b.is_visible()]
    group = plus.parent()
    if group.class_name() != "TGroupBox" or not window.is_enabled():
        raise RuntimeError("Open loopMIDI's Setup tab.")
    edit, = [e for e in group.children(class_name="TEdit") if e.is_visible() and e.is_enabled()]
    text = ctypes.create_unicode_buffer(name)
    edit.send_message_timeout(win32con.WM_SETTEXT, 0, ctypes.addressof(text), timeout=2)
    if edit.window_text() != name or not plus.is_enabled():
        raise RuntimeError("loopMIDI did not enable the Add Port button.")
    if name in missing():
        plus.send_message_timeout(win32con.BM_CLICK, timeout=2)
    for _ in range(16):
        time.sleep(.25)
        if name not in missing():
            print("Found MIDI port:", name)
            return
    raise RuntimeError(f"Port '{name}' did not appear. Check loopMIDI Setup.")


def setup_ports():
    if CONFIGURED != PORTS:
        print("Custom MIDI names configured. Leaving loopMIDI unchanged:", CONFIGURED)
        return
    if not missing():
        return
    if not running("loopmidi.exe"):
        subprocess.Popen([str(LOOP)], cwd=LOOP.parent)
    # Allow the app to restore its saved ports before considering any additions.
    for _ in range(20):
        time.sleep(.25)
        if not missing():
            return
    pid, = running("loopmidi.exe")
    for name in missing():
        add_port(pid, name)


def project_window(pids, project):
    titles = []

    def collect(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd)
                and win32gui.GetClassName(hwnd) == "TFruityLoopsMainForm"
                and win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
            titles.append(win32gui.GetWindowText(hwnd))

    win32gui.EnumWindows(collect, None)
    return next((t for t in titles if t.lower().split(" - fl studio")[0]
                 in (project.name.lower(), project.stem.lower())), None)


def open_project(project):
    title = project_window(fl_sessions(), project)
    if title:
        return title
    proc = subprocess.Popen([str(FL), str(project)], cwd=FL.parent)
    for _ in range(120):
        time.sleep(.25)
        title = project_window({proc.pid}, project)
        if title or proc.poll() is not None:
            return title
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-Project", type=Path, help="Path to the FLP copy to open")
    parser.add_argument("-CheckOnly", action="store_true")
    args = parser.parse_args()
    if not args.Project and not args.CheckOnly:
        parser.error("Supply -Project <file.flp> or use -CheckOnly.")
    project = (WORKSPACE / args.Project).resolve() if args.Project else None
    os.environ["FL_AGENT_WORKSPACE"] = str(WORKSPACE)
    os.environ["FL_STUDIO_EXE"] = str(FL)
    if project:
        print("Project:", project, flush=True)
    if args.CheckOnly:
        if project:
            print("Project exists:", project.is_file())
        print("FL Studio:", FL.is_file(), "loopMIDI:", LOOP.is_file())
        print("FL processes:", sorted(fl_sessions()), "Missing ports:", missing())
        sync_scripts(False)
        return 0
    with project.open("rb") as fh:
        if project.suffix.lower() != ".flp" or fh.read(4) != b"FLhd":
            raise ValueError("Choose a valid FL Studio project.")
    if not FL.is_file():
        raise FileNotFoundError(FL)
    if fl_sessions():
        print("Existing FL Studio session detected. Skipping script updates.")
    else:
        try:
            sync_scripts(True)
        except OSError as exc:
            print("Could not finish syncing controller scripts:", exc)
    try:
        setup_ports()
    except Exception as exc:
        print("Port setup incomplete:", exc)
        print("In loopMIDI Setup, check these ports:", ", ".join(PORTS))
    title = open_project(project)
    print("Window:", title or "Project window unconfirmed. Check FL startup dialogs.", flush=True)
    report = diagnose()
    print("FL Agent ready:", report["live"])
    for tip in report["recommendations"]:
        print(tip)
    if not report["live"]:
        pair = report["expected_ports"]
        print(f"FL Studio > Options > MIDI settings (F10): enable input {pair['out']} "
              f"with controller FL Studio Agent and output {pair['in']} on the same port "
              "number. Leave reverse directions off. Then run scripts/Diagnose.ps1.")
    elif len(fl_sessions()) > 1:
        print("Multiple FL sessions detected. Confirm the active project before sending edits.")
        return 2
    return 0 if title and report["live"] else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        sys.exit(f"FL session setup failed: {error}")
