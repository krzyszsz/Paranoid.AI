"""CLI for the running local web service."""

import argparse
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .catalog import HERETIC


def call(route, data=None):
    key = os.environ.get("PARANOID_KEY")
    if not key:
        try:
            key = Path("/run/paranoid-ai.key").read_text()
        except OSError:
            raise SystemExit(
                "Run the CLI with docker compose exec app python -m paranoid_ai ..."
            ) from None
    request = Request(
        "http://localhost:8090/" + route,
        headers={"X-Session": key},
        data=json.dumps(data).encode() if data else None,
    )
    try:
        with urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except HTTPError as exc:
        raise SystemExit(json.load(exc).get("error", str(exc))) from None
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
        "--download",
        action="store_true",
        help="Download a preset and exit. Public models need no token.",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Folder under data/projects (default: sandbox)",
    )
    parser.add_argument(
        "--preset", help="Installed model preset, built-in or saved in the browser"
    )
    parser.add_argument(
        "--harness",
        action="store_true",
        help="Use tools, review evidence and repair mistakes",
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
        if args.prompt or args.offline or args.harness or args.scratch:
            parser.error(
                "Use --download with just --preset NAME, without a task or execution options."
            )
    elif not args.prompt:
        parser.error("Enter a prompt or use --download.")
    state = call("info")
    profiles = state["presets"] | state["custom"]
    chosen = args.preset or state["default"]
    if chosen not in profiles:
        parser.error("Choose a preset: " + ", ".join(profiles))
    preset = profiles[chosen]
    options = dict(top_k=20, retries=1)
    options.update(preset)
    options.update(
        project=args.project or "sandbox",
        prompt=args.prompt,
        mode="harness" if args.harness else "direct",
        internet=not args.offline and preset["file"] != HERETIC,
        access=not args.scratch and (preset["file"] != HERETIC or bool(args.project)),
    )
    if args.download:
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
            },
        )["id"]
    else:
        ident = call("run", options)["id"]
    offset = 0
    while True:
        state = call("info")
        event = call(f"events?id={ident}&offset={offset}")
        print(event["text"], end="", flush=True)
        offset += event["size"]
        if state["active"] != ident and not event["more"]:
            return int(state["status"] != "Finished")
        time.sleep(0.5)


if __name__ == "__main__":
    raise SystemExit(main())
