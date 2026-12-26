"""Check publication prerequisites without asking a model or grading any work."""
import contextvars
import os
from pathlib import Path
import tempfile

from feedback_agent.llm import attach_png
from scripts import run_benchmarks as runner


def check_inputs(tasks, root: Path) -> set[str]:
    executables = set()
    for task in tasks:
        try:
            with tempfile.TemporaryDirectory(dir=root) as directory:
                workspace = Path(directory)
                runner.seed_workspace(workspace, task)
                if image := task.get("image"):
                    contextvars.Context().run(attach_png, workspace, image)
                protected = runner.fixtures.protected_inputs(workspace, task)
                for pattern in task.get("preserve", ()):
                    if not any(workspace.glob(pattern)):
                        raise ValueError(f"Missing protected input: {pattern}")
                if None in protected.values():
                    raise ValueError("Invalid protected input")
                for command in task["post_validation_commands"]:
                    argv = command["cmd"] if isinstance(command, dict) else command
                    executables.add(argv[0])
        except (OSError, KeyError, ValueError) as exc:
            raise RuntimeError(f"Cannot prepare {task['id']}: {exc}") from exc
    return executables


WORKER_CHECK = """\
import shutil, sqlite3, sys, pytest
from playwright.sync_api import sync_playwright
missing = [name for name in sys.argv[1:] if not shutil.which(name)]
if missing:
    sys.exit("Missing worker tools: " + ", ".join(missing))
with sync_playwright() as p:
    browser = p.chromium.launch(args=["--enable-unsafe-swiftshader"])
    page = browser.new_page()
    if not page.evaluate("!!document.createElement('canvas').getContext('webgl2')"):
        sys.exit("Chromium lacks WebGL 2")
    page.screenshot(path="probe.png")
    browser.close()
"""


def main() -> None:
    root = Path.cwd()
    suites = root / "benchmarks/suites.json"
    ids = runner.load_suite_ids(suites, "publication-50")
    parts = [runner.load_suite_ids(suites, f"publication-{name}") for name in ("text", "vision")]
    if not ids or ids != parts[0] + parts[1] or len(set(ids)) != len(ids):
        raise SystemExit("Invalid publication suite: check text and vision task IDs")
    tasks = runner.select_tasks(runner.load_tasks(root / "benchmarks/tasks.json"), ids, None)
    if [task["id"] for task in tasks if task.get("image")] != parts[1]:
        raise SystemExit("Image tasks must match the vision suite")
    try:
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            tools = check_inputs(tasks, scratch) | {"git", "curl"}
            print(f"Preflight: prepared {len(tasks)} isolated task workspaces", flush=True)
            [result] = runner.run_docker_post_validation_commands(
                root, scratch, [["python", "-c", WORKER_CHECK, *sorted(tools)]],
                image=os.environ["AGENT_IMAGE"], timeout_seconds=60,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"Benchmark preflight failed: {exc}") from exc
    if result["timed_out"] or result["returncode"] != 0:
        raise SystemExit(f"Worker preflight failed (exit {result['returncode']}): {result['stderr']}")
    print("Preflight: worker tools, SQLite, pytest, Chromium, WebGL and screenshot OK", flush=True)


if __name__ == "__main__":
    main()
