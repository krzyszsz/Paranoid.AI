"""CLI for the running local web service."""

import argparse
import json
import os
import time
from urllib.error import HTTPError
from pathlib import Path
from urllib.request import Request, urlopen


def call(route, data=None):
    request = Request(
        "http://localhost:8090/" + route,
        headers={
            "X-Session": os.environ.get("PARANO_KEY")
            or Path("/run/paranoai.key").read_text()
        },
        data=json.dumps(data).encode() if data else None,
    )
    try:
        with urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except HTTPError as exc:
        raise SystemExit(json.load(exc).get("error", str(exc))) from None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("prompt")
    parser.add_argument("--project", default="sandbox")
    parser.add_argument("--preset")
    parser.add_argument("--harness", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--scratch", action="store_true")
    args = parser.parse_args()
    state = call("info")
    profiles = state["presets"] | state["custom"]
    chosen = args.preset or state["default"]
    if chosen not in profiles:
        parser.error("Choose a preset: " + ", ".join(profiles))
    preset = profiles[chosen]
    options = dict(top_k=20, retries=1)
    options.update(preset)
    options.update(
        project=args.project,
        prompt=args.prompt,
        mode="harness" if args.harness else "direct",
        internet=not args.offline,
        access=not args.scratch,
    )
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
