"""Plugin discovery, real host selection and saved native wrapper snapshots."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from . import gui
from .projects import local


def preset_path(value):
    requested = Path(value)
    if not requested.is_absolute():
        return local(value)
    path = requested.resolve(strict=True)
    if path.suffix.lower() != ".fst":
        raise ValueError("Expected an FL Studio .fst preset")
    roots = [r for r in os.getenv("FL_AGENT_PRESET_ROOTS", "").split(os.pathsep) if r]
    try:
        roots.append(gui._database_root())
    except gui.GuiError:
        pass
    if any(path.is_relative_to(Path(root).resolve(strict=True)) for root in roots):
        return path
    return local(path)


def register(tool):
    @tool
    def list_installed_plugins(query: str = "", offset: int = 0, limit: int = 50):
        """Search the FL Plugin Database for native instruments, effects and scanned third-party VSTs."""
        return gui.list_installed_plugins(query, offset, limit)

    @tool
    def list_vendor_presets(
        plugin: Literal["LABS", "Serum", "Serum 2"],
        query: str = "",
        limit: int = 50,
        offset: int = 0,
    ):
        """Find vendor library entries such as LABS Soft Piano. Results are disk inventory with paths."""
        from . import presets

        return presets.list_vendor_presets(plugin, query, limit, offset)

    @tool
    def inspect_wrapper_preset(preset: str):
        """Identify a wrapped instrument or effect and saved private state in an FL Studio .fst file."""
        from . import presets

        return presets.inspect_wrapper_preset(str(preset_path(preset)))

    @tool
    def load_instrument(
        project: str,
        preset: str,
        destination: str,
        channel: int = 6,
        dry_run: bool = True,
        require_program: bool = False,
    ):
        """Load a scanned VST instrument or complete wrapper preset into a new generated FLP copy."""
        from . import presets

        return presets.apply_wrapper_preset(
            str(local(project)),
            str(preset_path(preset)),
            str(local(destination, existing=False)),
            channel,
            dry_run,
            require_program,
        )

    @tool
    def prepare_gui_copy(project: str):
        """Create a uniquely named project copy that the GUI controller can recognize."""
        return gui.prepare_gui_copy(str(local(project)))

    @tool
    def inspect_gui(project_copy: str | None = None, limit: int = 100):
        """Inspect the foreground FL window and its accessible semantic controls."""
        return gui.inspect_gui(
            str(local(project_copy)) if project_copy else None, limit
        )

    @tool
    def set_gui_control(
        project_copy: str,
        expected_window: dict,
        selector: dict,
        before: bool | int | float,
        after: bool | int | float,
        dry_run: bool = True,
    ):
        """Change one observed UIA control with focus, project, previous-value and readback checks."""
        return gui.set_gui_control(
            str(local(project_copy)), expected_window, selector, before, after, dry_run
        )

    @tool
    def select_plugin_preset(
        project_copy: str,
        expected_window: dict,
        plugin: str,
        preset_name: str,
        selector: dict,
        previously_selected: bool = False,
        dry_run: bool = True,
    ):
        """Select an exact exposed preset row in a named plugin window; receipt describes UI selection."""
        if (
            not plugin.strip()
            or plugin.casefold() not in expected_window.get("title", "").casefold()
        ):
            raise ValueError(
                "Foreground window title must identify the observed plugin"
            )
        if (
            selector.get("role") not in {"ListItem", "TreeItem", "RadioButton"}
            or selector.get("name") != preset_name
        ):
            raise ValueError("Need an exact preset row from inspect_gui")
        return gui.set_gui_control(
            str(local(project_copy)),
            expected_window,
            selector,
            previously_selected,
            True,
            dry_run,
        )

    @tool
    def probe_vst(
        plugin: str,
        query: str = "",
        offset: int = 0,
        limit: int = 32,
        changes: dict[str, float] | None = None,
        preset: str | None = None,
        output_wav: str | None = None,
        notes: list[dict] | None = None,
        timeout: int = 60,
        expected_preset: str | None = None,
    ):
        """Audition a local installed VST3 in an isolated host. Observe actual parameters and optional rendered notes."""
        from . import vst_probe

        return vst_probe.probe_vst(
            plugin,
            query=query,
            offset=offset,
            limit=limit,
            changes=changes,
            expected_preset=expected_preset,
            preset=str(local(preset)) if preset else None,
            output_wav=str(local(output_wav, existing=False)) if output_wav else None,
            notes=notes,
            timeout=timeout,
        )
