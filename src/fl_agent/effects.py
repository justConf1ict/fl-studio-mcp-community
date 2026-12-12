"""Atomic native FX-chain, sidechain and sampler edits for FLP 24.2.99.4720."""

from __future__ import annotations

import hashlib
import struct
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .arrangement import ProjectFile, publish_copy
from .flp_events import Event, encode, read_events, string
from .generator import templates
from .presets import _fst, _inspect_events, _preset_path, _scanned_plugin
from .projects import local

PARAM = struct.Struct("<4sBBHi")
SLOT_COORDINATES = struct.Struct("<II")
INSERT_BASE = 0x7000
INSERT_STRIDE = 64
MAX_EDITABLE_INSERT = 16
CURRENT_INSERT_ADDRESS = 0xED40
INSERT_ADDRESSES = {
    *(INSERT_BASE + INSERT_STRIDE * track for track in range(MAX_EDITABLE_INSERT + 1)),
    CURRENT_INSERT_ADDRESS,
}
INSERT_CONTROL_LIMITS = {
    192: ("volume", 0, 14000),
    193: ("pan", -6400, 6400),
    194: ("stereo separation", -64, 64),
}
EFFECTS = (
    "Fruity Parametric EQ 2",
    "Fruity Limiter",
    "Fruity Delay Bank",
    "Fruity Reeverb 2",
    "Fruity Love Philter",
    "Fruity Fast Dist",
    "Fruity Stereo Enhancer",
    "Patcher",
)
DUCKER = "Patcher/Compression/Sidechain input to low band.fst"
PLUGIN_FIELDS = (201, 212, 203, 155, 128, 41, 213)


def _preset_dir():
    basic, _ = templates()
    return basic.parents[3] / "Patches/Plugin presets/Effects"


def list_presets(effect=None):
    root = _preset_dir()
    if effect is not None and effect not in EFFECTS:
        raise ValueError("Unknown supported native effect")
    result = []
    for name in [effect] if effect else EFFECTS:
        matches = [root / DUCKER] if name == "Patcher" else sorted((root / name).rglob("*.fst"))
        result.extend(str(p.relative_to(root).as_posix()) for p in matches if p.is_file())
    return result


def _preset(key):
    root = _preset_dir()
    p = (root / key).resolve(strict=True)
    if not p.is_relative_to(root.resolve()) or p.suffix.lower() != ".fst":
        raise ValueError("Choose a factory effect preset from list_effect_presets")
    canonical = p.relative_to(root.resolve()).as_posix()
    plugin = canonical.split("/")[0]
    if plugin not in EFFECTS or (plugin == "Patcher" and canonical != DUCKER):
        raise ValueError("Unsupported effect or preset")
    header, events = read_events(p)
    if struct.unpack_from("<H", header, 8)[0] != 48:
        raise ValueError("Expected a native FST effect preset")
    before_plugin = next(i for i, e in enumerate(events) if e.id == 201)
    payload = events[before_plugin:]
    if any(e.id not in PLUGIN_FIELDS for e in payload) or sum(e.id == 213 for e in payload) != 1:
        raise ValueError("Unsupported preset layout")
    raw = payload[0].data
    codec = "utf-16-le" if len(raw) > 1 and raw[1] == 0 else "ascii"
    if raw.decode(codec).rstrip("\0") != plugin:
        raise ValueError("Preset effect identity disagrees with its factory directory")
    if codec == "ascii":
        # Older native FSTs store ANSI names and wrapper state from obsolete hosts.
        # Use a current wrapper from the same plugin in the fingerprinted factory FLP.
        _, reference = templates()
        _, donor = read_events(reference)
        mixer = next(i for i, e in enumerate(donor) if e.id == 236)
        a = next(
            (
                i
                for i in range(mixer, len(donor))
                if donor[i].id == 201 and donor[i].data.decode("utf-16-le").rstrip("\0") == plugin
            ),
            None,
        )
        if a is None:
            raise ValueError("No compatible factory wrapper for this legacy preset")
        b = next(i for i in range(a, len(donor)) if donor[i].id == 98)
        state = next(e for e in payload if e.id == 213)
        payload = [state if e.id == 213 else e for e in donor[a:b] if e.id != 203]
    return payload


def _position_effect_payload(payload: list[Event], track: int, slot: int) -> list[Event]:
    if not payload:
        return []
    wrappers = [i for i, event in enumerate(payload) if event.id == 212]
    if len(wrappers) != 1 or len(payload[wrappers[0]].data) < SLOT_COORDINATES.size:
        raise ValueError("Missing or invalid effect slot coordinates")
    index = wrappers[0]
    suffix = payload[index].data[SLOT_COORDINATES.size:]
    positioned = Event(212, SLOT_COORDINATES.pack(track, slot) + suffix)
    return [*payload[:index], positioned, *payload[index + 1:]]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Slot(Edit):
    track: int = Field(ge=0, le=MAX_EDITABLE_INSERT)
    slot: int = Field(ge=0, le=9)


class Load(Slot):
    op: Literal["load"]
    preset: str


class LoadVST(Slot):
    op: Literal["load_vst_effect"]
    preset: str
    require_program: bool = False


class Bypass(Slot):
    op: Literal["bypass"]
    bypass: bool


class Swap(Slot):
    op: Literal["swap"]
    other_slot: int = Field(ge=0, le=9)


class Sidechain(Slot):
    op: Literal["sidechain"]
    source_track: int = Field(ge=1, le=MAX_EDITABLE_INSERT)


class Fader(Edit):
    op: Literal["fader"]
    track: int = Field(ge=0, le=MAX_EDITABLE_INSERT)
    raw_value: int = Field(
        ge=0, le=12800, description="Native saved fader units; 12800 is factory unity."
    )


class ReplaceSample(Edit):
    op: Literal["sample"]
    channel_id: int = Field(ge=0, le=65535)
    path: str


EffectEdit = Annotated[
    Load | LoadVST | Bypass | Swap | Sidechain | Fader | ReplaceSample, Field(discriminator="op")
]


class MixerFile:
    def __init__(self, header, events):
        self.header, self.events = header, list(events)
        self.vst_inputs = []
        if (
            events[0].data != b"24.2.99.4720\0"
            or struct.unpack_from("<H", header, 8)[0] != 0
            or sum(e.id == 225 for e in events) != 1
        ):
            raise ValueError("Unsupported FLP revision or mixer parameter layout")
        payload = next(e.data for e in events if e.id == 225)
        if len(payload) % PARAM.size:
            raise ValueError("Incomplete mixer parameter record")
        self.params = list(PARAM.iter_unpack(payload))
        self._validate_insert_controls()

    def _validate_insert_controls(self):
        for _, key, sub, address, value in self.params:
            if sub == 31 and address in INSERT_ADDRESSES and key in INSERT_CONTROL_LIMITS:
                name, minimum, maximum = INSERT_CONTROL_LIMITS[key]
                if not minimum <= value <= maximum:
                    raise ValueError(
                        f"Mixer {name} at {address:#06x} must be in {minimum}..{maximum}, got {value}"
                    )

    def _track(self, track):
        starts = [i for i, e in enumerate(self.events) if e.id == 236]
        if not 0 <= track < len(starts) - 1 or track > MAX_EDITABLE_INSERT:
            raise ValueError("Insert unavailable; special current insert is excluded")
        return starts[track], starts[track + 1]

    def _slot(self, track, slot):
        a, b = self._track(track)
        ends = [i for i in range(a + 1, b) if self.events[i].id == 98]
        if [self.events[i].number for i in ends] != list(range(10)):
            raise ValueError("Unrecognized effect slot order")
        left, right = (ends[slot - 1] + 1 if slot else a + 1), ends[slot]
        if any(e.id not in PLUGIN_FIELDS for e in self.events[left:right]):
            raise ValueError("Unrecognized slot state")
        return left, right

    def _guard_addresses(self, addresses, exact=False):
        def matches(addr):
            return (addr if exact else addr >> 16) in addresses

        for e in self.events:
            if e.id == 227 and (
                len(e.data) < 12 or matches(struct.unpack_from("<I", e.data, 8)[0])
            ):
                raise ValueError("Target has an existing remote link or an unrecognized controller")
            if e.id == 216 and (
                len(e.data) % 12
                or any(
                    matches(struct.unpack_from("<I", e.data, i + 4)[0])
                    for i in range(0, len(e.data), 12)
                )
            ):
                raise ValueError("Target has saved initialized controls")
            if e.id == 223 and e.data:
                raise ValueError(
                    "Pattern event automation needs host-aware remapping before mixer edits"
                )

    def _param(self, k, sub, address, value=None):
        ids = [i for i, (_, a, b, c, _) in enumerate(self.params) if (a, b, c) == (k, sub, address)]
        if len(ids) != 1:
            raise ValueError("Mixer parameter missing or ambiguous")
        i = ids[0]
        if value is not None:
            self.params[i] = (*self.params[i][:4], value)
        return self.params[i][4]

    def _routing(self, track):
        a, b = self._track(track)
        ids = [i for i in range(a, b) if self.events[i].id == 235]
        if len(ids) != 1:
            raise ValueError("Missing or ambiguous insert routing")
        return ids[0], self.events[ids[0]].data

    def apply(self, edit):
        if isinstance(edit, ReplaceSample):
            p = local(edit.path)
            if p.suffix.lower() not in (".wav", ".aif", ".aiff", ".flac"):
                raise ValueError("Use a workspace WAV, AIFF or FLAC")
            import soundfile as sf

            with sf.SoundFile(p) as audio:
                if not audio.frames or not len(audio.read(min(audio.frames, 4096))):
                    raise ValueError("Audio sample cannot be decoded")
            starts = [
                i for i, e in enumerate(self.events) if e.id == 64 and e.number == edit.channel_id
            ]
            if len(starts) != 1:
                raise ValueError("Sampler channel absent or ambiguous")
            a = starts[0]
            b = next(i for i in range(a + 1, len(self.events)) if self.events[i].id in (64, 65, 99))
            kinds = [e.number for e in self.events[a:b] if e.id == 21]
            paths = [i for i in range(a, b) if self.events[i].id == 196]
            if kinds != [0] or len(paths) != 1:
                raise ValueError("Choose an existing Sampler channel with an explicit asset path")
            self.events[paths[0]] = string(196, str(p))
            return
        base = INSERT_BASE + INSERT_STRIDE * edit.track
        self._track(edit.track)
        if isinstance(edit, Fader):
            self._guard_addresses({(base << 16) | 0x1FC0}, exact=True)
            self._param(192, 31, base, edit.raw_value)
            return
        addr = base + edit.slot
        self._guard_addresses({addr})
        a, b = self._slot(edit.track, edit.slot)
        if isinstance(edit, LoadVST):
            if a != b:
                raise ValueError("Choose an empty effect slot")
            fst = _preset_path(edit.preset, "Effects")
            events, identity = _fst(fst, plugin_only=True)
            record = _scanned_plugin(fst, identity, "Effects")
            if edit.require_program and not identity["private_state_bytes"]:
                raise ValueError("A named effect program requires captured private plugin state")
            start = next(i for i, e in enumerate(events) if e.id == 201)
            payload = events[start:]
            if any(e.id not in PLUGIN_FIELDS for e in payload) or any(
                e.id not in (199, 159, 28, 37) for e in events[:start]
            ):
                raise ValueError("Unsupported Fruity Wrapper effect preset layout")
            self.events[a:b] = _position_effect_payload(payload, edit.track, edit.slot)
            self._param(0, 31, addr, 1)
            self.vst_inputs.append(
                {
                    "track": edit.track,
                    "initial_slot": edit.slot,
                    "scan_record": str(record),
                    "preset": str(fst),
                    **identity,
                }
            )
            return
        if isinstance(edit, (Load, Sidechain)):
            if a != b:
                raise ValueError("Choose an empty effect slot")
            if isinstance(edit, Sidechain):
                if edit.source_track == edit.track or edit.track == 0:
                    raise ValueError("Use distinct non-master source and destination inserts")
                route_i, routes = self._routing(edit.source_track)
                if routes != b"\x01" or self._routing(edit.track)[1] != b"\x01":
                    raise ValueError("Both inserts must have simple master-only routing")
                track_count = min(MAX_EDITABLE_INSERT + 1, sum(e.id == 236 for e in self.events) - 1)
                for track in range(1, track_count):
                    if track != edit.source_track and any(
                        dst == edit.track and flag
                        for dst, flag in enumerate(self._routing(track)[1])
                    ):
                        raise ValueError(
                            "Destination already has another input; sidechain selector ambiguous"
                        )
                source_addr = INSERT_BASE + INSERT_STRIDE * edit.source_track
                if any(
                    (k, sub, adr) == (edit.track, 32, source_addr)
                    for _, k, sub, adr, _ in self.params
                ):
                    raise ValueError("Existing send amount would conflict")
                self._guard_addresses({source_addr << 16 | 0x2000 | edit.track}, exact=True)
                self.events[route_i] = Event(235, routes + bytes(edit.track - 1) + b"\x01")
                self.params.append((bytes(4), edit.track, 32, source_addr, 0))
            key = DUCKER if isinstance(edit, Sidechain) else edit.preset
            self.events[a:b] = _position_effect_payload(_preset(key), edit.track, edit.slot)
            self._param(0, 31, addr, 1)
        elif isinstance(edit, Bypass):
            if a == b:
                raise ValueError("Cannot bypass an empty slot")
            self._param(0, 31, addr, int(not edit.bypass))
        elif isinstance(edit, Swap):
            if edit.other_slot == edit.slot:
                raise ValueError("Choose distinct slots")
            self._guard_addresses({base + edit.other_slot})
            c, d = self._slot(edit.track, edit.other_slot)
            if a == b and c == d:
                raise ValueError("Both slots are empty")
            moved_to_slot = _position_effect_payload(self.events[c:d], edit.track, edit.slot)
            moved_to_other = _position_effect_payload(self.events[a:b], edit.track, edit.other_slot)
            replacements = [(a, b, moved_to_slot), (c, d, moved_to_other)]
            for start, stop, replacement in sorted(replacements, reverse=True):
                self.events[start:stop] = replacement
            for key in (0, 1):
                first = self._param(key, 31, addr)
                second = self._param(key, 31, base + edit.other_slot)
                self._param(key, 31, addr, second)
                self._param(key, 31, base + edit.other_slot, first)

    def finish(self):
        self._validate_insert_controls()
        p = next(i for i, e in enumerate(self.events) if e.id == 225)
        self.events[p] = Event(225, b"".join(PARAM.pack(*row) for row in self.params))
        return encode(self.header, self.events)

    def describe(self, track):
        base = INSERT_BASE + INSERT_STRIDE * track
        slots = []
        for slot in range(10):
            a, b = self._slot(track, slot)
            payload = self.events[a:b]
            name = next(
                (e.data.decode("utf-16-le").rstrip("\0") for e in payload if e.id == 201), None
            )
            if name is not None:
                state = next(e.data for e in payload if e.id == 213)
                slots.append(
                    {
                        "slot": slot,
                        "plugin": name,
                        "enabled": bool(self._param(0, 31, base + slot)),
                        "state_sha256": hashlib.sha256(state).hexdigest(),
                    }
                )
                if name.casefold() == "fruity wrapper":
                    try:
                        slots[-1]["wrapped_plugin"] = _inspect_events(payload)
                    except (ValueError, UnicodeError, struct.error):
                        slots[-1]["wrapped_plugin"] = {"identification": "unsupported_layout"}
        routes = [] if track == 0 else [i for i, on in enumerate(self._routing(track)[1]) if on]
        return {
            "track": track,
            "slots": slots,
            "routes": routes,
            "fader_raw": self._param(192, 31, base),
            "explicit_send_values": {
                k: value for _, k, sub, addr, value in self.params if sub == 32 and addr == base
            },
        }


def _read(source):
    source = local(source)
    project = ProjectFile.read(source)
    events = [Event(e.key, e.data) for e in project.events]
    return source, project, MixerFile(project.header[:14], events)


def apply_edits(source, destination, expected_sha256, edits, dry_run=True):
    src, project, mixer = _read(source)
    dest = local(destination, existing=False)
    if dest.parent != src.parent or dest == src or dest.suffix.lower() != ".flp":
        raise ValueError("Choose a new sibling .flp so relative assets keep resolving")
    if expected_sha256 != project.digest or not 1 <= len(edits) <= 64:
        raise ValueError("Stale project or invalid batch length")
    from pydantic import TypeAdapter

    batch = TypeAdapter(list[EffectEdit]).validate_python(edits)
    tracks = set()
    for edit in batch:
        mixer.apply(edit)
        if isinstance(edit, Sidechain):
            tracks.add(edit.source_track)
        if not isinstance(edit, ReplaceSample):
            tracks.add(edit.track)
    raw = mixer.finish()
    checked = ProjectFile(raw)
    reader = MixerFile(checked.header[:14], [Event(e.key, e.data) for e in checked.events])
    after = [reader.describe(t) for t in sorted(tracks)]
    if reader.events != mixer.events or any(
        reader.describe(t) != mixer.describe(t) for t in tracks
    ):
        raise ValueError("Mixer state readback mismatch")
    if not dry_run:
        publish_copy(src, dest, raw, expected_sha256)
    return {
        "source": "offline_preview" if dry_run else "saved_flp",
        "sha256": checked.digest,
        "output": None if dry_run else str(dest),
        "inserts": after,
        "operations": len(batch),
        "host_reopened": False,
        "vst_inputs": mixer.vst_inputs,
    }


def register(tool):
    @tool
    def list_effect_presets(effect: str | None = None) -> dict:
        """List installed factory FST candidates. Loading verifies native identity and saved wrapper layout."""
        return {"source": "local_factory_files", "presets": list_presets(effect)}

    @tool
    def inspect_saved_effects(source: str, track: int) -> dict:
        """Read occupied native mixer slots, bypass, state hashes, sends and saved raw fader."""
        _, project, mixer = _read(source)
        return dict(source="saved_flp", sha256=project.digest, **mixer.describe(track))

    @tool
    def edit_saved_mix(
        source: str,
        destination: str,
        expected_sha256: str,
        edits: list[EffectEdit],
        dry_run: bool = True,
    ) -> dict:
        """Apply native presets or scanned VST effect FSTs, slot swaps, bypass, faders, samples or sidechain on a copy."""
        return apply_edits(source, destination, expected_sha256, edits, dry_run)

    @tool
    def setup_saved_sidechain(
        source: str,
        destination: str,
        expected_sha256: str,
        source_track: int,
        destination_track: int,
        slot: int,
        dry_run: bool = True,
    ) -> dict:
        """Add a zero-gain sidechain send and factory low-band Patcher dynamics preset to clean inserts."""
        return apply_edits(
            source,
            destination,
            expected_sha256,
            [
                Sidechain(
                    op="sidechain", track=destination_track, slot=slot, source_track=source_track
                )
            ],
            dry_run,
        )
