"""Agent-facing composition, active Piano Roll and saved arrangement tools."""

from __future__ import annotations

import os
from typing import Literal

from . import arrangement, automation, composition, piano
from .arrangement import ClipEdit
from .automation import Curve, EnvelopeEdit, Point
from .composition import Note, Timing
from .piano import PianoNote
from .projects import local


def _mailbox():
    return local(os.environ.get("FL_AGENT_PIANO_DIR", "runs/piano"), existing=False)


def _paths(source, destination):
    return local(source), local(destination, existing=False)


def register(tool):
    @tool
    def compose_house(
        kind: composition.HouseKind = "loop", seed: int = 17, ppq: int = 96
    ) -> dict:
        """Compose six editable tracks for a 15-second short, 16-bar loop or 64-bar song."""
        plan = composition.house_plan(kind, seed, ppq)
        return {**plan, "timing": composition.video_timing(plan)}

    @tool
    def create_drum_pattern(bars: int = 1, ppq: int = 96, seed: int = 17) -> dict:
        """Preview House kick, clap and offbeat hat notes in 4/4 for 1..16 bars."""
        if not 1 <= bars <= 16:
            raise ValueError("Use 1..16 bars")
        plan = composition.house_plan("loop", seed, ppq)
        return {
            "source": "composed_plan",
            "ppq": ppq,
            "bars": bars,
            "tracks": {
                k: [n for n in plan["tracks"][k] if n["start"] < bars * 4 * ppq]
                for k in ("Kick", "Clap", "Hi-hat")
            },
        }

    @tool
    def create_chord_progression(
        chords: list[list[int]],
        chord_ticks: int = 384,
        low: int = 48,
        high: int = 76,
        velocity: float = 0.75,
    ) -> dict:
        """Voice triads of pitch classes 0..11 using inversions and minimal voice movement."""
        voices = composition.voice_chords(chords, low, high)
        notes = [
            Note(
                pitch=p, start=i * chord_ticks, duration=chord_ticks, velocity=velocity
            ).model_dump()
            for i, triad in enumerate(voices)
            for p in triad
        ]
        return {"source": "composed_plan", "voicings": voices, "notes": notes}

    @tool
    def create_arpeggio(chord: list[int], steps: int = 16, grid: int = 24) -> dict:
        """Return tick-based arpeggio notes cycling through the supplied MIDI pitches."""
        return {"source": "composed_plan", "notes": composition.arpeggiate(chord, steps, grid)}

    @tool
    def transform_notes(
        notes: list[PianoNote],
        grid: int = 1,
        swing: float = 0,
        timing_jitter: int = 0,
        velocity_jitter: float = 0,
        transpose: int = 0,
        seed: int = 17,
    ) -> dict:
        """Prepare a batch edit in ticks with quantization, swing, seeded jitter and transposition."""
        return {
            "source": "composed_plan",
            "notes": composition.edit_notes(
                notes, grid, swing, timing_jitter, velocity_jitter, transpose, seed
            ),
        }

    @tool
    def convert_musical_time(
        value: float, unit: Literal["bars", "beats", "ticks", "seconds"], timing: Timing
    ) -> dict:
        """Convert a duration under a constant tempo and meter to the closest whole host tick."""
        return {
            "source": "calculated",
            "ticks": timing.ticks(value, unit),
            "timing": timing.model_dump(),
        }

    @tool
    def get_piano_roll_notes(target: str, ppq: int, job_id: str | None = None) -> dict:
        """Queue a read of the named active Piano Roll. Run Agent Score there, then query the receipt."""
        return piano.queue_score(_mailbox(), "read", target, ppq, request_id=job_id)

    @tool
    def replace_piano_roll_notes(
        target: str,
        ppq: int,
        notes: list[PianoNote],
        expected_hash: str,
        job_id: str | None = None,
        dry_run: bool = True,
    ) -> dict:
        """Replace the complete active score after a fingerprinted read and operator confirmation. Empty clears."""
        if dry_run:
            if len(notes) > 32768 or not 1 <= ppq <= 9600 or len(target.strip()) == 0:
                raise ValueError("Invalid active-score request")
            return {
                "source": "preview",
                "target": target,
                "ppq": ppq,
                "notes": len(notes),
                "expected_hash": expected_hash,
            }
        return piano.queue_score(_mailbox(), "replace", target, ppq, notes, expected_hash, job_id)

    @tool
    def get_score_receipt(job_id: str) -> dict:
        """Fetch pending status or cached, timestamped host readback for a Piano Roll job's request_id."""
        return piano.score_result(_mailbox(), job_id)

    @tool
    def get_automation_clips(source: str) -> dict:
        """Inspect native channels, points and existing binding addresses in a workspace FLP snapshot."""
        return automation.inspect_automation(local(source))

    @tool
    def get_automation_points(source: str, channel_id: int) -> dict:
        """Read one saved Automation Clip's points, tensions and normalized positions."""
        snapshot = automation.inspect_automation(local(source))
        matches = [c for c in snapshot["clips"] if c["channel_id"] == channel_id]
        if len(matches) != 1:
            raise ValueError("Unknown or ambiguous Automation Clip")
        return dict(source="saved_flp", sha256=snapshot["sha256"], **matches[0])

    @tool
    def generate_automation_curve(
        shape: Curve, start_value: float, end_value: float, count: int = 33, cycles: int = 1
    ) -> dict:
        """Generate editable point data in fractional clip positions and normalized values."""
        return {
            "source": "curve_plan",
            "points": automation.generate_curve(shape, start_value, end_value, count, cycles),
        }

    @tool
    def set_automation_points(
        source: str,
        destination: str,
        expected_sha256: str,
        edits: list[EnvelopeEdit],
        dry_run: bool = True,
    ) -> dict:
        """Replace one or many native point arrays together in a new FLP while preserving their full spans."""
        return automation.rewrite_automation(
            *_paths(source, destination), expected_sha256, edits, dry_run
        )

    @tool
    def delete_automation_point(
        source: str,
        destination: str,
        expected_sha256: str,
        channel_id: int,
        point_index: int,
        dry_run: bool = True,
    ) -> dict:
        """Delete one interior native point by zero-based index, retaining other positions and native modes."""
        return automation.remove_point(
            *_paths(source, destination), expected_sha256, channel_id, point_index, dry_run
        )

    @tool
    def create_automation_clip(
        source: str,
        destination: str,
        expected_sha256: str,
        prototype_channel: int,
        link_index: int,
        arrangement_id: int,
        track: int,
        start: int,
        duration: int,
        name: str,
        points: list[Point],
        dry_run: bool = True,
    ) -> dict:
        """Clone an observed native clip, place it in ticks (track 1..500) and transfer the selected target link."""
        return automation.create_automation_clip(
            *_paths(source, destination),
            expected_sha256,
            prototype_channel,
            link_index,
            arrangement_id,
            track,
            start,
            duration,
            name,
            points,
            dry_run,
        )

    @tool
    def link_automation_target(
        source: str,
        destination: str,
        expected_sha256: str,
        channel_id: int,
        link_index: int,
        dry_run: bool = True,
    ) -> dict:
        """Transfer an existing target binding from its current clip to this channel in a saved FLP copy."""
        return automation.link_automation_target(
            *_paths(source, destination), expected_sha256, channel_id, link_index, dry_run
        )

    @tool
    def create_filter_sweep(
        source: str,
        destination: str,
        expected_sha256: str,
        prototype_channel: int,
        link_index: int,
        arrangement_id: int,
        track: int,
        start: int,
        duration: int,
        start_value: float = 0.15,
        end_value: float = 0.92,
        reset_value: float | None = None,
        dry_run: bool = True,
    ) -> dict:
        """Create an editable S-curve sweep in ticks. Identify the cutoff link first; optional reset uses last tick."""
        if duration < 34:
            raise ValueError("Use at least 34 ticks for a 33-point filter sweep")
        points = automation.generate_curve("s", start_value, end_value)
        if reset_value is not None:
            for p in points:
                p["position"] *= (duration - 1) / duration
            points.append(Point(position=1, value=reset_value, mode="hold").model_dump())
        return automation.create_automation_clip(
            *_paths(source, destination),
            expected_sha256,
            prototype_channel,
            link_index,
            arrangement_id,
            track,
            start,
            duration,
            "Filter sweep",
            points,
            dry_run,
        )

    @tool
    def inspect_saved_playlist(source: str) -> dict:
        """Read the saved Playlist arrangement IDs, clip positions, sources, lanes and lengths in ticks."""
        return arrangement.inspect_playlist(local(source))

    @tool
    def edit_saved_playlist(
        source: str,
        destination: str,
        expected_sha256: str,
        arrangement_id: int,
        edits: list[ClipEdit],
        dry_run: bool = True,
    ) -> dict:
        """Batch move/duplicate/place pattern clips or shorten pattern ends on a fresh FLP copy."""
        return arrangement.edit_playlist(
            *_paths(source, destination), expected_sha256, arrangement_id, edits, dry_run
        )
