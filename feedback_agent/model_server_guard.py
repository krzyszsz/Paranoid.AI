from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
import subprocess
import sys
from typing import Sequence

from feedback_agent.model_profiles import MODEL_PROFILES, resolve_profile


MODEL_SERVER_LABEL = "agentic-feedback.model-server"
MODEL_PROFILE_LABEL = "agentic-feedback.model-profile"
LEGACY_SERVER_NAMES = {"agentic-qwen36-server", "agentic-gemma4-26b-mtp-server"}
_SERVER_NAMES = {
    profile.container_name: profile.name for profile in MODEL_PROFILES.values()
}
_SERVER_NAMES.update({name: "unknown" for name in LEGACY_SERVER_NAMES})


@dataclass(frozen=True)
class RunningModelServer:
    name: str
    image: str
    profile: str | None


def list_running_model_servers(
    docker_command: Sequence[str] = ("docker",),
) -> list[RunningModelServer]:
    template = (
        '{{.Names}}\t{{.Image}}\t{{.Label "'
        + MODEL_SERVER_LABEL
        + '"}}\t{{.Label "'
        + MODEL_PROFILE_LABEL
        + '"}}'
    )
    result = subprocess.run(
        [*docker_command, "ps", "--format", template],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "Could not inspect running Docker containers: "
            + (result.stderr.strip() or f"exit status {result.returncode}")
        )

    servers: list[RunningModelServer] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t", 3)
        if len(parts) != 4:
            continue
        name, image, server_label, profile_label = parts
        known_profile = _SERVER_NAMES.get(name)
        is_server = (
            server_label.lower() in {"1", "true", "yes"}
            or known_profile is not None
            or image.startswith("agentic-feedback-llama")
        )
        if not is_server:
            continue
        profile = profile_label or (known_profile if known_profile != "unknown" else None)
        if profile:
            try:
                profile = resolve_profile(profile).name
            except SystemExit:
                profile = None
        servers.append(RunningModelServer(name=name, image=image, profile=profile))
    return servers


def assert_no_model_server_running(docker_command: Sequence[str] = ("docker",)) -> None:
    servers = list_running_model_servers(docker_command)
    if servers:
        details = ", ".join(
            f"{server.name} ({server.profile or 'profile unknown'})" for server in servers
        )
        raise RuntimeError(
            "A local model server is already running: "
            f"{details}. Stop it before starting another model server."
        )


def assert_benchmark_server_matches(
    expected_profile: str,
    docker_command: Sequence[str] = ("docker",),
) -> None:
    servers = list_running_model_servers(docker_command)
    if not servers and os.getenv("BENCHMARK_PRIVATE_NETWORK"):
        raise RuntimeError("Managed model server stopped; do not score this interrupted task.")
    if len(servers) > 1:
        details = ", ".join(server.name for server in servers)
        raise RuntimeError(
            "Benchmark refused because multiple local model servers are running: "
            f"{details}. Only one server may be loaded at a time."
        )
    if servers and servers[0].profile != resolve_profile(expected_profile).name:
        actual = servers[0].profile or "unknown"
        raise RuntimeError(
            f"Benchmark profile {resolve_profile(expected_profile).name!r} does not match "
            f"the running local model server {servers[0].name!r} ({actual})."
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Guard local model-server memory usage.")
    parser.add_argument("command", choices=["check-exclusive"])
    parser.add_argument("--docker-sudo", action="store_true")
    args = parser.parse_args()
    docker_command = ("sudo", "docker") if args.docker_sudo else ("docker",)
    try:
        assert_no_model_server_running(docker_command)
    except RuntimeError as exc:
        print(f"[model-server-guard] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
