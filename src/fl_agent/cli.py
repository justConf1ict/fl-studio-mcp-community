"""Console commands for client startup, diagnostics and reproducible benchmarks."""

import argparse
import json
import os
import sys

from .projects import workspace


def client_config(client):
    """Print only the local server command and workspace. Never copy secrets or modify a client."""
    python = sys.executable  # Resolving a venv symlink can select the system interpreter.
    args = ["-m", "fl_agent.cli", "serve"]
    root = str(workspace())
    if client == "claude":
        entry = {"command": python, "args": args, "env": {"FL_AGENT_WORKSPACE": root}}
        return json.dumps({"mcpServers": {"fl-agent": entry}}, indent=2, ensure_ascii=False)
    return "\n".join([
        "[mcp_servers.fl-agent]",
        f"command = {json.dumps(python, ensure_ascii=False)}",
        f"args = {json.dumps(args)}",
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 360",
        "",
        "[mcp_servers.fl-agent.env]",
        f"FL_AGENT_WORKSPACE = {json.dumps(root, ensure_ascii=False)}",
    ])


def diagnose():
    from .bridge import Bridge
    from .diagnostics import connection_report
    from .generator import templates

    out = {"workspace": str(workspace()), "python": sys.version.split()[0]}
    b = Bridge.from_env()
    try:
        out.update(connection_report(b))
    finally:
        b.close()
    try:
        out["templates"] = [str(p) for p in templates()]
    except ValueError as exc:
        out["template_error"] = str(exc)
    out["render_executable"] = os.getenv("FL_STUDIO_EXE")
    return out


def main():
    parser = argparse.ArgumentParser(prog="fl-agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve")
    config = sub.add_parser("config", help="Print a ready-to-copy MCP client entry without changing any files")
    config.add_argument("client", choices=["codex", "claude"])
    check = sub.add_parser("diagnose")
    check.add_argument("--offline", action="store_true", help="Test stdio and a score preview without MIDI")
    audition = sub.add_parser("audition", help="Render a preset in a temporary EffectorIsCode instance")
    audition.add_argument("name", help="Preset slug, e.g. warm_tape_saturator")
    audition.add_argument("path", help="Workspace audio file")
    audition.add_argument("output_wav", help="New processed WAV file")
    audition.add_argument("--comparison-wav", help="New level-matched A/B WAV file")
    audition.add_argument("--start", type=float, default=0)
    audition.add_argument("--end", type=float)
    audition.add_argument("--mix", type=float)
    piano = sub.add_parser("fetch-piano", help="Install or verify the CC0 upright recordings (about 10 MB)")
    piano.add_argument("--archive", help="Use the pinned ai-synth-community archive from disk")
    session = sub.add_parser("session", help="Render an eight-bar piano or band take with local instruments")
    session.add_argument("folder", help="New output folder inside the workspace")
    session.add_argument("--arrangement", choices=["piano", "band"], default="piano")
    session.add_argument("--score", help="Workspace JSON with tracks, bpm and ppq instead of the example")
    demo = sub.add_parser("generate")
    demo.add_argument("folder", help="Project subdirectory under the workspace's flp folder")
    demo.add_argument("--kind", choices=["loop", "song", "short"], default="loop")
    demo.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()
    if args.command == "config":
        print(client_config(args.client))
        return 0
    if args.command == "serve":
        from .server import mcp

        mcp.run(transport="stdio")
        return
    if args.command == "diagnose":
        if args.offline:
            import asyncio
            from .diagnostics import offline_report

            result = asyncio.run(offline_report())
            print(json.dumps(result, indent=2))
            return 0 if result["ok"] else 2
        result = diagnose()
        print(json.dumps(result, indent=2))
        return 0 if result["live"] else 2
    if args.command == "audition":
        from .effector_preview import audition_effector_preset
        from .vst_probe import VstError

        try:
            result = audition_effector_preset(
                args.name, args.path, args.output_wav, args.comparison_wav, args.start, args.end, args.mix
            )
        except (OSError, ValueError, RuntimeError, VstError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "fetch-piano":
        from .upright import fetch_piano

        try:
            result = fetch_piano(args.archive)
        except (OSError, ValueError, RuntimeError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2))
        return 0
    if args.command == "session":
        from .instruments import render_score
        from .projects import local
        from .session import compose_session
        from .vst_probe import VstError

        try:
            plan = json.loads(local(args.score).read_text("utf-8-sig")) if args.score else compose_session(args.arrangement)
            if not isinstance(plan, dict):
                raise ValueError("Supply a JSON score object containing tracks, bpm and optional ppq")
            result = render_score(args.folder, plan["tracks"], plan["bpm"], plan.get("ppq", 96))
        except (OSError, ValueError, KeyError, RuntimeError, VstError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2))
        return 0
    from .generator import generate

    print(json.dumps(generate(args.folder, args.kind, args.seed), indent=2))


if __name__ == "__main__":
    sys.exit(main())
