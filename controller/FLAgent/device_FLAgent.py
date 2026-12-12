# name=FL Studio Agent
"""FL Studio controller. FL imports this file and calls OnSysEx on its main thread."""

import time

import channels
import device
import general
import midi
import mixer
import patterns
import playlist
import plugins
import transport
import ui

import fl_agent_protocol as wire
import fl_agent_mixer as scenes


class Fault(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise Fault("INVALID_ARGUMENT", "%s must be an integer from %d to %d" % (name, low, high))
    return value


def number(value, low, high, name):
    if type(value) not in (float, int) or not low <= value <= high:
        raise Fault("INVALID_ARGUMENT", "%s must be a number from %s to %s" % (name, low, high))
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise Fault("INVALID_ARGUMENT", "%s must be true or false" % name)
    return value


def label(value, name):
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise Fault("INVALID_ARGUMENT", "%s must be a non-empty string of at most 256 characters" % name)
    return value


def require_version(minimum):
    if general.getVersion() < minimum:
        raise Fault("API_VERSION", "Operation requires MIDI scripting API %s+" % minimum)


def verified(actual, wanted, tolerance=0):
    matches = actual == wanted if tolerance == 0 else abs(actual - wanted) <= tolerance
    if not matches:
        raise Fault("VERIFICATION_FAILED", "FL Studio readback differs from the requested value",
                    {"requested": wanted, "observed": actual})
    return actual


def paged(args, size, read, start=0, keep=None):
    offset = integer(args.get("offset", 0), 0, max(0, size), "offset")
    limit = integer(args.get("limit", 16), 1, 64, "limit")
    end = min(size, offset + limit)
    indices = range(start + offset, start + end)
    return {"items": [read(i) for i in indices if keep is None or keep(i)],
            "next_offset": end if end < size else None, "scan_size": size}


def tempo_bpm():
    # FL's raw event representation (mode 0) is millibeats per minute.
    return mixer.getCurrentTempo(0) / 1000.0


def timing():
    return {"bpm": tempo_bpm(), "ppq": general.getRecPPQ(),
            "rec_ppb": general.getRecPPB(), "time_signature": None,
            "unavailable": ["time_signature", "tempo_map"]}


def transport_state():
    return {"playing": bool(transport.isPlaying()), "recording": bool(transport.isRecording()),
            "mode": "song" if transport.getLoopMode() else "pattern",
            "position_ticks": int(transport.getSongPos(midi.SONGLENGTH_ABSTICKS)),
            "bpm": tempo_bpm()}


def channel_info(index):
    return {"index": index, "name": channels.getChannelName(index, True),
            "type": channels.getChannelType(index, True), "track": channels.getTargetFxTrack(index, True)}


def pattern_info(index):
    return {"index": index, "name": patterns.getPatternName(index), "length_beats": patterns.getPatternLength(index)}


def mixer_info(index):
    return {"index": index, "name": mixer.getTrackName(index), "volume": mixer.getTrackVolume(index),
            "pan": mixer.getTrackPan(index), "stereo": mixer.getTrackStereoSep(index),
            "mute": bool(mixer.isTrackMuted(index)), "solo": bool(mixer.isTrackSolo(index))}


def meter_snapshot(args):
    tracks = args.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= 16:
        raise Fault("INVALID_ARGUMENT", "Choose 1 to 16 distinct mixer tracks; Master is 0")
    top = mixer.getTrackCount()
    for track in tracks:
        integer(track, 0, top, "track")
    if len(set(tracks)) != len(tracks):
        raise Fault("INVALID_ARGUMENT", "Mixer tracks must be distinct")
    return {"host_time": time.monotonic(), "meter_update": _meter_update,
            "playing": bool(transport.isPlaying()), "song_mode": bool(transport.getLoopMode()),
            "position_ticks": int(transport.getSongPos(midi.SONGLENGTH_ABSTICKS)),
            "tracks": tracks, "lr": [[mixer.getTrackPeaks(t, midi.PEAK_L),
                                       mixer.getTrackPeaks(t, midi.PEAK_R)] for t in tracks]}


def playlist_info(index):
    return {"index": index, "name": playlist.getTrackName(index), "mute": bool(playlist.isTrackMuted(index))}


def track_index(value):
    return integer(value, 0, mixer.getTrackCount(), "track")


def channel_index(value):
    return integer(value, 0, channels.channelCount(True) - 1, "channel")


def pattern_index(value):
    return integer(value, 1, patterns.patternMax(), "pattern")


def plugin_address(args):
    slot = integer(args.get("slot", -1), -1, 9, "slot")
    index = (channel_index if slot == -1 else track_index)(args.get("index"))
    if not plugins.isValid(index, slot, True):
        raise Fault("PLUGIN_UNAVAILABLE", "No host-exposed plugin at this address")
    return index, slot


def param_info(index, slot, param):
    try:
        display = plugins.getParamValueString(param, index, slot, True) or None
    except (ValueError, RuntimeError):
        display = None
    return {"index": param, "name": plugins.getParamName(param, index, slot, True),
            "value": plugins.getParamValue(param, index, slot, True), "display": display}


def parameters(args):
    index, slot = plugin_address(args)
    page = paged(args, plugins.getParamCount(index, slot, True), lambda p: param_info(index, slot, p))
    page.update(index=index, slot=slot, plugin_name=plugins.getPluginName(index, slot, 0, True))
    return page


def inventory(args):
    # Page by physical addresses so empty slots and huge plugin collections are cheap to scan.
    n = channels.channelCount(True)
    def addr(i):
        return (i, -1) if i < n else divmod(i - n, 10)
    def read(i):
        idx, slot = addr(i)
        return {"index": idx, "slot": slot, "plugin_name": plugins.getPluginName(idx, slot, 0, True)}
    return paged(args, n + (mixer.getTrackCount() + 1) * 10, read,
                 keep=lambda i: plugins.isValid(*addr(i), True))


def project_state():
    return {"title": general.getProjectTitle(), "changed_flag": general.getChangedFlag(),
            "transport": transport_state(), "timing": timing(), "channel_count": channels.channelCount(True),
            "pattern_count": patterns.patternCount(), "current_pattern": patterns.patternNumber(),
            "selected_channel": channels.selectedChannel(1, 0, 1),
            "mixer_insert_count": mixer.getTrackCount(),
            "unavailable": ["project_file_path", "playlist_clip_positions", "automation_points", "piano_roll_notes"]}


def read(op, args):
    if op == "ping":
        return {"protocol": wire.VERSION, "api_version": general.getVersion(), "fl_version": ui.getVersion(),
                "ready": not _loading, "controller": "FL Studio Agent", "mixer_batches": 1}
    require_version(38)
    if op == "get_transport_state":
        return transport_state()
    if op == "get_project_timing":
        return timing()
    if op == "get_project_state":
        return project_state()
    if op == "get_channels":
        return paged(args, channels.channelCount(True), channel_info)
    if op == "get_patterns":
        return paged(args, patterns.patternMax(), pattern_info, 1, lambda i: not patterns.isPatternDefault(i))
    if op == "get_mixer_tracks":
        return paged(args, mixer.getTrackCount() + 1, mixer_info)
    if op == "get_mixer_snapshot":
        return scenes.snapshot(args.get("tracks"), mixer_info)
    if op == "get_mixer_plan":
        return {"edits": scenes.plan(args.get("changes"))}
    if op == "get_mixer_levels":
        return meter_snapshot(args)
    if op == "get_playlist":
        page = paged(args, 500, playlist_info, 1)
        page.update(unavailable=["clip_instances", "clip_positions"], scan_scope="first 500 track headers")
        return page
    if op in ("get_audio_assets", "get_automation_clips"):
        types = (0, 4) if op == "get_audio_assets" else (5,)
        page = paged(args, channels.channelCount(True), channel_info,
                     keep=lambda i: channels.getChannelType(i, True) in types)
        page.update(unavailable=["source_paths", "playlist_placements"] if op == "get_audio_assets"
                    else ["points", "target_links", "playlist_placements"])
        return page
    if op == "get_plugin_inventory":
        return inventory(args)
    if op == "get_plugin_parameters":
        return parameters(args)
    if op == "get_route":
        return read_route(track_index(args.get("source")), track_index(args.get("destination")))
    raise Fault("UNSUPPORTED", "Unknown read operation: %s" % op)


def write_parameters(args):
    index, slot = plugin_address(args)
    real_name = plugins.getPluginName(index, slot, 0, True)
    if real_name != label(args.get("plugin_name"), "plugin_name"):
        raise Fault("STALE_TARGET", "Plugin name has changed", {"observed": real_name})
    changes = args.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
        raise Fault("INVALID_ARGUMENT", "changes must contain 1 to 32 unique parameters")
    count = plugins.getParamCount(index, slot, True)
    planned = []
    seen = set()
    for change in changes:
        if not isinstance(change, dict):
            raise Fault("INVALID_ARGUMENT", "Expected a parameter change object")
        p = integer(change.get("index"), 0, count - 1, "parameter index")
        before = param_info(index, slot, p)
        if p in seen or before["name"] != label(change.get("name"), "parameter name"):
            raise Fault("STALE_TARGET", "Duplicate index or changed parameter name", {"observed": before})
        seen.add(p)
        if "expected_value" in change:
            wanted = number(change["expected_value"], 0, 1, "expected_value")
            if abs(wanted - before["value"]) > 0.0001:
                raise Fault("STALE_TARGET", "Parameter value changed", {"observed": before})
        planned.append((p, number(change.get("value"), 0, 1, "normalized value"), before["value"]))
    applied = []
    result = []
    try:
        for p, wanted, before in planned:
            applied.append((p, before))
            plugins.setParamValue(wanted, p, index, slot, 0, True)
        for p, wanted, before in planned:
            after = param_info(index, slot, p)
            verified(after["value"], wanted, 0.0001)
            result.append(after)
    except Exception as exc:
        failed = []
        for p, before in reversed(applied):
            try:
                plugins.setParamValue(before, p, index, slot, 0, True)
            except Exception:
                failed.append(p)
        for p, before in applied:
            try:
                verified(plugins.getParamValue(p, index, slot, True), before, 0.0001)
            except Exception:
                failed.append(p)
        raise Fault("BATCH_FAILED", str(exc), {"rollback": "partial" if failed else "verified",
                    "unrestored_indices": sorted(set(failed)), "cause": getattr(exc, "details", {})})
    return {"index": index, "slot": slot, "plugin_name": real_name, "parameters": result}


def read_route(source, dest):
    active = bool(mixer.getRouteSendActive(source, dest))
    return {"source_track": source, "destination": dest, "enabled": active,
            "level": mixer.getRouteToLevel(source, dest) if active else None}


def write(op, args, pmeflags):
    require_version(38)
    if _loading or not general.safeToEdit() or ui.isClosing() or ui.isInPopupMenu():
        raise Fault("HOST_BUSY", "FL Studio is loading, closing, or cannot safely accept edits")
    if op == "set_mixer_batch":
        return scenes.apply(args.get("changes"), args.get("expected"))
    if op == "set_tempo":
        bpm = number(args.get("bpm"), 10, 522, "bpm")
        # Match the native tempo event's millibeat units for reads and writes.
        general.processRECEvent(midi.REC_Tempo, round(bpm * 1000),
                                midi.REC_UpdateValue | midi.REC_UpdateControl)
        return {"bpm": verified(tempo_bpm(), bpm, 0.001)}
    if op == "set_transport":
        action = args.get("action")
        if action not in ("play", "pause", "stop"):
            raise Fault("INVALID_ARGUMENT", "action must be play, pause or stop")
        if action == "play" and not transport.isPlaying():
            transport.start()
        elif action == "pause" and transport.isPlaying():
            flags = midi.PME_System if pmeflags is None else pmeflags
            transport.globalTransport(midi.FPT_Play, 1, flags, midi.GT_Global)
        elif action == "stop":
            transport.stop()
        state = transport_state()
        verified(state["playing"], action == "play")
        return state
    if op == "set_mixer_track":
        index = track_index(args.get("track"))
        control = args.get("control")
        options = {"volume": (mixer.setTrackVolume, mixer.getTrackVolume, 0),
                   "pan": (mixer.setTrackPan, mixer.getTrackPan, -1),
                   "stereo": (mixer.setTrackStereoSep, mixer.getTrackStereoSep, -1),
                   "mute": (mixer.muteTrack, mixer.isTrackMuted, None),
                   "solo": (mixer.soloTrack, mixer.isTrackSolo, None)}
        if control not in options:
            raise Fault("INVALID_ARGUMENT", "Unknown mixer control")
        setter, getter, low = options[control]
        value = boolean(args.get("value"), control) if low is None else number(args.get("value"), low, 1, control)
        setter(index, value)
        return {"track": index, "control": control, "value": verified(getter(index), value, 0.0001)}
    if op == "assign_channel":
        idx, target = channel_index(args.get("channel")), track_index(args.get("track"))
        channels.setTargetFxTrack(idx, target, True)
        return {"channel": idx, "track": verified(channels.getTargetFxTrack(idx, True), target)}
    if op == "set_route":
        src, dst = track_index(args.get("source")), track_index(args.get("destination"))
        if src == 0 or src == dst:
            raise Fault("INVALID_ARGUMENT", "Source must be an insert distinct from destination")
        enabled = boolean(args.get("enabled"), "enabled")
        if "level" in args:
            level = number(args["level"], 0, 1, "level")
            if not enabled:
                raise Fault("INVALID_ARGUMENT", "A send level requires an enabled route")
        old = read_route(src, dst)
        if enabled and not old["enabled"]:
            scenes.check_routes([{"control": "send", "track": src, "destination": dst,
                                  "value": args.get("level", 1)}])
        try:
            mixer.setRouteTo(src, dst, int(enabled), True)
            verified(bool(mixer.getRouteSendActive(src, dst)), enabled)
            if "level" in args:
                mixer.setRouteToLevel(src, dst, level)
                verified(mixer.getRouteToLevel(src, dst), level, 0.0001)
        except Exception as exc:
            try:
                mixer.setRouteTo(src, dst, int(old["enabled"]), True)
                if old["enabled"]:
                    mixer.setRouteToLevel(src, dst, old["level"])
                restored = read_route(src, dst) == old
            except Exception:
                restored = False
            raise Fault("ROUTE_FAILED", str(exc), {"rollback_verified": restored})
        return read_route(src, dst)
    if op == "set_plugin_parameters_batch":
        return write_parameters(args)
    if op in ("create_pattern", "rename_pattern"):
        idx, name = pattern_index(args.get("pattern")), label(args.get("name"), "name")
        if op == "create_pattern" and not patterns.isPatternDefault(idx):
            raise Fault("TARGET_OCCUPIED", "Destination pattern is in use")
        patterns.setPatternName(idx, name)
        verified(patterns.getPatternName(idx), name)
        return pattern_info(idx)
    if op == "clone_pattern":
        require_version(43)
        src, dst = pattern_index(args.get("pattern")), pattern_index(args.get("destination"))
        if src == dst or patterns.isPatternDefault(src) or not patterns.isPatternDefault(dst):
            raise Fault("INVALID_TARGET", "Clone requires a used source and an empty destination")
        source_length = patterns.getPatternLength(src)
        patterns.clonePattern(src, dst)
        verified(bool(patterns.isPatternDefault(dst)), False)
        verified(patterns.getPatternLength(dst), source_length)
        return dict(pattern_info(dst), verification="destination exists and length matches")
    if op == "clear_pattern":
        require_version(44)
        idx = pattern_index(args.get("pattern"))
        if patterns.getPatternName(idx) != label(args.get("expected_name"), "expected_name"):
            raise Fault("STALE_TARGET", "Target pattern name changed")
        patterns.clearPattern(idx)
        verified(bool(patterns.isPatternDefault(idx)), True)
        return {"pattern": idx, "default": True}
    if op == "select_score":
        pat, chan = pattern_index(args.get("pattern")), channel_index(args.get("channel"))
        if patterns.isPatternDefault(pat):
            raise Fault("INVALID_TARGET", "Create or name the pattern before opening its score")
        patterns.jumpToPattern(pat)
        channels.selectOneChannel(chan, True)
        verified(patterns.patternNumber(), pat)
        verified(channels.selectedChannel(1, 0, 1), chan)
        ui.openEventEditor(channels.getRecEventId(chan, True) + midi.REC_Chan_PianoRoll, midi.EE_PR)
        return {"pattern": pat, "channel": chan, "score_open_requested": True}
    raise Fault("UNSUPPORTED", "Unknown write operation: %s" % op)


_session = str(time.time_ns())
_generation = 0
_loading = False
_received = wire.Receiver()
_replies = {}
_meter_update = 0


def OnInit():
    device.setHasMeters()


def OnUpdateMeters():
    global _meter_update
    _meter_update += 1


def OnProjectLoad(status):
    global _generation, _loading
    _generation += 1
    _loading = status != midi.PL_LoadOk
    _replies.clear()


def dispatch(req, flags):
    rid, op, args = req.get("id"), req.get("op"), req.get("args")
    base = {"id": rid, "v": wire.VERSION}
    token = "%s/%d" % (_session, _generation)
    mutation = False
    try:
        if req.get("v") != wire.VERSION:
            raise Fault("PROTOCOL_MISMATCH", "Incompatible bridge version")
        if not isinstance(rid, str) or not 1 <= len(rid) <= 100 or not isinstance(op, str) or not isinstance(args, dict):
            raise Fault("INVALID_ARGUMENT", "Malformed request envelope")
        mutation = op != "ping" and not op.startswith("get_")
        if mutation and args.get("expected_project") != token:
            raise Fault("STALE_PROJECT", "Project or controller session changed")
        if "expected_project" in args and args["expected_project"] != token:
            raise Fault("STALE_PROJECT", "Project or controller session changed")
        if rid in _replies:
            previous, result = _replies[rid]
            if previous != req:
                raise Fault("REQUEST_ID_CONFLICT", "Request ID was used with different arguments")
            # Return the original receipt and explicitly label its source.
            if result["ok"]:
                return dict(result, data=dict(result["data"], source="cached_receipt"))
            return result
        data = write(op, args, flags) if mutation else read(op, args)
        data.update(source="live", project_token=token)
        result = dict(base, ok=True, data=data)
    except (Fault, scenes.MixerError) as exc:
        result = dict(base, ok=False, error={"code": exc.code, "message": str(exc), "details": exc.details})
    except Exception as exc:
        result = dict(base, ok=False, error={"code": "HOST_EXCEPTION", "message": str(exc)})
    if mutation and isinstance(rid, str) and rid not in _replies:
        if len(_replies) >= 128:
            _replies.pop(next(iter(_replies)))
        _replies[rid] = (req, result)
    return result


def OnSysEx(event):
    raw = bytes(event.sysex)
    if not raw.startswith(b"\xf0"):
        raw = b"\xf0" + raw
    if not raw.endswith(b"\xf7"):
        raw += b"\xf7"
    if not raw.startswith(wire.MAGIC):
        return
    event.handled = True
    try:
        if len(raw) >= 22 and raw[5] != wire.VERSION and raw[6] == wire.REQUEST:
            tag = raw[7:19].decode("ascii")
            if raw[19] == 0:
                for out in wire.frames({"ok": False, "v": wire.VERSION,
                                        "error": {"code": "PROTOCOL_MISMATCH"}}, tag, wire.RESPONSE):
                    device.midiOutSysex(out)
            return
        packet = wire.parse(raw, wire.REQUEST)
        if packet is None:
            return
        req = _received.feed(packet)
        if req is None:
            return
        # FL's bundled controllers use pmeFlags. Older wrappers document pmeflags.
        flags = getattr(event, "pmeFlags", None)
        if flags is None:
            flags = getattr(event, "pmeflags", None)
        result = dispatch(req, flags)
        try:
            packets = wire.frames(result, packet[0], wire.RESPONSE)
        except ValueError:
            small = {"id": req.get("id"), "v": wire.VERSION, "ok": False,
                     "error": {"code": "REPLY_TOO_LARGE", "message": "Retry read with a smaller limit"}}
            packets = wire.frames(small, packet[0], wire.RESPONSE)
        for out in packets:
            device.midiOutSysex(out)
    except Exception as exc:
        print("FL Studio Agent MIDI error:", str(exc))


def OnMidiMsg(event):
    # Some FL builds surface SysEx through OnMidiMsg before OnSysEx.
    if event.status == 240 and event.sysex:
        OnSysEx(event)
