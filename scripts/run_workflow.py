"""Exercise the studio MCP over stdio and keep a compact, dated evidence log."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from fl_agent.projects import local
from fl_agent.preview import create_preview, instrument_score


async def run(args):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fl_agent.cli", "serve"],
        env=dict(os.environ),
    )
    entries = []
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()

            async def call(name, arguments):
                reply = await client.call_tool(name, arguments)
                if reply.isError:
                    raise RuntimeError(reply.content[0].text)
                message = reply.structuredContent or json.loads(reply.content[0].text)
                data = message["data"]
                entries.append(
                    {
                        "time_utc": datetime.now(timezone.utc).isoformat(),
                        "tool": name,
                        "request_id": message["request_id"],
                        "input": arguments,
                        "source": data.get("source", data.get("provenance")),
                        "status": data.get("status", "returned"),
                    }
                )
                return data

            if args.verify_existing:
                folder = local(args.folder)
            else:
                await call(
                    "generate_house_project",
                    {"folder": args.folder, "kind": args.kind, "dry_run": True},
                )
                built = await call(
                    "generate_house_project",
                    {"folder": args.folder, "kind": args.kind, "dry_run": False},
                )
                folder = local(built["project"]).parent
            project = str(folder / "House.flp")
            state = await call("inspect_saved_project", {"project": project})
            score = sum(state["note_counts"].values())
            envelope = await call(
                "get_automation_points", {"source": project, "channel_id": 4}
            )
            measured = None
            wav = None
            if args.sound_kit:
                take = await call("render_instrument_score", {
                    "folder": str(folder / "instruments"), **instrument_score(folder)
                })
                wav = take["wav"]
            elif args.guide:
                guide = folder / "offline-preview.wav"
                if not args.verify_existing or not guide.is_file():
                    create_preview(folder)
                wav = str(guide)
            if wav:
                measured = await call("analyze_audio", {"path": wav, "section": "loudness"})
            if args.effect:
                from fl_agent.effector_tools import read_preset

                _, preset = read_preset(args.effect)
                sync = {"bpm": state["bpm"]} if "bpm" in preset.get("param_values", {}) else {}
                audition = await call("audition_effector_preset", {
                    "name": args.effect,
                    "params": sync,
                    "path": wav,
                    "output_wav": str(folder / "offline-effect.wav"),
                    "comparison_wav": str(folder / "offline-comparison.wav"),
                    "end_seconds": min(measured["duration_seconds"], 15),
                })
                print(audition["comparison"]["path"])
                print(json.dumps(audition["after_minus_before"], indent=2))
    output = folder / ("verification-" + uuid4().hex[:8] + ".jsonl")
    with output.open("x", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.write(
            json.dumps(
                {
                    "status": "verified_saved_file_and_offline_audition" if wav else "verified_saved_file",
                    "audition": "sound_kit" if args.sound_kit else ("guide" if args.guide else None),
                    "notes": score,
                    "project_sha256": envelope.get("sha256"),
                    "analysis": measured,
                    "fl_render_verified": False,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    parser.add_argument("--kind", choices=["loop", "song", "short"], default="song")
    parser.add_argument("--verify-existing", action="store_true")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sound-kit", action="store_true", help="Play saved short notes on your six local instruments")
    source.add_argument("--guide", action="store_true", help="Use the simple timing guide with an oscillator lead")
    parser.add_argument("--effect", help="Audition this EffectorIsCode preset on the first 15 seconds")
    options = parser.parse_args()
    if options.effect and not (options.guide or options.sound_kit):
        parser.error("Select --sound-kit or --guide for effect input")
    if options.sound_kit and not options.verify_existing and options.kind != "short":
        parser.error("Use --kind short with --sound-kit to stay within the 30-second audition limit")
    asyncio.run(run(options))
