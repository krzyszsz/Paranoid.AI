from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
from typing import Any

from .agent import FeedbackLoopAgent
from .config import load_config, validate_config


def _compact_summary(summary: dict[str, Any]) -> dict[str, Any]:
    steps = []
    for item in summary.get("steps", []):
        attempts = item.get("attempts", [])
        steps.append({
            "step_id": item.get("step_id"),
            "status": item.get("status"),
            "attempts": len(attempts),
            "last_review_status": (attempts[-1].get("review", {}) if attempts else {}).get("status"),
        })
    return {
        "final_status": summary.get("final_status"),
        **({"partial_report": summary["partial_report"]} if summary.get("partial_report") else {}),
        "workspace": summary.get("workspace"),
        "steps": steps,
        "final_review_status": (summary.get("final_review") or {}).get("status"),
        "approach_review_status": (summary.get("approach_review") or {}).get("status"),
        "approach_attempts": len(summary.get("approach_history") or []),
        "transcript_jsonl": summary.get("transcript_jsonl"),
        "transcript_markdown": summary.get("transcript_markdown"),
        "active_transcript_jsonl": summary.get("active_transcript_jsonl"),
        "active_transcript_markdown": summary.get("active_transcript_markdown"),
        "summary_json": ".agent_state/summary.json",
    }


def _final_answer(summary: dict[str, Any]) -> str:
    if summary.get("partial_report"):
        return summary["partial_report"]
    final = summary.get("final_review") or {}
    iterations = final.get("iterations") or []
    last = iterations[-1].get("review") or {} if iterations else {}
    for report in (final, last):
        text = report.get("summary")
        if isinstance(text, str) and text.strip():
            return text
    return json.dumps(_compact_summary(summary))


def main(*, report_incomplete: bool = False) -> int:
    parser = argparse.ArgumentParser(description="Run the configurable feedback-loop coding agent.")
    parser.add_argument("--config", required=True)
    parser.add_argument("--image", help="PNG attachment relative to the project.")
    parser.add_argument("--workspace", help="Override runtime.workspace from the config.")
    parser.add_argument("--title", help="Override project_design.title from the config.")
    parser.add_argument("--prompt", help="Override project_design.prompt from the config.")
    parser.add_argument("--prompt-file", help="Read project_design.prompt from a text file.")
    parser.add_argument("--offline", action="store_true", help="Disable web research/scraping for this run.")
    args = parser.parse_args()

    repo_root = Path(os.getenv("REPO_ROOT", Path.cwd())).resolve()
    config = load_config(args.config, repo_root=repo_root)
    if args.workspace:
        workspace = Path(args.workspace)
        workspace = (workspace if workspace.is_absolute() else repo_root / workspace).resolve(strict=False)
        config = replace(config, runtime=replace(config.runtime, workspace=workspace))
    if args.image:
        from .llm import attach_png
        attach_png(config.runtime.workspace, args.image)
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if prompt is not None and not prompt.strip():
        parser.error("the project prompt must not be empty")
    if prompt is not None or args.title:
        config = replace(
            config,
            project_design=replace(
                config.project_design,
                title=args.title or config.project_design.title,
                prompt=prompt if prompt is not None else config.project_design.prompt,
            ),
        )
    if args.offline:
        config = replace(
            config,
            mcp_tools=replace(config.mcp_tools, web_scraping=False),
            web_research=replace(config.web_research, enabled=False),
        )
    return run(config, report_incomplete=report_incomplete)


def create_agent(config, *, api_headers=None):
    validate_config(config)
    clients = {}
    if api_headers is not None:
        from .llm import OpenAICompatClient
        clients = dict(
            implementation_client=OpenAICompatClient(config.implementation_model, headers=api_headers),
            feedback_client=OpenAICompatClient(config.implementation_model, headers=api_headers),
        )
    return FeedbackLoopAgent(config, **clients)


def run(config, *, report_incomplete=False, api_headers=None):
    summary = create_agent(config, api_headers=api_headers).run()
    if report_incomplete:
        from . import telemetry
        telemetry.answer(_final_answer(summary), partial=bool(summary.get("partial_report")))
    mode = config.runtime.final_summary.lower()
    if mode == "full":
        print(json.dumps(summary, indent=2))
    elif mode != "none":
        print(json.dumps(_compact_summary(summary), indent=2))
    if report_incomplete and summary.get("final_status") not in {"resolved", "resolved_with_compromise"}:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
