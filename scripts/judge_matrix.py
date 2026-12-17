"""Regrade completed workspaces with a single, separately loaded local judge."""

import json
import os
from pathlib import Path
import sys

if __package__:
    from . import run_benchmarks as bench
else:
    import run_benchmarks as bench
from feedback_agent.model_server_guard import assert_benchmark_server_matches

JUDGE = "qwen4-original"


def submissions(root, profiles, ids):
    for profile in profiles:
        if profile == JUDGE:
            raise ValueError("Cannot judge own results")
        for mode in ("single-shot", "harness"):
            path = root / profile / mode / "results.json"
            rows = json.loads(path.read_text())["results"]
            if [r["task_id"] for r in rows] != ids or any(
                r["implementation_profile"] != profile or r["run_mode"] != mode
                for r in rows
            ):
                raise ValueError(f"Incomplete or mixed results: {path}")
            yield path, rows


def judge(root, profiles):
    if os.environ.get("MODEL_PROFILE") != JUDGE or not os.getenv(
        "BENCHMARK_PRIVATE_NETWORK"
    ):
        raise RuntimeError("Start the isolated judge via the matrix launcher")
    assert_benchmark_server_matches(JUDGE)
    tasks = {
        t["id"]: t for t in bench.load_tasks(bench.REPO_ROOT / "benchmarks/tasks.json")
    }
    ids = bench.load_suite_ids(
        bench.REPO_ROOT / "benchmarks/suites.json", "publication-40"
    )
    reports = []
    for path, rows in list(submissions(root, profiles, ids)):
        output = path.with_name("judged.json")
        previous = json.loads(output.read_text())["results"] if output.exists() else []
        if previous:
            if len(rows) != len(previous):
                raise ValueError(f"Unexpected grade count: {output}")
            for old, new in zip(previous, rows):
                if new["grade"] == "manual_review" and old.get("manual_review"):
                    restored = dict(old, grade="manual_review")
                    restored.pop("manual_review")
                    if (
                        restored != new
                        or old["manual_review"].get("grader_profile") != JUDGE
                        or old["grade"] != old["manual_review"].get("grade")
                        or old["grade"] not in {"manual_pass", "manual_fail"}
                        or not old["manual_review"].get("evidence")
                    ):
                        raise ValueError(f"Stale grade: {output}")
                    new.update(old)
        for row in rows:
            if row["implementation_profile"] == JUDGE:
                raise ValueError("Cannot judge own results")
            if row["grade"] != "manual_review":
                continue
            workspace = Path(row["workspace"]).resolve(strict=True)
            if not workspace.is_relative_to(
                (bench.REPO_ROOT / "workspaces/benchmarks").resolve()
            ):
                raise ValueError("Unexpected workspace")
            review = bench.manual_grade_task(
                workspace,
                tasks[row["task_id"]],
                grader_profile=JUDGE,
                reasoning_budget_tokens=4096,
                max_tokens=8192,
                validation_results=row["post_validation"],
            )
            if not review.get("evidence"):
                raise RuntimeError(f"Inspect invalid grade for {path} {row['task_id']}")
            row.update(grade=review["grade"], manual_review=review)
            bench.write_text_atomic(output, json.dumps({"results": rows}, indent=2))
        mode = "zero-shot" if path.parent.name == "single-shot" else "harness"
        reports.append(
            f"## {path.parent.parent.name} / {mode}\n\n"
            + bench.summary_table(rows)
            + "\n\n"
            + bench.markdown_table(rows)
        )
    if not reports:
        raise ValueError("No benchmark results")
    heading = f"# Results\n\nOpen-ended submissions judged by `{JUDGE}` after solving.\n\n"
    bench.write_text_atomic(root / "grades.md", heading + "\n\n".join(reports))


if __name__ == "__main__":
    judge(Path(sys.argv[1]), os.environ["SOLVER_PROFILES"].split())
