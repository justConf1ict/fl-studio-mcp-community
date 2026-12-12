"""Compile a fresh FLP from two fingerprinted, operator-installed factory templates."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt

from .composition import house_plan, video_timing
from .flp_events import Event, encode, number, read_events, string
from .projects import generated_project_folder

BASIC_HASH = "c8a7a05cf39dcf8489a9cd67e31024602fe0dd910fcb941d52ca27ddb35c907f"
SFX_HASH = "78b9033e8db9156c09c9f715c0b3cfda395b954b2663f52ba3987fa4f03113c8"
CHANNELS = {"Lead": 0, "Kick": 1, "Clap": 2, "Hi-hat": 3, "Bass": 5, "Chord": 6}
CHANNEL_MIXER_ROUTE = 22
CHANNEL_GROUP = 145
CHANNEL_LEVELS = 219
CHANNEL_PITCH_OFFSET = 8
CHANNEL_PITCH_CENTS = struct.Struct("<i")
NOTE = struct.Struct("<IHHIHH8B")
# FL writes this flag for ordinary notes entered in the Piano roll.
NORMAL_NOTE_FLAGS = 0x4000
CLIP_SIZE = 80
PPQ = 96
PATTERN_BARS = {"Kick": 4, "Clap": 2, "Hi-hat": 4, "Bass": 8, "Chord": 8, "Lead": 8}


def templates():
    custom = os.getenv("FL_AGENT_TEMPLATES")
    roots = (
        [Path(custom)]
        if custom
        else sorted(
            Path(os.getenv("ProgramFiles", "C:/Program Files")).glob(
                "Image-Line/FL Studio */Data/Templates"
            ),
            reverse=True,
        )
    )
    for root in roots:
        basic = root / "Minimal/Basic/Basic.flp"
        sfx = root / "Utility/SFX transitions/SFX transitions.flp"
        if all(
            p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == h
            for p, h in ((basic, BASIC_HASH), (sfx, SFX_HASH))
        ):
            return basic, sfx
    raise ValueError(
        "Install the supported FL 2025/2026 Minimal/Basic and Utility/SFX transitions templates or set FL_AGENT_TEMPLATES."
    )


def index(events, code):
    return next(i for i, event in enumerate(events) if event.id == code)


def block(events, channel):
    first = next(
        i
        for i, event in enumerate(events)
        if event.id == 64 and event.number == channel
    )
    last = next(
        i for i in range(first + 1, len(events)) if events[i].id in (64, 65, 99)
    )
    return events[first:last]


def replace(events, replacements):
    return [replacements.get(event.id, event) for event in events]


def samples(folder, seed):
    rate = 44100
    rng = np.random.default_rng(seed)
    for name, seconds in {
        "Kick": 0.42,
        "Clap": 0.24,
        "Hi-hat": 0.13,
        "Bass": 1.4,
        "Chord": 1.15,
    }.items():
        t = np.arange(round(seconds * rate)) / rate
        noise = rng.normal(0, 0.45, len(t))
        if name == "Kick":
            phase = 2 * np.pi * (46 * t + 3.2 * (1 - np.exp(-45 * t)))
            wave = np.sin(phase) * np.exp(-10 * t) + noise * np.exp(-700 * t) * 0.28
        elif name == "Clap":
            burst = sum(
                np.exp(-100 * np.maximum(0, t - d)) * (t >= d)
                for d in (0, 0.012, 0.025)
            )
            wave = (
                sosfilt(
                    butter(3, [850, 6500], fs=rate, btype="band", output="sos"), noise
                )
                * burst
            )
        elif name == "Hi-hat":
            wave = sosfilt(
                butter(3, 6800, fs=rate, btype="high", output="sos"), noise
            ) * np.exp(-43 * t)
        else:
            phase = 2 * np.pi * 261.625565 * t
            partials = (
                (1, 0.28, 0.12, 0.06)
                if name == "Bass"
                else (1, 0.07, 0.33, 0.08, 0.15, 0.04, 0.06)
            )
            wave = sum(
                a * np.sin((i + 1) * phase) for i, a in enumerate(partials)
            ) * np.exp(-3.8 * t)
        gain = {
            "Kick": 0.84,
            "Clap": 0.46,
            "Hi-hat": 0.34,
            "Bass": 0.55,
            "Chord": 0.27,
        }[name]
        wave *= np.minimum(1, t / 0.002) * np.minimum(1, (seconds - t) / 0.018)
        sf.write(
            folder / (name + ".wav"),
            gain * wave / max(1e-12, np.max(np.abs(wave))),
            rate,
            subtype="PCM_24",
        )


def clip(row, start, item, length, lane, serial, *, automation=False):
    data = bytearray(row)
    struct.pack_into("<IHHIH", data, 0, start, 20480, item, length, 499 - lane)
    if automation:
        struct.pack_into("<ff", data, 24, 0, length / PPQ)
    else:
        struct.pack_into("<ii", data, 24, 0, length)
    struct.pack_into("<I", data, 32, serial)
    return data


def house_patterns(plan):
    """Group the built-in house score into reusable patterns and Playlist placements."""
    bar_ticks = 4 * plan["ppq"]
    patterns, placements = {}, []
    pattern_ids = {}
    for section in plan["sections"]:
        first_bar = section["start_bar"] - 1
        end_bar = first_bar + section["bars"]
        for lane, (role, notes) in enumerate(plan["tracks"].items()):
            block_bars = PATTERN_BARS[role]
            for bar in range(first_bar, end_bar, block_bars):
                block_end = min(bar + block_bars, end_bar) * bar_ticks
                active = [n for n in notes if bar * bar_ticks <= n["start"] < block_end]
                if not active:
                    continue
                start = min(n["start"] for n in active) // bar_ticks * bar_ticks
                end = max(n["start"] + n["duration"] for n in active)
                length = ((end - start + bar_ticks - 1) // bar_ticks) * bar_ticks
                rows = tuple(
                    sorted(
                        (
                            n["start"] - start,
                            n["duration"],
                            n["pitch"],
                            round(n["velocity"] * 128),
                        )
                        for n in active
                    )
                )
                signature = (role, length, rows)
                if signature not in pattern_ids:
                    pattern_id = len(patterns) + 1
                    pattern_ids[signature] = pattern_id
                    variant = "Main"
                    if role == "Clap" and len(rows) > 2 * block_bars:
                        variant = "Build fill"
                    elif role == "Chord" and section["name"] == "Breakdown":
                        variant = "Breakdown"
                    elif length < block_bars * bar_ticks:
                        variant = section["name"]
                    patterns[pattern_id] = {
                        "name": f"{role} - {variant}",
                        "role": role,
                        "length": length,
                        "rows": rows,
                    }
                placements.append(
                    {
                        "id": pattern_ids[signature],
                        "start": start,
                        "lane": lane,
                        "length": length,
                        "section": section["name"],
                    }
                )
    placements.sort(key=lambda row: (row["start"], row["lane"]))
    return patterns, placements


def pattern_inventory(patterns, placements):
    uses = Counter(p["id"] for p in placements)
    sections = {pattern_id: [] for pattern_id in patterns}
    for placement in placements:
        names = sections[placement["id"]]
        if placement["section"] not in names:
            names.append(placement["section"])
    return {
        "unique_patterns": len(patterns),
        "pattern_placements": len(placements),
        "patterns": [
            {
                "id": pattern_id,
                "name": pattern["name"],
                "role": pattern["role"],
                "length_ticks": pattern["length"],
                "notes": len(pattern["rows"]),
                "placements": uses[pattern_id],
                "sections": sections[pattern_id],
            }
            for pattern_id, pattern in patterns.items()
        ],
    }


def compile_events(plan, final_dir, pattern_layout=None):
    basic, sfx = templates()
    header, baseline = read_events(basic)
    _, reference = read_events(sfx)
    lead = block(reference, 0)
    envelope = block(reference, 4)
    link = next(
        e for e in reference if e.id == 227 and e.data[:4] == bytes((0, 0, 4, 0))
    )
    placements = reference[index(reference, 233)].data
    prototypes = {
        struct.unpack_from("<H", placements, off + 6)[0]: placements[
            off : off + CLIP_SIZE
        ]
        for off in range(0, len(placements), CLIP_SIZE)
    }
    until_channels = index(baseline, 64)
    before_notes = index(baseline, 216) + 1
    prefix = replace(
        baseline[:before_notes], {156: number(156, plan["bpm"] * 1000), 9: number(9, 1)}
    )
    rack, patterns, metadata, playlist = {}, [], [], bytearray()
    prototype = block(baseline, 0)
    groups = {"Lead": lead}
    groups.update({name: prototype for name in CHANNELS if name != "Lead"})
    for track, (name, channel) in enumerate(CHANNELS.items(), start=1):
        donor = groups[name]
        levels_index = index(donor, CHANNEL_LEVELS)
        levels = bytearray(donor[levels_index].data)
        CHANNEL_PITCH_CENTS.pack_into(levels, CHANNEL_PITCH_OFFSET, 0)
        repl = {
            64: number(64, channel),
            203: string(203, name),
            CHANNEL_GROUP: number(CHANNEL_GROUP, 0),
            CHANNEL_LEVELS: Event(CHANNEL_LEVELS, bytes(levels)),
        }
        if name != "Lead":
            repl[196] = string(196, str(final_dir / (name + ".wav")))
        chain = replace(donor, repl)
        # FL's factory format sets the mixer route after instantiating the channel plugin.
        chain.insert(levels_index, number(CHANNEL_MIXER_ROUTE, track))
        rack[channel] = chain
    # Preserve the native target and plugin identity from the operator's own template.
    # Only sequence position, value and segment flags change inside the native envelope.
    curve = envelope[index(envelope, 234)].data
    old_count = struct.unpack_from("<I", curve, 17)[0]
    new_points = [
        (0, 0.13),
        (8, 0.24),
        (8, 0.46),
        (8, 0.76),
        (7.875, 0.94),
        (0.125, 0.68),
    ]
    point_data = b"".join(
        struct.pack("<ddfI", dt, v, 0, 0 if i == 0 else 0x02000000)
        for i, (dt, v) in enumerate(new_points)
    )
    curve = (
        curve[:17]
        + struct.pack("<I", len(new_points))
        + point_data
        + curve[21 + old_count * 24 :]
    )
    rack[4] = replace(
        envelope,
        {
            203: string(203, "Lead - Low Pass Cut"),
            CHANNEL_GROUP: number(CHANNEL_GROUP, 0),
            234: Event(234, curve),
        },
    )
    channel_events = [event for channel in sorted(rack) for event in rack[channel]]
    definitions, placements = pattern_layout or house_patterns(plan)
    for pattern_id, pattern in definitions.items():
        channel = CHANNELS[pattern["role"]]
        packed = b"".join(
            NOTE.pack(
                start, NORMAL_NOTE_FLAGS, channel, duration, pitch, 0,
                120, 0, 64, 0, 64, velocity, 128, 128,
            )
            for start, duration, pitch, velocity in pattern["rows"]
        )
        patterns.extend([number(65, pattern_id), Event(224, packed)])
        metadata.extend(
            [
                number(65, pattern_id),
                string(193, pattern["name"]),
                number(150, 0x677151),
                number(157, 0xFFFFFFFF),
                number(158, 0xFFFFFFFF),
                number(164, 0),
            ]
        )
    for serial, placement in enumerate(placements, 1):
        playlist.extend(
            clip(
                prototypes[20481],
                placement["start"],
                20480 + placement["id"],
                placement["length"],
                placement["lane"],
                serial,
            )
        )
    sweep_bar = max(
        1,
        next(
            (s["start_bar"] for s in plan["sections"] if "build" in s["name"].lower()),
            1,
        ),
    )
    sweep_bar = min(sweep_bar, plan["bars"] - 7)
    playlist.extend(
        clip(
            prototypes[4],
            (sweep_bar - 1) * 384,
            4,
            8 * 384,
            6,
            len(placements) + 1,
            automation=True,
        )
    )
    suffix = replace(
        baseline[index(baseline, 99) :], {233: Event(233, bytes(playlist))}
    )
    # Musical notes precede controller mappings; pattern names are saved with the rack.
    events = (
        prefix
        + patterns
        + baseline[before_notes:until_channels]
        + [link]
        + channel_events
        + metadata
        + suffix
    )
    header = header[:10] + struct.pack("<H", 7) + header[12:]
    return encode(header, events)


def _inspect_generated_events(header, events):
    if not events or header[8:10] != b"\0\0" or events[0].data != b"24.2.99.4720\x00":
        raise ValueError("Inspector supports the generated 24.2.99 layout only")
    bpm = events[index(events, 156)].number / 1000
    meter = [events[index(events, 17)].number, events[index(events, 18)].number]
    return _inspect_score(header, events, CLIP_SIZE, bpm, meter)


def inspect_generated(path):
    return _inspect_generated_events(*read_events(path))


def inspect_saved_layout(path):
    """Inspect a generated file or the fingerprinted FL 26.1.7 native project family."""
    from .native_fl26_events import project_timing, read_native

    # Version dispatch is only a candidate check. The native reader verifies both prefix fingerprints.
    version_record = b"\xc7\x0c26.1.7.5654\x00"
    with Path(path).open("rb") as stream:
        stream.seek(22)
        native_candidate = stream.read(len(version_record)) == version_record
    if not native_candidate:
        return inspect_generated(path)
    header, events = read_native(path)
    if header[8:10] != b"\0\0":
        raise ValueError("Expected a native FL Studio song")
    bpm, meter = project_timing(events)
    state = _inspect_score(header, events, 88, bpm, meter)
    state["selected_pattern"] = events[1].number
    return state


def _inspect_score(header, events, clip_size, bpm, meter):
    pattern, channel, active_plugin = None, None, None
    notes, names, assets, plugins, curves, links, items = {}, {}, [], [], [], [], []
    for e in events:
        if e.id == 64:
            channel, active_plugin = e.number, None
        elif e.id in (99, 236):
            channel, active_plugin = None, None
        elif e.id == 201 and channel is not None:
            active_plugin = e.data.decode("utf-16-le").rstrip("\x00")
        elif e.id == 203 and channel is not None and active_plugin:
            plugins.append(
                {
                    "channel": channel,
                    "internal_name": active_plugin,
                    "name": e.data.decode("utf-16-le").rstrip("\x00"),
                }
            )
            active_plugin = None
        elif e.id == 196:
            assets.append(e.data.decode("utf-16-le").rstrip("\x00"))
        elif e.id == 65:
            pattern = e.number
        elif e.id == 193:
            names[pattern] = e.data.decode("utf-16-le").rstrip("\x00")
        elif e.id == 224:
            if len(e.data) % NOTE.size:
                raise ValueError(f"Pattern note record must be {NOTE.size} bytes")
            notes[pattern] = [
                {
                    "tick": n[0],
                    "channel": n[2],
                    "duration": n[3],
                    "pitch": n[4],
                    "velocity_raw": n[11],
                }
                for n in NOTE.iter_unpack(e.data)
            ]
        elif e.id == 227:
            links.append(e.data.hex())
        elif e.id == 234:
            count = struct.unpack_from("<I", e.data, 17)[0]
            rows = [
                struct.unpack_from("<ddfI", e.data, 21 + i * 24) for i in range(count)
            ]
            curves.append(
                {
                    "channel": channel,
                    "points": rows,
                    "quarter_beats": sum(r[0] for r in rows),
                }
            )
        elif e.id == 233:
            if len(e.data) % clip_size:
                raise ValueError("Unknown Playlist layout")
            for i in range(0, len(e.data), clip_size):
                start, base, item, length, lane = struct.unpack_from(
                    "<IHHIH", e.data, i
                )
                items.append(
                    {
                        "start": start,
                        "length": length,
                        "lane": 500 - lane,
                        "kind": "pattern" if item > base else "channel",
                        "id": item - base if item > base else item,
                    }
                )
    return {
        "provenance": "saved_file",
        "ppq": int.from_bytes(header[12:14], "little"),
        "bpm": bpm,
        "time_signature": meter,
        "patterns": names,
        "notes": notes,
        "playlist": items,
        "assets": assets,
        "plugins": plugins,
        "automation": curves,
        "links": links,
    }


def _verify_generated_channels(events: list[Event]) -> None:
    for track, (name, channel) in enumerate(CHANNELS.items(), start=1):
        saved = block(events, channel)
        level_fields = [(i, event.data) for i, event in enumerate(saved) if event.id == CHANNEL_LEVELS]
        if len(level_fields) != 1:
            raise RuntimeError(f"Native project readback has invalid {name} channel pitch")
        levels_index, levels = level_fields[0]
        if (
            len(levels) < CHANNEL_PITCH_OFFSET + CHANNEL_PITCH_CENTS.size
            or CHANNEL_PITCH_CENTS.unpack_from(levels, CHANNEL_PITCH_OFFSET) != (0,)
        ):
            raise RuntimeError(f"Native project readback has invalid {name} channel pitch")
        routes = [(i, event.number) for i, event in enumerate(saved) if event.id == CHANNEL_MIXER_ROUTE]
        if routes != [(levels_index - 1, track)]:
            raise RuntimeError(f"Native project readback has invalid {name} mixer routing")


def generate(folder, kind="loop", seed=17):
    return build_score(folder, house_plan(kind=kind, seed=seed, ppq=PPQ), seed)


def build_score(folder, plan, seed, kit=None):
    folder = generated_project_folder(folder)
    if folder.exists():
        raise FileExistsError("Choose a new project directory")
    folder.parent.mkdir(exist_ok=True, parents=True)
    stage = Path(tempfile.mkdtemp(prefix="fl-build-", dir=folder.parent))
    try:
        patterns, placements = house_patterns(plan)
        if kit is None:
            samples(stage, seed)
        else:
            seconds = video_timing(plan)["score_seconds"]
            for role, path in kit.items():
                info = sf.info(path)
                if info.format != "WAV" or info.channels not in (1, 2) or not info.frames:
                    raise ValueError(f"Expected a mono or stereo WAV for {role}")
                if role in ("Bass", "Chord") and abs(info.duration - seconds) > .001:
                    raise ValueError(f"{role} bed must span {seconds:.6f} seconds")
                shutil.copyfile(path, stage / (role + ".wav"))
        project = stage / ("House.flp" if kit is None else "DnB.flp")
        project.write_bytes(compile_events(plan, folder, (patterns, placements)))
        header, events = read_events(project)
        actual = _inspect_generated_events(header, events)
        _verify_generated_channels(events)
        clips = [row for row in actual["playlist"] if row["kind"] == "pattern"]
        saved = actual["notes"]
        if (
            actual["patterns"] != {pid: p["name"] for pid, p in patterns.items()}
            or set(saved) != set(patterns)
            or [(p["id"], p["start"], p["length"], p["lane"] - 1) for p in clips]
            != [(p["id"], p["start"], p["length"], p["lane"]) for p in placements]
        ):
            raise RuntimeError("Native project readback disagrees with the pattern layout")
        timeline = sorted(
            (
                clip["start"] + n["tick"], n["channel"], n["duration"],
                n["pitch"], n["velocity_raw"],
            )
            for clip in clips
            for n in saved[clip["id"]]
        )
        expected = sorted(
            (n["start"], CHANNELS[role], n["duration"], n["pitch"], round(n["velocity"] * 128))
            for role, notes in plan["tracks"].items()
            for n in notes
        )
        if (
            timeline != expected
            or actual["automation"][0]["quarter_beats"] != 32
        ):
            raise RuntimeError(
                "Native project readback disagrees with the score or envelope plan"
            )
        summary = {
            "project": str(folder / project.name),
            "source": "saved_file",
            "notes": len(timeline),
            "saved_notes": sum(map(len, saved.values())),
            "bars": plan["bars"],
            "timing": video_timing(plan),
            "patterns": len(actual["patterns"]),
            "pattern_inventory": pattern_inventory(patterns, placements),
            "playlist_clips": len(actual["playlist"]),
            "seed": seed,
            "host_reopen": "unverified",
            "sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
            "asset_sha256": {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(stage.glob("*.wav"))
            },
        }
        for name, obj in (
            ("structure", {"plan": plan["sections"], "state": actual}),
            (
                "plugins",
                {
                    "plugins": actual["plugins"],
                    "native_cutoff_link_hex": actual["links"],
                    "envelopes": actual["automation"],
                },
            ),
            ("build", summary),
        ):
            (stage / (name + ".json")).write_text(
                json.dumps(obj, indent=2, allow_nan=False), encoding="utf-8"
            )
        stage.rename(folder)
        return summary
    finally:
        if stage.exists():
            shutil.rmtree(stage)
