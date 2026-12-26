"""CLI for the running local web service."""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .runtime import TUNING_FIELDS


def call(route, data=None):
    key = os.environ.get("PARANOID_KEY")
    if not key:
        try:
            key = Path("/run/paranoid-ai.key").read_text()
        except OSError:
            raise SystemExit(
                "Run the CLI with docker compose exec app python -m paranoid_ai ..."
            ) from None
    try:
        port = int(os.getenv("PARANOID_CLI_PORT", "8090"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit(
            "PARANOID_CLI_PORT must be a port number (1 to 65535)."
        ) from None
    request = Request(
        f"http://localhost:{port}/" + route,
        headers={"X-Session": key},
        data=json.dumps(data).encode() if data else None,
    )
    try:
        with urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except HTTPError as exc:
        try:
            message = json.load(exc).get("error", str(exc))
        except (ValueError, AttributeError):
            message = str(exc)
        raise SystemExit(message) from None
    except (OSError, ValueError):
        raise SystemExit(
            "Cannot reach Paranoid.AI. Check docker compose logs app."
        ) from None


def main():
    parser = argparse.ArgumentParser(
        prog="python -m paranoid_ai",
        description="Run a task in Paranoid.AI. Direct gives one answer without tools.",
    )
    parser.add_argument("prompt", nargs="?", help="Question or task, in quotes")
    parser.add_argument(
        "--session", metavar="NAME",
        help="Open or create a shared session in every tab. Omit to continue the active session.",
    )
    parser.add_argument(
        "--settings",
        metavar="FILE",
        help="Read task settings from JSON (- for stdin); print only the final answer",
    )
    parser.add_argument(
        "--answer-only",
        action="store_true",
        help="Print the answer without the transcript",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="Download a preset and exit. Public models need no token.",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Folder under data/projects (defaults to the current session project)",
    )
    parser.add_argument(
        "--preset",
        help="Built-in or saved preset. Missing built-in models download on first use.",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--direct", dest="mode", action="store_const", const="direct",
        help="Get one response without tools",
    )
    modes.add_argument(
        "--harness",
        dest="mode", action="store_const", const="harness",
        help="Use tools, review evidence and repair mistakes",
    )
    modes.add_argument(
        "--direct-tools",
        dest="mode", action="store_const", const="direct-tools",
        help="Let the model run commands in Docker without Harness review",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Disable external network access for this worker",
    )
    parser.add_argument(
        "--scratch",
        action="store_true",
        help="Use temporary storage instead of a project folder",
    )
    args = parser.parse_args()
    if args.download:
        if (
            args.prompt
            or args.offline
            or args.mode
            or args.scratch
            or args.settings
            or args.answer_only
            or args.session is not None
            or args.project
        ):
            parser.error(
                "Use --download with just --preset NAME, without a task or execution options."
            )
    elif not args.prompt:
        parser.error("Enter a prompt or use --download.")
    settings = {}
    if args.settings:
        try:
            settings = json.loads(
                sys.stdin.read()
                if args.settings == "-"
                else Path(args.settings).read_text()
            )
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot read settings JSON: {exc}")
        allowed = TUNING_FIELDS | {
            "preset",
            "mode",
            "project",
            "access",
            "internet",
            "external",
            "external_api",
        }
        if not isinstance(settings, dict):
            parser.error("Expected a JSON object for settings")
        if unknown := settings.keys() - allowed:
            parser.error("Unknown settings: " + ", ".join(sorted(unknown)))
    if args.download:
        state = call("info")
        profiles = state["presets"] | state["custom"]
        chosen = args.preset or state["default"]
        if chosen not in profiles:
            parser.error("Choose a preset: " + ", ".join(profiles))
        preset = profiles[chosen]
        if preset["file"] in state["models"]:
            print("Already installed:", preset["file"])
            return 0
        if not preset.get("repo"):
            parser.error(
                "No Hugging Face repository for this preset. Use Manage models."
            )
        ident = call(
            "download",
            {
                "repo": preset["repo"],
                "file": preset.get("folder", "") + preset["file"],
                "scope": state["session"]["scope"],
                "keep_conversation": True,
            },
        )["id"]
    else:
        for key in ("preset", "mode", "project"):
            if getattr(args, key) is not None:
                settings[key] = getattr(args, key)
        if args.offline:
            settings["internet"] = False
        if args.scratch:
            settings["access"] = False
        request = dict(prompt=args.prompt, settings=settings)
        if args.session is not None:
            request["session"] = args.session
        ident = call("cli-run", request)["id"]

    def poll():
        previous = None
        while True:
            state = call("info")
            if state["active"] == ident and (transfer := state.get("transfer")):
                phase = "Paused" if transfer["paused"] else transfer["phase"]
                progress = f"{phase} {transfer['part']}/{transfer['parts']}"
                if total := transfer["total"]:
                    progress += f" · {100 * transfer['received'] // total}%"
                if progress != previous:
                    print(progress, file=sys.stderr, flush=True)
                    previous = progress
            yield state
            if state["active"] == ident:
                time.sleep(0.5)

    if args.settings or args.answer_only:
        for state in poll():
            if state["active"] != ident:
                break
        result = call(f"result?id={ident}")
        if result["status"] == "Partial" and result["answer"]:
            print(result["answer"])
            return 3
        if result["status"] != "Finished" or not result["answer"]:
            raise SystemExit(
                result["error"]
                or f"No final answer for {ident} ({result['status']}). Check the transcript."
            )
        print(result["answer"])
        return 0
    offset = 0
    for state in poll():
        event = call(f"events?id={ident}&offset={offset}")
        print(event["text"], end="", flush=True)
        offset += event["size"]
        if state["active"] != ident and not event["more"]:
            return int(event.get("status", state["status"]) != "Finished")


if __name__ == "__main__":
    raise SystemExit(main())
