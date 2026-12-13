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
    list_running_model_servers,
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
                    "agentic-bench-task-123\tagentic-feedback-coding:local\t\t\n"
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
                        "gemma4-26b-a4b-qat-mtp", docker_command=(str(docker),)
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

    def test_model_server_launcher_labels_and_cleans_failed_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            docker_log = root / "docker.log"
            docker = bin_dir / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
                "case \"$1\" in\n"
                "  info|image) exit 0 ;;\n"
                "  ps) printf '%b' \"${FAKE_DOCKER_PS:-}\" ;;\n"
                "  run) printf 'fake-container-id\\n' ;;\n"
                "  *) exit 0 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            curl = bin_dir / "curl"
            curl.write_text("#!/usr/bin/env bash\nprintf '%s' \"${FAKE_HTTP_CODE:-200}\"\n", encoding="utf-8")
            curl.chmod(0o755)
            model = root / "model.gguf"
            model.touch()
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "FAKE_DOCKER_LOG": str(docker_log),
                "MODEL_PATH": str(model),
                "MMPROJ_PATH": "",
                "MODEL_DRAFT_PATH": "",
                "MODEL_PROFILE": "gemma4-26b-a4b-qat-mtp",
                "SERVER_IMAGE": "test-server:local",
                "USE_DRI": "0",
                "DOCKER_NETWORK": "host",
                "PORT": "19999",
                "PUBLISH_PORT": "19999",
                "READY_ATTEMPTS": "1",
                "READY_SLEEP_SECONDS": "0",
                "FAKE_HTTP_CODE": "503",
                "FAKE_DOCKER_PS": (
                    "agentic-qwen38-27b-server\\tllama:local\\t1\\tqwen3.8-27b\\n"
                ),
            }
            from feedback_agent.model_profiles import resolve_profile

            selected_profile = resolve_profile(env["MODEL_PROFILE"])
            if not Path(selected_profile.model_path).is_file():
                self.skipTest("default model artifact is not installed")
            occupied = subprocess.run(
                ["bash", "scripts/start_default_model_server.sh"],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(occupied.returncode, 0)
            self.assertNotIn("run -d", docker_log.read_text(encoding="utf-8"))
            docker_log.write_text("", encoding="utf-8")
            env["FAKE_DOCKER_PS"] = ""
            result = subprocess.run(
                ["bash", "scripts/start_default_model_server.sh"],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            docker_calls = docker_log.read_text(encoding="utf-8")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--label agentic-feedback.model-server=1", docker_calls)
        self.assertIn("--label agentic-feedback.model-profile=gemma4-26b-a4b-qat-mtp", docker_calls)
        self.assertIn("rm -f agentic-gemma4-26b-mtp-server", docker_calls)

    def test_managed_benchmark_holds_lock_and_stops_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            docker_log = root / "docker.log"
            docker = bin_dir / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
                "case \"$1\" in\n"
                "  info|ps|image) exit 0 ;;\n"
                "  run) printf 'fake-container-id\\n' ;;\n"
                "  *) exit 0 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            docker.chmod(0o755)
            curl = bin_dir / "curl"
            curl.write_text("#!/usr/bin/env bash\nprintf '200'\n", encoding="utf-8")
            curl.chmod(0o755)
            profile_name = "gemma4-26b-a4b-qat-mtp"
            from feedback_agent.model_profiles import resolve_profile

            if not Path(resolve_profile(profile_name).model_path).is_file():
                self.skipTest("default model artifact is not installed")
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "FAKE_DOCKER_LOG": str(docker_log),
                "MODEL_PROFILE": profile_name,
                "SERVER_IMAGE": "test-server:local",
                "USE_DRI": "0",
                "DOCKER_NETWORK": "host",
                "READY_ATTEMPTS": "1",
                "READY_SLEEP_SECONDS": "0",
            }
            result = subprocess.run(
                [
                    "bash",
                    "scripts/run_benchmarks_managed.sh",
                    "--suite",
                    "publication-40",
                    "--mode",
                    "harness",
                    "--limit",
                    "0",
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            docker_calls = docker_log.read_text(encoding="utf-8").splitlines()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(call.startswith("run -d") for call in docker_calls))
        self.assertEqual(
            docker_calls[-1],
            "rm -f agentic-gemma4-26b-mtp-server",
        )


if __name__ == "__main__":
    unittest.main()
