"""Render a byte-for-byte FLP snapshot in a new directory, then inspect the WAVs."""

import hashlib
from io import SEEK_END
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import tempfile
import time

import numpy as np
import soundfile as sf


MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 3600


def _check_verification_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise RuntimeError("RENDER_TIMEOUT: WAV verification exceeded the render time limit")


def _hash(path: Path, *, deadline: float | None = None) -> str:
    with path.open("rb") as stream:
        if deadline is None:
            return hashlib.file_digest(stream, "sha256").hexdigest()

        # Hash only the opened extent. The whole-set revision check detects growth.
        remaining = stream.seek(0, SEEK_END)
        stream.seek(0)
        digest = hashlib.sha256()
        while remaining:
            _check_verification_deadline(deadline)
            block = stream.read(min(256 * 1024, remaining))
            if not block:
                raise OSError(f"WAV became shorter during hashing: {path}")
            digest.update(block)
            remaining -= len(block)
        _check_verification_deadline(deadline)
        return digest.hexdigest()


def _wav_evidence(path: Path, *, deadline: float | None = None) -> dict:
    _check_verification_deadline(deadline)
    peak = 0.0
    frames = 0
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] == b"RIFF":
            declared = 8 + int.from_bytes(header[4:8], "little")
            if declared > path.stat().st_size:
                raise ValueError(f"Incomplete RIFF: {path}")
    with sf.SoundFile(path) as file:
        if file.format not in {"WAV", "WAVEX", "RF64"} or file.frames <= 0:
            raise ValueError(f"Invalid or empty WAV: {path}")
        for block in file.blocks(blocksize=65536, dtype="float64", always_2d=True):
            _check_verification_deadline(deadline)
            if not np.isfinite(block).all():
                raise ValueError(f"Non-finite WAV samples: {path}")
            peak = max(peak, float(np.max(np.abs(block))))
            frames += len(block)
        if frames != file.frames:
            raise ValueError(f"Incomplete WAV: {path}")
        return {"path": str(path), "frames": frames, "rate_hz": file.samplerate,
                "channels": file.channels, "peak_linear": peak, "silent": peak == 0,
                "sha256": _hash(path, deadline=deadline)}


def _wav_set_revision(paths: list[Path]) -> tuple[tuple[int, ...], ...] | None:
    try:
        metadata = [path.stat(follow_symlinks=False) for path in paths]
    except OSError:
        return None
    if any(not stat.S_ISREG(info.st_mode) or info.st_size <= 44 for info in metadata):
        return None
    return tuple(
        (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        for info in metadata
    )


def _stage_relative_samples(source, snapshot):
    """Carry project-relative sampler files into the isolated render directory."""
    from .flp_events import read_events

    _, events = read_events(snapshot)
    staged = {}
    for event in events:
        if event.id != 196:
            continue
        if not event.data:
            continue
        if len(event.data) % 2 or not event.data.endswith(b"\0\0"):
            raise ValueError("Unsupported sample filename encoding; export from FL Studio's GUI.")
        text = event.data.decode("utf-16-le").rstrip("\0")
        ref = PureWindowsPath(text)
        if not text or ref.is_absolute() or text.startswith("%"):
            continue
        if ref.drive or ref.root or ".." in ref.parts:
            raise ValueError(f"Rebase this sample into the project directory before rendering: {text}")
        sample = source.parent.joinpath(*ref.parts).resolve(strict=True)
        if not sample.is_file() or not sample.is_relative_to(source.parent):
            raise ValueError(f"Project-relative sample resolves outside the project: {text}")
        dest = snapshot.parent.joinpath(*ref.parts)
        if dest == snapshot or dest.suffix.lower() not in {".wav",".aif",".aiff",".flac",".mp3",".ogg",".wv"}:
            raise ValueError(f"Unsupported staged sample type: {text}")
        if dest in staged:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with sample.open("rb") as reader, dest.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        if _hash(dest) != _hash(sample):
            raise RuntimeError(f"Sample changed while copying: {sample}")
        staged[dest] = str(dest.relative_to(snapshot.parent))
    return list(staged.values())


def _render(project: str, output_dir: str, expected: list[str], timeout_seconds: int) -> dict:
    if not MIN_TIMEOUT_SECONDS <= timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout_seconds must be in {MIN_TIMEOUT_SECONDS}..{MAX_TIMEOUT_SECONDS}.")
    source = Path(project).resolve(strict=True)
    output = Path(output_dir).resolve(strict=True)
    if source.suffix.lower() != ".flp" or not source.is_file() or not output.is_dir():
        raise ValueError("Provide an existing FLP and output directory.")
    with source.open("rb") as stream:
        if stream.read(4) != b"FLhd":
            raise ValueError("Missing FLhd project header.")
    configured = os.getenv("FL_STUDIO_EXE")
    if not configured:
        raise RuntimeError("HOST_REQUIRED: Set FL_STUDIO_EXE to the installed FL64.exe.")
    exe = Path(configured).resolve(strict=True)
    if os.name != "nt" or exe.name.lower() not in {"fl64.exe", "fl.exe"}:
        raise ValueError("Configure the Windows FL Studio executable.")
    job = Path(tempfile.mkdtemp(prefix="render-", dir=output))
    snapshot = job / "project.flp"
    # The CLI reads only this copy. Do not copy the user's full asset library.
    shutil.copyfile(source, snapshot)
    checksum = _hash(snapshot)
    if _hash(source) != checksum:
        raise RuntimeError(f"SOURCE_CHANGED: Save a stable project before rendering. Job: {job}")
    staged = _stage_relative_samples(source, snapshot)
    staged_names = {name.casefold() for name in staged}
    reserved = {name.casefold() for name in expected}
    reserved.add("project.wav")
    if any(name.casefold() in reserved for name in staged):
        raise ValueError("A relative sample collides with an expected output filename. Rename or rebase it.")
    args = [str(exe), "/Ewav", f"/R{job / 'project.wav'}", str(snapshot)]
    deadline = time.monotonic() + timeout_seconds
    try:
        result = subprocess.run(args, cwd=exe.parent, timeout=timeout_seconds,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"RENDER_TIMEOUT: inspect the plugin/FL dialogs and {job}") from exc
    if result.returncode != 0:
        raise RuntimeError(f"RENDER_FAILED: FL exited with {result.returncode}. Job: {job}")
    # The launcher may exit while it is still writing or replacing the WAVs.
    previous = None
    invalid = None
    while True:
        found = {p.name.lower(): p for p in job.glob("*.wav")
                 if p.is_file() and not p.is_symlink() and p.name.casefold() not in staged_names}
        paths = [found[name.lower()] for name in expected if name.lower() in found]
        revision = _wav_set_revision(paths) if len(paths) == len(expected) else None
        if revision != previous:
            invalid = None
        if revision is not None and revision == previous and time.monotonic() < deadline:
            try:
                evidence = [_wav_evidence(path, deadline=deadline) for path in paths]
                invalid = None
            except (ValueError, OSError, sf.LibsndfileError) as exc:
                invalid = exc
            # A stem measured early can change while another stem is decoded.
            if _wav_set_revision(paths) != revision:
                revision, invalid = None, None
            elif invalid is None and time.monotonic() <= deadline:
                break
        previous = revision
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if invalid is not None:
                raise RuntimeError(f"INVALID_WAV: {job}: {invalid}") from invalid
            raise RuntimeError(f"OUTPUT_MISSING_OR_UNSTABLE: expected {expected}, "
                               f"found {sorted(found)} in {job}. Exit code {result.returncode}.")
        time.sleep(min(0.5, remaining))
    if _hash(snapshot) != checksum:
        raise RuntimeError(f"SNAPSHOT_CHANGED: project modified during export. Job: {job}")
    return {"source": "fl_studio_cli", "project": str(source), "snapshot": str(snapshot),
            "snapshot_sha256": checksum, "job_dir": str(job),
            "files": evidence, "staged_relative_samples": staged,
            "other_wavs": sorted(set(found) - {n.lower() for n in expected}),
            "verification": "WAVs decoded completely; plugin and sample resolution require host inspection."}


def render_audio(project: str, output_dir: str, timeout_seconds: int = 300) -> dict:
    """Render the saved FLP's master with FL's current export settings."""
    return _render(project, output_dir, ["project.wav"], timeout_seconds)


def render_stems(project: str, output_dir: str, expected_stems: list[str],
                 timeout_seconds: int = 300) -> dict:
    """Request WAV export; require exact operator-supplied split-track WAV filenames."""
    if not expected_stems or any(Path(n).name != n or "/" in n or "\\" in n
                                 or n.lower() == "project.wav" or ":" in n
                                 or not n.lower().endswith(".wav") for n in expected_stems):
        raise ValueError("List the exact split WAV basenames (the FLP copy is named project.flp).")
    if len({n.lower() for n in expected_stems}) != len(expected_stems):
        raise ValueError("Stem filenames must be unique.")
    return _render(project, output_dir, expected_stems, timeout_seconds)
