"""Bounded mixer reads and compare-before-write batches on FL's controller thread."""

import math

import channels
import mixer
import plugins


class MixerError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.details = code, details or {}


def require(test, message):
    if not test:
        raise MixerError("INVALID_ARGUMENT", message)


def index(value, top):
    require(type(value) is int and 0 <= value <= top, "Index outside the current mixer or channel rack")
    return value


def numeric(value, low=0):
    require(type(value) in (int, float) and low <= value <= 1, "Invalid normalized mixer value")
    return value


def plugin(index, slot):
    if not plugins.isValid(index, slot, True):
        return None
    return plugins.getPluginName(index, slot, 0, True)


def send(source, destination):
    # A zero-level send can carry a sidechain. Only None means disconnected.
    if mixer.getRouteSendActive(source, destination):
        return mixer.getRouteToLevel(source, destination)
    return None


def snapshot(tracks, mixer_info):
    top = mixer.getTrackCount()
    require(type(tracks) is list and 1 <= len(tracks) <= 8, "Read 1..8 mixer tracks at a time")
    items = []
    for track in tracks:
        index(track, top)
        strip = mixer_info(track)
        db = mixer.getTrackVolume(track, 1)
        strip.update(volume_db=db if math.isfinite(db) else None, color=mixer.getTrackColor(track),
                     effects=bool(mixer.isTrackSlotsEnabled(track)), armed=bool(mixer.isTrackArmed(track)),
                     mute_locked=bool(mixer.isTrackMuteLock(track)), slots=[], sends=[])
        for slot in range(10):
            name = plugin(track, slot)
            if name is not None:
                strip["slots"].append({"slot": slot, "plugin": name, "mix": mixer.getPluginMixLevel(track, slot)})
        if track:
            for dest in range(top + 1):
                if dest == track:
                    continue
                level = send(track, dest)
                if level is not None:
                    strip["sends"].append({"destination": dest, "level": level})
        items.append(strip)
    return {"items": items, "insert_count": top}


def controls():
    return {"volume": (mixer.getTrackVolume, mixer.setTrackVolume),
            "pan": (mixer.getTrackPan, mixer.setTrackPan),
            "stereo": (mixer.getTrackStereoSep, mixer.setTrackStereoSep),
            "mute": (mixer.isTrackMuted, mixer.muteTrack),
            "name": (mixer.getTrackName, mixer.setTrackName),
            "color": (mixer.getTrackColor, mixer.setTrackColor),
            "effects": (mixer.isTrackSlotsEnabled, mixer.enableTrackSlots)}


def inspect(change):
    require(type(change) is dict and "value" in change, "Every edit needs a value")
    kind, wanted = change.get("control"), change["value"]
    top = mixer.getTrackCount()
    fields = {"control", "value", "track"}
    if kind == "channel":
        require(set(change) == {"control", "channel", "value"}, "Channel edits require channel and value only")
        channel = index(change["channel"], channels.channelCount(True) - 1)
        index(wanted, top)
        old = channels.getTargetFxTrack(channel, True)
        index(old, top)
        return old, [channels.getChannelName(channel, True), mixer.getTrackName(old), mixer.getTrackName(wanted)]
    track = index(change.get("track"), top)
    target = [mixer.getTrackName(track)]
    if kind == "send":
        fields.add("destination")
        dest = index(change.get("destination"), top)
        require(track and dest != track, "Send from an insert to a different track")
        if wanted is not None:
            numeric(wanted)
        old = send(track, dest)
        target.append(mixer.getTrackName(dest))
    elif kind == "slot_mix":
        fields.add("slot")
        slot = index(change.get("slot"), 9)
        numeric(wanted)
        name = plugin(track, slot)
        if name is None:
            raise MixerError("EMPTY_SLOT", "The requested effect slot is empty")
        target.append(name)
        old = mixer.getPluginMixLevel(track, slot)
    else:
        table = controls()
        require(kind in table, "Unsupported mixer control")
        old = table[kind][0](track)
        if kind in ("mute", "effects"):
            require(type(wanted) is bool, "Mute and effects require booleans")
            old = bool(old)
            if kind == "mute" and old != wanted and mixer.isTrackMuteLock(track):
                raise MixerError("MUTE_LOCKED", "The track's mute is locked")
            if kind == "effects":
                target.extend(plugin(track, i) for i in range(10))
        elif kind == "name":
            require(type(wanted) is str and len(wanted) <= 128 and not any(ord(c) < 32 for c in wanted),
                    "Use a track name of at most 128 printable characters")
        elif kind == "color":
            require(type(wanted) is int and -(2**31) <= wanted < 2**31, "Use a signed FL track color integer")
        else:
            numeric(wanted, -1 if kind != "volume" else 0)
    require(set(change) == fields, "Unexpected fields in mixer edit")
    return old, target


def check_routes(edits):
    # Only traverse paths downstream of a newly connected edge, including other edits.
    proposed = {(c["track"], c["destination"]): c["value"] for c in edits if c["control"] == "send"}
    cache = {}
    for (source, dest), value in proposed.items():
        if value is None or not dest or mixer.getRouteSendActive(source, dest):
            continue
        pending, seen = [dest], set()
        while pending:
            track = pending.pop()
            if track == source:
                raise MixerError("ROUTING_CYCLE", "Proposed send would create a feedback path",
                                 {"source": source, "destination": dest})
            if track in seen:
                continue
            seen.add(track)
            if track not in cache:
                targets = []
                for sink in range(1, mixer.getTrackCount() + 1):
                    if track == sink:
                        continue
                    pair = track, sink
                    active = proposed[pair] is not None if pair in proposed else mixer.getRouteSendActive(*pair)
                    if active:
                        targets.append(sink)
                cache[track] = targets
            pending.extend(cache[track])


def plan(changes):
    require(type(changes) is list and 1 <= len(changes) <= 32, "Supply 1..32 mixer edits")
    result, keys = [], set()
    for change in changes:
        old, target = inspect(change)
        key = (change["control"], change.get("track"), change.get("channel"), change.get("slot"),
               change.get("destination"))
        require(key not in keys, "Duplicate mixer target")
        keys.add(key)
        result.append({"change": change, "before": old, "target": target})
    check_routes(changes)
    return result


def set_value(change, value):
    kind, track = change["control"], change.get("track")
    if kind == "send":
        dest = change["destination"]
        active = bool(mixer.getRouteSendActive(track, dest))
        if active != (value is not None):
            mixer.setRouteTo(track, dest, int(value is not None), True)
        if value is not None:
            mixer.setRouteToLevel(track, dest, value)
    elif kind == "slot_mix":
        mixer.setPluginMixLevel(track, change["slot"], value)
    elif kind == "channel":
        channels.setTargetFxTrack(change["channel"], value, True)
    else:
        controls()[kind][1](track, value)


def matches(actual, expected):
    if type(expected) is float and type(actual) in (float, int):
        return abs(actual - expected) <= 0.0001
    return actual == expected


def apply(changes, expected):
    rows = plan(changes)
    if rows != expected:
        raise MixerError("STALE_MIXER", "Mixer values or target identities changed. Preview again.")
    # Disconnect first so re-routing never creates a transient cycle.
    ordered = sorted(rows, key=lambda r: r["change"]["value"] is not None)
    attempted = []
    try:
        for row in ordered:
            change = row["change"]
            if row["before"] == change["value"]:
                continue
            attempted.append(row)
            set_value(change, change["value"])
        # Recheck the entire batch after all writes, including linked tracks.
        reverse = []
        for row in rows:
            change = row["change"]
            observed, _ = inspect(change)
            if not matches(observed, change["value"]):
                raise MixerError("VERIFICATION_FAILED", "Mixer readback differs from the requested value",
                                 {"change": change, "observed": observed})
            reverse.append(dict(change, value=row["before"]))
        inverse = plan(reverse)
    except Exception as exc:
        for row in reversed(attempted):
            try:
                set_value(row["change"], row["before"])
            except Exception:
                pass  # The independent readback below decides which values recovered.
        unresolved = []
        for row in rows:
            try:
                if matches(inspect(row["change"])[0], row["before"]):
                    continue
            except Exception:
                pass
            unresolved.append(row["change"])
        raise MixerError("MIXER_EDIT_FAILED", str(exc), {
            "cause": getattr(exc, "code", "HOST_EXCEPTION"), "attempted": len(attempted),
            "rollback_verified": not unresolved, "unresolved": unresolved,
        })
    return {"status": "verified", "changed": len(attempted), "inverse": inverse}
