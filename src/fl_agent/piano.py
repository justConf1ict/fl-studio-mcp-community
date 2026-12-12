"""Host-assisted active-score IPC. Receipts are cached evidence with an explicit job ID."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import Field

from .composition import Note


class PianoNote(Note):
    pan: float | None = Field(default=None, ge=0, le=1)
    release: float | None = Field(default=None, ge=0, le=1)
    color: int | None = Field(default=None, ge=0, le=15)
    group: int | None = Field(default=None, ge=0, le=65535)
    fcut: float | None = Field(default=None, ge=0, le=1)
    fres: float | None = Field(default=None, ge=0, le=1)
    pitchofs: int | None = Field(default=None, ge=-120, le=120)
    slide: bool | None = None
    porta: bool | None = None
    muted: bool | None = None
    selected: bool | None = None
    repeats: int | None = Field(default=None, ge=0, le=14)


def queue_score(
    mailbox: Path,
    action: str,
    target: str,
    ppq: int,
    notes: list[PianoNote] | None = None,
    expected_hash: str | None = None,
    request_id: str | None = None,
) -> dict:
    if (
        action not in ("read", "replace")
        or not target.strip()
        or len(target) > 160
        or not 1 <= ppq <= 9600
    ):
        raise ValueError(
            "Specify read/replace, expected PPQ and a visible project/pattern/channel label"
        )
    if action == "replace" and (
        notes is None or len(notes) > 32768 or not re.fullmatch("[a-f0-9]{64}", expected_hash or "")
    ):
        raise ValueError("Replacement requires notes and a prior active-score fingerprint")
    if action == "read" and (notes or expected_hash):
        raise ValueError("Read requests do not take notes or a prior fingerprint")
    folder = Path(mailbox)
    folder.mkdir(parents=True, exist_ok=True)
    rid = str(UUID(request_id)) if request_id else str(uuid4())
    note_data = [
        PianoNote.model_validate(n.model_dump() if isinstance(n, Note) else n).model_dump(
            exclude_none=True
        )
        for n in notes or []
    ]
    job = {
        "request_id": rid,
        "action": action,
        "target": target,
        "ppq": ppq,
        "notes": note_data,
        "expected_hash": expected_hash,
    }
    path = folder / (rid + ".request.json")
    fd, temp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(job, out, allow_nan=False)
        try:
            if os.name == "nt":
                os.rename(temp, path)
            else:
                os.link(temp, path)
        except FileExistsError:
            if json.loads(path.read_text(encoding="utf-8")) != job:
                raise ValueError("request_id already used for different inputs") from None
    finally:
        Path(temp).unlink(missing_ok=True)
    return score_result(folder, rid)


def score_result(mailbox: Path, request_id: str) -> dict:
    rid = str(UUID(request_id))
    folder = Path(mailbox)
    receipt = folder / (rid + ".result.json")
    if receipt.exists():
        data = json.loads(receipt.read_text(encoding="utf-8"))
        if data.get("request_id") != rid:
            raise ValueError("Piano Roll receipt ID mismatch")
        return dict(**data, source="cached_host_receipt")
    if not (folder / (rid + ".request.json")).is_file():
        raise ValueError("Unknown Piano Roll request")
    started = (folder / (rid + ".started")).exists()
    return {
        "request_id": rid,
        "status": "in_progress_or_uncertain" if started else "waiting_for_host",
        "source": "queue",
        "next_action": "Open the target Piano Roll and run Agent Score from its Scripts menu.",
    }
