from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from feedback_agent.benchmark_lock import BenchmarkAlreadyRunningError, exclusive_benchmark_run
from feedback_agent.bounds import run_bounded_process
from feedback_agent.model_server_guard import (
    assert_benchmark_server_matches,
    assert_no_model_server_running,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


class ModelServerGuardTests(unittest.TestCase):
    def test_detects_labeled_and_legacy_profile_servers_but_not_agent_containers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp) / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $1 == ps ]]; then\n"
                "  printf '%s' \"$FAKE_DOCKER_PS\"\n"
                "  exit 0\n"
                "fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            env = {
                **os.environ,
                "FAKE_DOCKER_PS": (
                    "agentic-gemma4-31b-mtp-server\tagentic-feedback-llama-vulkan:local"
                    "\t1\tgemma4-31b-qat-mtp\n"
                    "agentic-qwen36-server\tllama.cpp:server-vulkan\t\t\n"
                    "agentic-bench-task-123\tparanoid-ai-worker\t\t\n"
                ),
            }
            original_path = os.environ.get("PATH", "")
            env["PATH"] = f"{tmp}:{original_path}"
            result = subprocess.run(
                [
                    "python3",
                    "-c",
                    "from feedback_agent.model_server_guard import list_running_model_servers; "
                    "print('|'.join(server.name for server in list_running_model_servers()))",
                ],
                cwd=REPO_ROOT,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
        self.assertEqual(
            result.stdout.strip(),
            "agentic-gemma4-31b-mtp-server|agentic-qwen36-server",
        )

    def test_start_refuses_any_already_loaded_managed_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp) / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $1 == ps ]]; then\n"
                "  printf '%b\\n' 'agentic-qwen38-27b-server\\tllama:local\\t1\\tqwen3.8-27b'\n"
                "  exit 0\n"
                "fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            with self.assertRaisesRegex(RuntimeError, "already running"):
                assert_no_model_server_running((str(docker),))

    def test_benchmark_refuses_multiple_or_wrong_profile_servers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp) / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ $1 == ps ]]; then printf '%s' \"$FAKE_DOCKER_PS\"; exit 0; fi\n"
                "exit 2\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            original_path = os.environ.get("PATH", "")
            env = {**os.environ, "PATH": f"{tmp}:{original_path}"}
            # The guard invokes the injected Docker executable directly.
            one_server = (
                "agentic-gemma4-31b-mtp-server\tllama:local\t1\tgemma4-31b-qat-mtp\n"
            )
            env["FAKE_DOCKER_PS"] = one_server
            with patch.dict(os.environ, env):
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    assert_benchmark_server_matches(
                        "gemma4-26b-qat-xl", docker_command=(str(docker),)
                    )
                env["FAKE_DOCKER_PS"] = one_server + (
                    "agentic-qwen38-27b-server\tllama:local\t1\tqwen3.8-27b\n"
                )
                with patch.dict(os.environ, env):
                    with self.assertRaisesRegex(RuntimeError, "multiple local model servers"):
                        assert_benchmark_server_matches(
                            "gemma4-31b-qat-mtp", docker_command=(str(docker),)
                        )

    def test_evaluation_lock_refuses_overlapping_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.lock"
            first = exclusive_benchmark_run(path)
            first.__enter__()
            try:
                with self.assertRaises(BenchmarkAlreadyRunningError):
                    with exclusive_benchmark_run(path):
                        pass
            finally:
                first.__exit__(None, None, None)

    def test_bounded_process_interrupt_kills_its_process_group(self) -> None:
        with patch("feedback_agent.bounds.selectors.DefaultSelector.select", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run_bounded_process(
                    ["bash", "-lc", "sleep 60"],
                    cwd=REPO_ROOT,
                    timeout_seconds=0,
                    output_limit_chars=1024,
                )

if __name__ == "__main__":
    unittest.main()
