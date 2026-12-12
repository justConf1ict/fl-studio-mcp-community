"""Read a mixer snapshot through FL Studio Agent or the installed Flapi 1.0 server."""

import argparse
import base64
import json
import pickletools
import secrets
import time
from contextlib import suppress

from .bridge import Bridge, BridgeError, _port_index


def _indices(values, field):
    values = list(values)
    if (
        not 1 <= len(values) <= 8
        or any(type(n) is not int or not 0 <= n <= 125 for n in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(
            f"{field} requires 1 to 8 distinct mixer indices between 0 and 125"
        )
    return values


def _json_string(payload):
    # Flapi 1.x wraps return values in pickle. The fixed queries below only return
    # JSON strings. Extract the string without creating any pickle objects.
    strings = []
    for op, value, _ in pickletools.genops(base64.b64decode(payload, validate=True)):
        if op.name in ("SHORT_BINUNICODE", "BINUNICODE"):
            strings.append(value)
        elif op.name not in ("PROTO", "FRAME", "MEMOIZE", "STOP"):
            raise ValueError("Unexpected Flapi return type")
    if len(strings) != 1:
        raise ValueError("Flapi did not return one JSON string")
    return json.loads(strings[0])


def _flapi(tracks, destinations):
    import rtmidi

    receiver, sender = rtmidi.MidiIn(), rtmidi.MidiOut()
    header = b"\xf0\x7dFlapi"
    client = secrets.randbelow(126) + 1
    registered = False

    def request(kind, text=""):
        sender.send_message(
            list(
                header
                + bytes([0, client, kind])
                + base64.b64encode(text.encode())
                + b"\xf7"
            )
        )
        prefix = header + bytes([1, client, kind])
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            packet = receiver.get_message()
            if packet:
                data = bytes(packet[0])
                if data == bytes.fromhex("F0 7E 00 06 01 F7"):
                    sender.send_message(
                        list(
                            bytes.fromhex(
                                "F0 7E 00 06 02 7D 46 6C 61 70 69 01 00 01 F7"
                            )
                        )
                    )
                if (
                    data.startswith(prefix)
                    and len(data) >= len(prefix) + 2
                    and data[-1] == 247
                ):
                    if data[len(prefix)] != 0:
                        status = data[len(prefix)]
                        raw = base64.b64decode(
                            data[len(prefix) + 1 : -1], validate=True
                        )
                        if status == 1:
                            message = " ".join(
                                str(v)
                                for op, v, _ in pickletools.genops(raw)
                                if op.name in ("SHORT_BINUNICODE", "BINUNICODE")
                            )[:500]
                        else:
                            message = raw.decode(errors="replace")[:500]
                        raise RuntimeError(
                            f"Flapi rejected request type {kind}: {message}"
                        )
                    return data[len(prefix) + 1 : -1]
            time.sleep(0.004)
        raise TimeoutError(f"No Flapi response to message type {kind}")

    try:
        receiver.ignore_types(sysex=False, timing=True, active_sense=True)
        receiver.open_port(_port_index(receiver.get_ports(), "Flapi Response"))
        sender.open_port(_port_index(sender.get_ports(), "Flapi Request"))
        request(0)
        registered = True
        version = list(request(3))
        if version[:2] != [1, 0]:
            raise RuntimeError(f"Unsupported Flapi version {version}")
        request(4, "import json, general, channels, mixer, ui")

        def read(fixed_expression):
            return _json_string(request(5, f"json.dumps({fixed_expression})"))

        title, api, fl, count, max_track = read(
            "[general.getProjectTitle(),general.getVersion(),"
            "ui.getVersion(),channels.channelCount(True),mixer.getTrackCount()]"
        )
        if max(tracks + destinations) > max_track:
            raise ValueError("A requested track exceeds the host mixer size")
        rows = []
        for index in tracks:
            entries = [d for d in destinations if d != index]
            name, volume, sends = read(
                f"[mixer.getTrackName({index}),mixer.getTrackVolume({index}),"
                f"[[d,bool(mixer.getRouteSendActive({index},d)),mixer.getRouteToLevel({index},d) "
                f"if mixer.getRouteSendActive({index},d) else None] for d in {entries}]]"
            )
            rows.append(
                {
                    "index": index,
                    "name": name,
                    "volume": volume,
                    "routes": [
                        {"destination": d, "enabled": active, "level": lvl}
                        for d, active, lvl in sends
                    ],
                }
            )
        if read("general.getProjectTitle()") != title:
            raise RuntimeError("FL changed projects while reading its mixer")
        return {
            "source": "live",
            "controller": "Flapi",
            "flapi_version": version,
            "title": title,
            "api_version": api,
            "fl_version": fl,
            "channel_count": count,
            "mixer": rows,
        }
    finally:
        if registered:
            with suppress(Exception):
                request(1, "0")
        receiver.close_port()
        sender.close_port()


def read_live_snapshot(tracks=(1,), destinations=(0,)):
    """Read title, FL/API version, channel count, track names, levels and selected sends."""
    tracks = _indices(tracks, "tracks")
    destinations = _indices(destinations, "destinations")
    bridge = Bridge.from_env()
    try:
        try:
            ping = bridge.call("ping")
        except BridgeError as exc:
            if exc.code not in (
                "MIDI_PORT_UNAVAILABLE",
                "MIDI_IO_ERROR",
                "MIDI_TIMEOUT",
            ):
                raise
            failed = {"code": exc.code, "message": str(exc)}
        else:

            def observed(op, args=None):
                value = bridge.call(op, args)
                if value["project_token"] != ping["project_token"]:
                    raise RuntimeError("FL changed projects while reading its mixer")
                return value

            state = observed("get_project_state")
            if max(tracks + destinations) > state["mixer_insert_count"]:
                raise ValueError("A requested track exceeds the host mixer size")
            rows = []
            for index in tracks:
                track = observed("get_mixer_tracks", {"offset": index, "limit": 1})[
                    "items"
                ][0]
                sends = []
                for dest in destinations:
                    if index != dest:
                        route = observed(
                            "get_route", {"source": index, "destination": dest}
                        )
                        sends.append(
                            {k: route[k] for k in ("destination", "enabled", "level")}
                        )
                rows.append(
                    {
                        "index": index,
                        "name": track["name"],
                        "volume": track["volume"],
                        "routes": sends,
                    }
                )
            return {
                "source": "live",
                "controller": "FL Studio Agent",
                "title": state["title"],
                "api_version": ping["api_version"],
                "fl_version": ping["fl_version"],
                "channel_count": state["channel_count"],
                "mixer": rows,
            }
    finally:
        bridge.close()
    result = _flapi(tracks, destinations)
    result["primary_bridge_error"] = failed
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", nargs="+", type=int, default=[1])
    parser.add_argument("--destinations", nargs="+", type=int, default=[0])
    args = parser.parse_args()
    print(
        json.dumps(
            read_live_snapshot(args.tracks, args.destinations),
            ensure_ascii=True,
            indent=2,
        )
    )
