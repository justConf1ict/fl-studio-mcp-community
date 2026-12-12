"""Explicit, pinned installation of the CC0 VSCO 2 CE upright used in AI SYNTH."""

from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile
from urllib.error import URLError
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

from .projects import digest, local, workspace

REVISION = "2926f9acebc046b09c524a915c5326aa68758a4d"
MANIFEST = "062a641a962105d843bdbf8b0015090abce11f1498f255878eed9ad7b9718480"
URL = f"https://codeload.github.com/justConf1ict/ai-synth-community/zip/{REVISION}"
PREFIX = f"ai-synth-community-{REVISION}/frontend/public/upright/"
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_FILE = 1024 * 1024


def _archive(archive):
    try:
        with (Path(archive).open("rb") if archive else urlopen(URL, timeout=45)) as stream:
            data = stream.read(MAX_ARCHIVE + 1)
    except (TimeoutError, URLError) as exc:
        raise OSError(f"Could not fetch the piano. Download {URL} and use --archive <zip>. {exc}") from exc
    if len(data) > MAX_ARCHIVE:
        raise ValueError("Piano archive exceeds the size limit")
    return ZipFile(BytesIO(data))


def _member(archive, name, expected):
    entry = archive.getinfo(PREFIX + name)
    if not 0 < entry.file_size <= MAX_FILE:
        raise ValueError(f"Invalid file size for {name}")
    with archive.open(entry) as stream:
        data = stream.read(MAX_FILE + 1)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Integrity check failed for {name}")
    return data


def _files(manifest):
    # Called only after the exact manifest has passed its SHA-256 check.
    files = {}
    for row in json.loads(manifest):
        name = row["file"]
        if not re.fullmatch(r"[CG][1-6]_(pp|mf|f)_RR[12]\.flac", name) or name in files:
            raise ValueError("Unexpected file in piano manifest")
        files[name] = row["sha256"]
    if len(files) != 47:
        raise ValueError("Expected 47 upright recordings")
    return files


def _verify(folder):
    def checked(name, expected):
        path = folder / name
        if (not path.is_file() or path.resolve() != path or path.stat().st_size > MAX_FILE
                or digest(path) != expected):
            raise ValueError(f"Different or incomplete piano edition ({name}). Keep your existing files by "
                             "renaming instruments/upright, then run fl-agent fetch-piano again.")
        return path

    manifest = checked("bank.json", MANIFEST)
    for name, sha in _files(manifest.read_bytes()).items():
        checked(name, sha)


def fetch_piano(archive=None):
    """Install into the active workspace. Never replace a pre-existing bank or fetch at MCP startup."""
    folder = local("instruments/upright", existing=False)
    if folder != workspace() / "instruments/upright":
        raise ValueError("Choose a workspace without linked instrument directories")
    if folder.exists():
        _verify(folder)
        status = "verified"
    else:
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="keys-", dir=folder.parent) as tmp:
            stage = Path(tmp) / "upright"
            stage.mkdir()
            try:
                with _archive(archive) as bank:
                    manifest = _member(bank, "bank.json", MANIFEST)
                    (stage / "bank.json").write_bytes(manifest)
                    for name, sha in _files(manifest).items():
                        (stage / name).write_bytes(_member(bank, name, sha))
            except (BadZipFile, KeyError) as exc:
                raise ValueError(f"Invalid piano archive. Use the pinned download {URL}") from exc
            if folder.exists():
                raise FileExistsError("A piano folder appeared during installation")
            stage.rename(folder)
        status = "installed"
    return {"status": status, "bank": str(folder / "bank.json"), "recordings": 47,
            "source": "VSCO 2 Community Edition upright (CC0)", "revision": REVISION}
