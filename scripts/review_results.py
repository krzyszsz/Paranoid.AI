"""Export blinded artifacts. Only separately supplied review decisions earn credit."""
import hashlib
import json
import os
from pathlib import Path
import sys

from . import run_benchmarks as bench
from feedback_agent.model_profiles import PUBLICATION


def submissions(root, profiles, ids):
    for profile in profiles:
        for mode in ("single-shot", "harness"):
            path = root / profile / mode / "results.json"
            rows = json.loads(path.read_text())["results"]
            if [r["task_id"] for r in rows] != ids or any(
                r["implementation_profile"] != profile or r["run_mode"] != mode
                for r in rows
            ):
                raise ValueError(f"Incomplete or mixed results: {path}")
            yield path, rows


def artifacts(workspace):
    workspace = workspace.resolve(strict=True)
    if not workspace.is_relative_to((bench.REPO_ROOT / "workspaces/benchmarks").resolve()):
        raise ValueError("Unexpected workspace")
    skip = {".agent_state", ".git", ".pytest_cache", "__pycache__", "node_modules", "vendor", "captures"}
    files = {}
    size = 0
    for base, dirs, names in os.walk(workspace):
        dirs[:] = sorted(set(dirs) - skip)
        for name in sorted(names):
            path = Path(base) / name
            key = str(path.relative_to(workspace))
            if key in {"PLAN.md", "RESEARCH.md", "REQUIREMENTS.md"}:
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Inspect non-regular artifact: {key}")
            size += path.stat().st_size
            if size > 64 * 1024**2 or len(files) >= 2000:
                raise ValueError("Review package too large. Inspect the submission before grading.")
            files[key] = path.read_bytes()
    return files


def export(root, row, task):
    workspace = Path(row["workspace"])
    files = artifacts(workspace)
    for i, check in enumerate(row["post_validation"]):
        for name, path in check.get("captures", {}).items():
            folder = workspace.with_name(f".{workspace.name}-evidence-{i}")
            image = Path(path)
            if (image.parent != folder or image.name != name or folder.is_symlink()
                    or image.is_symlink()):
                raise ValueError("Unexpected review capture path")
            if image.is_file() and image.stat().st_size <= 8 * 1024**2:
                files["captures/" + name] = image.read_bytes()
    card = dict(prompt=task["prompt"], criteria=task["manual_pass_criteria"],
                files={k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
                checks=[{k: c.get(k) for k in (
                    "command", "returncode", "returncode_matches_expected", "timed_out", "stdout", "stderr"
                )} for c in row["post_validation"]])
    digest = hashlib.sha256(json.dumps([row, card], sort_keys=True).encode()).hexdigest()[:24]
    target = root / "review" / digest
    for key, data in files.items():
        output = target / "files" / key
        output.parent.mkdir(exist_ok=True, parents=True)
        output.write_bytes(data)
    target.mkdir(exist_ok=True, parents=True)
    bench.write_text_atomic(target / "card.json", json.dumps(card, indent=2) + "\n")
    return digest


def apply_review(row, task, review):
    reviewer = review["reviewer"]
    participants = {*PUBLICATION, row["implementation_profile"]}
    if (not isinstance(reviewer, str) or not reviewer.strip()
            or reviewer.strip().casefold() in {name.casefold() for name in participants}):
        raise ValueError("Require an independent reviewer, not a participant")
    scores = review["criteria"]
    if not isinstance(scores, list) or len(scores) != len(task["manual_pass_criteria"]) or not scores:
        raise ValueError("Expected one score per criterion")
    if any(type(v) not in (float, int) or v not in (0, .5, 1) for v in scores):
        raise ValueError("Use 0, 0.5 or 1 per criterion")
    evidence = review["evidence"]
    if not isinstance(evidence, list) or len(evidence) != len(scores) or any(
        not isinstance(note, str) or not note.strip() for note in evidence
    ):
        raise ValueError("Cite specific evidence for each criterion")
    complete = all(c["returncode_matches_expected"] and not c["timed_out"] for c in row["post_validation"])
    if not complete and scores[0] == 1:
        raise ValueError("Failed execution checks contradict full functional credit")
    score = sum(scores) / len(scores)
    row.update(score=score, grade="manual_pass" if score == 1 else "manual_fail", manual_review=review)


def validate_raw(row, task):
    """Do not let an old grade, missing probe or manual ruling bypass review."""
    checks = row["post_validation"]
    commands = task.get("post_validation_commands", [])
    if len(checks) != len(commands) and not (
        task.get("preserve") and len(checks) == len(commands) + 1
        and checks[-1]["command"] == ["preserve supplied inputs"]
        and checks[-1]["returncode_matches_expected"] is False
    ):
        raise ValueError("Missing or unexpected execution evidence")
    for command, check in zip(commands, checks):
        argv = command if isinstance(command, list) else command["cmd"]
        expected = command.get("expected_returncode", 0) if isinstance(command, dict) else 0
        if check["command"] != argv or check["returncode_matches_expected"] != (check["returncode"] == expected):
            raise ValueError("Execution evidence does not match this check")
    grade = bench.grade_checks(task, checks)
    status = bench.final_benchmark_grade(task, row["returncode"], grade["grade"])
    score = grade["score"] if row["returncode"] == 0 else 0.0
    if row["grade"] != status or row["score"] != score:
        raise ValueError("Expected original ungraded submission or consistent automatic grade")


def review_results(root, profiles):
    tasks = {t["id"]: t for t in bench.load_tasks(bench.REPO_ROOT / "benchmarks/tasks.json")}
    ids = bench.load_suite_ids(bench.REPO_ROOT / "benchmarks/suites.json", "publication-49")
    source = root / "reviews.json"
    decisions = json.loads(source.read_text()) if source.exists() else {}
    if not isinstance(decisions, dict):
        raise ValueError("Expected a review object indexed by submission ID")
    rows = []
    outstanding = []
    reviewer = None
    for _, batch in submissions(root, profiles, ids):
        for row in batch:
            task = tasks[row["task_id"]]
            validate_raw(row, task)
            if row["grade"] == "manual_review":
                key = export(root, row, task)
                row["review_id"] = key
                if key in decisions:
                    review = decisions.pop(key)
                    apply_review(row, task, review)
                    if reviewer is not None and review["reviewer"] != reviewer:
                        raise ValueError("Use the same independent reviewer and version for every decision")
                    reviewer = review["reviewer"]
                else:
                    outstanding.append(key)
            rows.append(row)
    if not rows or decisions:
        raise ValueError("No results or stale decisions; check input files and review IDs")
    bench.write_text_atomic(root / "pending.json", json.dumps(sorted(outstanding), indent=2) + "\n")
    bench.write_text_atomic(root / "graded.json", json.dumps({"results": rows}, indent=2) + "\n")
    status = f"PROVISIONAL: {len(outstanding)} pending independent reviews" if outstanding else "Completed"
    bench.write_text_atomic(root / "grades.md", f"# {status}\n\n" + bench.summary_table(rows)
                            + "\n## Details\n\n" + bench.markdown_table(rows))
    print(status)


if __name__ == "__main__":
    review_results(Path(sys.argv[1]), PUBLICATION)
