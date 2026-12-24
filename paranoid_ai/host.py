"""Interactive, single-task host harness. Never invoked by the controller."""

import argparse
import json
import os
import secrets
import signal
import sys
import threading
from pathlib import Path

from feedback_agent.agent import FeedbackLoopAgent
from feedback_agent.config import config_from_dict
from feedback_agent.model_server_guard import assert_no_model_server_running

from .presets import DEFAULT_PRESET, PRESETS
from .handoff import review
from .runtime import Llama, configure


class HostDeclined(KeyboardInterrupt):
    """Stop the whole workflow. A refusal is not a failed tool to retry."""


class HostApproval:
    """One grant lives only as long as this host agent."""

    def __init__(self):
        self.remaining = False

    def __call__(self, action, details):
        if self.remaining:
            return
        print(f"\nParanoid.AI | {action} as your user (no sandbox)")
        print(json.dumps(details, ensure_ascii=True, indent=2))
        code = secrets.token_hex(2)
        choice = input(
            f"{code}: allow once | all {code}: allow all commands and writes for this task | Enter: stop task\n> "
        ).strip()
        if choice == f"all {code}":
            self.remaining = True
        elif choice != code:
            raise HostDeclined("Host action declined. No later actions were started.")


def host_agent(task, workspace, preset, endpoint, key, *, unattended=False):
    if any(
        os.getenv(k)
        for k in (
            "AGENT_WORKSPACE",
            "AGENT_IMPLEMENTATION_BASE_URL",
            "AGENT_FEEDBACK_BASE_URL",
        )
    ):
        raise ValueError("Unset workspace and endpoint overrides before a host session")
    options = dict(
        **{"top_k": 20, "retries": 1, **preset},
        mode="harness",
        prompt=task,
        project="host",
        internet=True,
        access=True,
    )
    settings = configure(options, endpoint)["config"]
    settings["runtime"].update(
        workspace=str(workspace),
        docker_isolation=False,
        plan_file=".paranoid-host-plan.md",
        requirements_file=".paranoid-host-requirements.md",
        research_file=".paranoid-host-research.md",
    )
    for field in ("plan_file", "requirements_file", "research_file"):
        if (workspace / settings["runtime"][field]).is_symlink():
            raise ValueError("Host runbook cannot be a symlink")
    settings["implementation_model"]["api_key"] = key
    settings["implementation_model"]["count_input_tokens"] = True
    return FeedbackLoopAgent(
        config_from_dict(settings, workspace),
        host_session=True,
        approve_action=None if unattended else HostApproval(),
    )


def main():
    parser = argparse.ArgumentParser(
        prog="python3 -m paranoid_ai.host", description=__doc__
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--preset",
        default=DEFAULT_PRESET,
        choices=PRESETS,
        help="Installed local model preset (default: %(default)s)",
    )
    source.add_argument("--request", help="Single-use task ID from Paranoid.AI")
    parser.add_argument(
        "--unattended",
        action="store_true",
        help="Allow all reviewed commands and writes after one terminal confirmation",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path("host-work"),
        help="Initial working folder, not a sandbox (default: host-work)",
    )
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Host execution requires an interactive terminal")
    if os.geteuid() == 0:
        parser.error("Use an ordinary user account, not root")
    root = Path(os.getenv("PARANOID_DATA", "data")).resolve()
    workspace = args.workspace.resolve()
    if workspace == Path(workspace.anchor):
        parser.error("Choose a working directory, not the filesystem root")
    preset = PRESETS[args.preset]
    if args.request:
        file, task, preset = review(root, args.request, unattended=args.unattended)
    print("Paranoid.AI | HOST EXECUTION / NO SANDBOX")
    print(
        "Commands run as you. They can read, "
        "delete or transmit files outside the working directory and change services. "
        "Model review is not protection. Do not use untrusted models or inputs."
    )
    print(
        "Unattended: no further confirmation."
        if args.unattended
        else "Confirm each model command and file write here. An approved command can start other processes."
    )
    print("Model:", preset["file"], "\nWorking directory:", repr(str(workspace)))
    print("The harness writes workflow files and logs there. One task only.")
    if args.request:
        print("Requested task:", ascii(task))
    else:
        task = input("Task: ").strip()
    if not task or input("Type RUN ON HOST to grant access: ") != "RUN ON HOST":
        print("Cancelled")
        return 1
    assert_no_model_server_running()
    if args.request:
        # Exactly one consenting terminal may claim this request.
        review(root, args.request, unattended=args.unattended)
        file.unlink()
    key = secrets.token_urlsafe(32)
    model = Llama(root, root, local_api_key=key)

    def expired(*_):
        raise HostDeclined("Host task deadline reached")

    minutes = preset.get("deadline_minutes")
    if minutes:
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, minutes * 60)
    try:
        model.start(preset, print, threading.Event())
        agent = host_agent(
            task, workspace, preset, model.endpoint, key, unattended=args.unattended
        )
        try:
            summary = agent.run()
        except HostDeclined as exc:
            print(str(exc))
            return 1
        print("Result:", summary["final_status"])
        if summary.get("partial_report"):
            print(summary["partial_report"])
        return (
            0
            if summary["final_status"] in {"resolved", "resolved_with_compromise"}
            else 1
        )
    finally:
        if minutes:
            signal.setitimer(signal.ITIMER_REAL, 0)
        model.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError, EOFError, KeyboardInterrupt) as exc:
        raise SystemExit(f"Host task stopped: {exc or 'cancelled'}") from None
