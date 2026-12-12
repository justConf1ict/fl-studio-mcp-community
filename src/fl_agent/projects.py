"""Workspace policy, saved-file evidence and integrity-checked recovery copies."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path


def workspace():
    return Path(os.getenv("FL_AGENT_WORKSPACE", os.getcwd())).resolve(strict=True)


def local(path, *, existing=True):
    root = workspace()
    supplied = Path(path)
    result = (root / supplied).resolve(strict=existing)
    if not result.is_relative_to(root):
        raise ValueError("Path is outside FL_AGENT_WORKSPACE")
    if any(piece.startswith(".") for piece in result.relative_to(root).parts):
        raise ValueError("Use a project asset outside hidden/configuration directories")
    return result


def generated_project_folder(folder):
    """Resolve a new song's directory inside the workspace's flp folder."""
    root = workspace() / "flp"
    requested = Path(folder)
    if not requested.is_absolute() and not requested.is_relative_to("flp"):
        requested = root / requested
    destination = local(requested, existing=False)
    if destination == root or not destination.is_relative_to(root):
        raise ValueError("Choose a project subdirectory inside flp/")
    return destination


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def new_copy(source, dest):
    source, dest = local(source), local(dest, existing=False)
    if source.suffix.lower() != ".flp" or dest.suffix.lower() != ".flp":
        raise ValueError("Both paths must be .flp files")
    src_hash = digest(source)
    with source.open("rb") as src, dest.open("xb") as dst:
        try:
            shutil.copyfileobj(src, dst)
        except BaseException:
            dst.close()
            dest.unlink(missing_ok=True)
            raise
    if digest(dest) != src_hash or digest(source) != src_hash:
        dest.unlink()
        raise RuntimeError("Source changed during backup")
    return {
        "source": str(source),
        "copy": str(dest),
        "sha256": src_hash,
        "provenance": "saved_file",
    }


_log_lock = threading.Lock()


def log_event(tool, request_id, status, **fields):
    directory = local("runs", existing=False)
    directory.mkdir(exist_ok=True)
    entry = dict(
        time=datetime.now(timezone.utc).isoformat(),
        tool=tool,
        request_id=request_id,
        status=status,
        **fields,
    )
    with (
        _log_lock,
        local("runs/operations.jsonl", existing=False).open(
            "a", encoding="utf-8"
        ) as out,
    ):
        out.write(json.dumps(entry, ensure_ascii=True, allow_nan=False) + "\n")


def identifier(value):
    if value is None:
        return uuid.uuid4().hex
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError(
            "Use 1–64 ASCII letters, digits, underscores or hyphens for request_id"
        )
    return value
