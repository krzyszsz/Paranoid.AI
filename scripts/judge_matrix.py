"""Regrade completed workspaces with a single, separately loaded local judge."""

import json
import os
from pathlib import Path
import sys

import run_benchmarks as bench
from feedback_agent.model_server_guard import assert_benchmark_server_matches

JUDGE = "qwen4-original"


def judge(root):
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
    for path in sorted(root.glob("*/*/results.json")):
        rows = json.loads(path.read_text())["results"]
        if [r["task_id"] for r in rows] != ids:
            raise ValueError(f"Incomplete results: {path}")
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
            if "raw_tail" in review and not review.get("evidence"):
                raise RuntimeError(f"Inspect invalid grade for {path} {row['task_id']}")
            row.update(grade=review["grade"], manual_review=review)
            bench.write_text_atomic(
                path.with_name("judged.json"), json.dumps({"results": rows}, indent=2)
            )
        reports.append(
            f"## {path.parent.parent.name} / {path.parent.name}\n\n"
            + bench.summary_table(rows)
            + "\n\n"
            + bench.markdown_table(rows)
        )
    if not reports:
        raise ValueError("No benchmark results")
    bench.write_text_atomic(root / "grades.md", "\n\n".join(reports))


if __name__ == "__main__":
    judge(Path(sys.argv[1]))
