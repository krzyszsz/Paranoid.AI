from __future__ import annotations

import json
from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .workspace import (
    collect_workspace_files,
)


class Context(WorkflowComponent):
    """Bound evidence and workflow state for model turns without changing the audit log."""

    def review_evidence_at_a_glance(
        self,
        evidence: dict[str, Any],
        *,
        implementation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Put high-signal evidence facts before the larger reviewer payload."""
        result_groups: list[tuple[str, list[dict[str, Any]]]] = []
        for key in ("validation_results", "accepted_validation_results", "reviewer_validation_results"):
            values = evidence.get(key)
            if isinstance(values, list):
                result_groups.append((key, values))
        for step_validation in evidence.get("step_validations", []) or []:
            if not isinstance(step_validation, dict):
                continue
            for key in ("validation_results", "accepted_validation_results"):
                values = step_validation.get(key)
                if isinstance(values, list):
                    result_groups.append((f"step:{step_validation.get('step_id')}:{key}", values))

        results = [
            result
            for _label, group in result_groups
            for result in group
            if isinstance(result, dict)
        ]
        passed = sum(
            1
            for result in results
            if self.agent.evidence.command_returncode_matches_expected(result)
            and not result.get("timed_out")
            and not result.get("stopped_by_progress_review")
        )
        git_state = evidence.get("git") if isinstance(evidence.get("git"), dict) else {}
        summary: dict[str, Any] = {
            "current_artifact_paths": self.agent.evidence.workspace_artifact_paths(evidence),
            "git_changed_paths": list(git_state.get("meaningful_changed_paths") or []),
            "validation_results": {
                "total": len(results),
                "passed": passed,
                "failed_or_incomplete": len(results) - passed,
            },
            "validation_results_by_source": {
                label: self.command_result_counts(group)
                for label, group in result_groups
                if group
            },
        }
        if implementation is not None:
            summary["implementation_files_requested"] = [
                str(item.get("path"))
                for item in implementation.get("files", []) or []
                if isinstance(item, dict) and str(item.get("path") or "").strip()
            ]
            summary["implementation_files_written"] = list(implementation.get("written") or [])
            summary["file_write_failures"] = list(implementation.get("file_write_failures") or [])
        return summary

    def compact_plan_for_prompt(self) -> list[dict[str, Any]]:
        """Summarize the plan without embedding large command/file payloads."""
        compact: list[dict[str, Any]] = []
        for step in self.agent.plan_steps:
            acceptance_criteria, omitted_count = self.compact_acceptance_criteria_for_prompt(
                step.get("acceptance_criteria", [])
            )
            compact.append({
                "id": step.get("id"),
                "title": step.get("title"),
                "status": step.get("status"),
                "acceptance_criteria": acceptance_criteria,
                "acceptance_criteria_total": len(step.get("acceptance_criteria", []) or []),
                "acceptance_criteria_omitted_count": omitted_count,
                "validation_method": self.prompt_excerpt(str(step.get("validation_method") or ""), 1000),
                "validation_commands": self.compact_commands_for_prompt(
                    step.get("validation_commands", []),
                    max_total_chars=1400,
                ),
                "validation_command_count": len(step.get("validation_commands") or []),
            })
        return compact

    def compact_step_for_review_prompt(self, step: dict[str, Any]) -> dict[str, Any]:
        criteria, omitted_count = self.compact_acceptance_criteria_for_prompt(
            step.get("acceptance_criteria", [])
        )
        return {
            "id": step.get("id"),
            "title": step.get("title"),
            "description": self.prompt_excerpt(str(step.get("description", "")), 2000),
            "depends_on": self.agent.implementation.as_list_field(step.get("depends_on", []))[:20],
            "persistent_paths": self.agent.implementation.as_list_field(step.get("persistent_paths", []))[:100],
            "status": step.get("status"),
            "acceptance_criteria": criteria,
            "acceptance_criteria_total": len(step.get("acceptance_criteria", []) or []),
            "acceptance_criteria_omitted_count": omitted_count,
            "validation_method": self.prompt_excerpt(str(step.get("validation_method") or ""), 1000),
            "validation_commands": self.compact_commands_for_prompt(step.get("validation_commands", [])),
        }

    @staticmethod
    def compact_acceptance_criteria_for_prompt(criteria: Any) -> tuple[list[str], int]:
        """Preserve criteria for review while keeping each step bounded.

        Final and approach reviews need the whole acceptance surface, not only
        the first few items. Keep all normal-sized criteria, clip individual
        long items, and only omit tail items when a pathological list would
        dominate the prompt. The omitted count is explicit so a reviewer does
        not mistake a partial view for complete evidence.
        """
        if not isinstance(criteria, list):
            criteria = []
        max_total_chars = 6000
        compact: list[str] = []
        used_chars = 0
        for index, item in enumerate(criteria):
            clipped = clamp_text(str(item), 700, marker="acceptance criterion truncated")
            projected = used_chars + len(clipped)
            if compact and projected > max_total_chars:
                return compact, len(criteria) - index
            compact.append(clipped)
            used_chars = projected
        return compact, 0

    def compact_step_results_for_prompt(self, step_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep final review context small enough for local-model endpoints.

        Full step results contain nested file contents, git diffs, and repeated
        transcripts. They are useful on disk, but sending all of that back to a
        local model can exceed context or HTTP limits. Final review only needs a
        terse trail of statuses and evidence summaries because reviewer-owned
        validations are re-run separately.
        """
        compact: list[dict[str, Any]] = []
        for result in step_results:
            attempts = result.get("attempts", [])
            last_attempt = attempts[-1] if attempts else {}
            review = last_attempt.get("review", {})
            implementation_attempt = last_attempt
            reviewed_evidence_attempt = last_attempt.get("reviewed_evidence_attempt")
            if isinstance(reviewed_evidence_attempt, int):
                implementation_attempt = next(
                    (
                        item
                        for item in reversed(attempts)
                        if item.get("attempt") == reviewed_evidence_attempt
                    ),
                    last_attempt,
                )
            implementation = implementation_attempt.get("implementation", {})
            raw = implementation.get("raw") or {}
            implementation_command_summary = self.command_result_counts(
                implementation.get("commands", [])
            )
            implementation_commands = [
                command
                for command in implementation.get("commands", []) or []
                if isinstance(command, dict)
            ]
            if len(implementation_commands) > 6:
                selected_implementation_commands = [
                    *implementation_commands[:3],
                    *implementation_commands[-3:],
                ]
            else:
                selected_implementation_commands = implementation_commands
            reviewer_evidence = (review.get("feedback_tool_evidence") or {})
            reviewer_validation_summary = self.command_result_counts(
                reviewer_evidence.get("validation_results", [])
            )
            reviewer_requested_results = reviewer_evidence.get("reviewer_validation_results", []) or []
            item = {
                "step_id": result.get("step_id"),
                "status": result.get("status"),
                "attempt_count": len(attempts),
                "implementation_evidence_attempt": implementation_attempt.get("attempt"),
                "written_paths": self.clip_nested_for_transcript(
                    implementation.get("written", []),
                    string_limit=500,
                    list_limit=20,
                ),
                "last_review_status": review.get("status"),
                "last_review_summary": self.prompt_excerpt(str(review.get("summary") or ""), 1200),
                "implementation_command_summary": implementation_command_summary,
                "implementation_command_results": self.compact_command_results_for_prompt(
                    selected_implementation_commands,
                    max_total_output_chars=2400,
                ),
                "implementation_command_result_count": len(implementation_commands),
                "implementation_command_results_omitted_count": max(
                    0,
                    len(implementation_commands) - len(selected_implementation_commands),
                ),
                "reviewer_validation_summary": reviewer_validation_summary,
                "reviewer_requested_validation_summary": self.command_result_counts(
                    reviewer_requested_results
                ),
            }
            if reviewer_requested_results:
                item["reviewer_requested_validation_results"] = self.compact_command_results_for_prompt(
                    reviewer_requested_results,
                    max_total_output_chars=3000,
                )
                item["reviewer_requested_validation_note"] = (
                    "Historical evidence from the accepted step review; use current final-state reruns for any "
                    "behavior that later steps could have changed."
                )
            phase_result = result.get("phase_result")
            if isinstance(phase_result, dict):
                item["phase_failure"] = self.compact_phase_result_for_prompt(phase_result)
            resolution = result.get("resolution")
            if isinstance(resolution, dict):
                item["resolution"] = self.clip_nested_for_transcript(
                    resolution,
                    string_limit=1200,
                    list_limit=6,
                )
            no_progress_guard = last_attempt.get("no_progress_guard")
            if isinstance(no_progress_guard, dict):
                item["no_progress_guard"] = self.clip_nested_for_transcript(
                    no_progress_guard,
                    string_limit=500,
                    list_limit=4,
                )
            claimed_evidence = raw.get("test_evidence", [])
            if claimed_evidence:
                item["implementation_test_evidence_claims"] = self.clip_list_for_transcript(claimed_evidence)
                if (
                    implementation_command_summary["blocked"]
                    or implementation_command_summary["failed"]
                    or implementation_command_summary["timed_out"]
                    or implementation_command_summary["stopped_by_progress_review"]
                ):
                    item["evidence_note"] = (
                        "Implementation test_evidence is model-provided prose. Prefer reviewer-owned "
                        "validation and executed command summaries because at least one implementation "
                        "command was blocked, failed, timed out, or stopped."
                    )
            compact.append(item)
        return compact

    def compact_phase_result_for_prompt(self, phase_result: dict[str, Any]) -> dict[str, Any]:
        iterations = phase_result.get("iterations") or []
        last = iterations[-1] if iterations else {}
        review = last.get("review") if isinstance(last, dict) else {}
        if not isinstance(review, dict):
            review = {}
        resolution = phase_result.get("resolution") if isinstance(phase_result.get("resolution"), dict) else {}
        return {
            "status": phase_result.get("status"),
            "resolution_status": resolution.get("status"),
            "resolution_note": self.prompt_excerpt(str(resolution.get("note") or ""), 1200),
            "last_review_status": review.get("status"),
            "last_review_summary": self.prompt_excerpt(str(review.get("summary") or ""), 1200),
            "required_changes": self.clip_list_for_transcript(review.get("required_changes", [])),
            "cross_check_questions": self.clip_list_for_transcript(review.get("cross_check_questions", [])),
        }

    def command_result_counts(self, results: list[dict[str, Any]]) -> dict[str, Any]:
        """Summarize command outcomes without preserving misleading prose claims."""
        summary: dict[str, Any] = {
            "total": 0,
            "passed": 0,
            "failed": 0,
            "blocked": 0,
            "timed_out": 0,
            "satisfied_by_progress_review": 0,
            "stopped_by_progress_review": 0,
            "not_run_or_unknown": 0,
            "problem_examples": [],
        }
        examples: list[dict[str, Any]] = []
        for result in results or []:
            if not isinstance(result, dict):
                continue
            summary["total"] += 1
            command = result.get("command")
            status = ""
            if result.get("blocked_by_tool_verifier"):
                summary["blocked"] += 1
                status = "blocked"
            elif result.get("timed_out"):
                summary["timed_out"] += 1
                status = "timed_out"
            elif result.get("satisfied_by_progress_review"):
                summary["satisfied_by_progress_review"] += 1
                summary["passed"] += 1
            elif result.get("stopped_by_progress_review"):
                summary["stopped_by_progress_review"] += 1
                status = "stopped_by_progress_review"
            elif "returncode" not in result:
                summary["not_run_or_unknown"] += 1
                status = "unknown"
            elif self.agent.evidence.command_returncode_matches_expected(result):
                summary["passed"] += 1
            else:
                summary["failed"] += 1
                status = "failed"
            if status and len(examples) < 3:
                examples.append({
                    "status": status,
                    "command": command,
                    "returncode": result.get("returncode"),
                    "expected_returncode": result.get("expected_returncode", 0),
                    "output_excerpt": self.agent.evidence.command_failure_excerpt(result, limit=350).removeprefix(
                        ". Output excerpt: "
                    ),
                })
        if examples:
            summary["problem_examples"] = examples
        return summary

    def compact_command_results_for_prompt(
        self,
        results: list[dict[str, Any]],
        *,
        max_total_output_chars: int = 8000,
    ) -> list[dict[str, Any]]:
        """Trim command results for prompts while preserving pass/fail signals."""
        compact: list[dict[str, Any]] = []
        result_count = max(1, len(results))
        per_stream_budget = max(300, max_total_output_chars // (result_count * 2))
        limit = min(self.agent.config.context_compaction.tool_output_max_chars, per_stream_budget, 6000)
        command_limit = max(240, min(1400, max_total_output_chars // (result_count * 2)))
        for result_index, result in enumerate(results):
            stdout = str(result.get("stdout", ""))
            stderr = str(result.get("stderr", ""))
            item = {
                "result_index": result_index,
                "command": self.compact_command_for_prompt(result.get("command"), limit=command_limit),
                "timeout_seconds": result.get("timeout_seconds"),
                "elapsed_seconds": result.get("elapsed_seconds"),
                "returncode": result.get("returncode"),
                "expected_returncode": result.get("expected_returncode"),
                "returncode_matches_expected": result.get("returncode_matches_expected"),
                "timed_out": result.get("timed_out"),
                "ended_by_progress_review": result.get("ended_by_progress_review"),
                "satisfied_by_progress_review": result.get("satisfied_by_progress_review"),
                "stopped_by_progress_review": result.get("stopped_by_progress_review"),
                "declared_validation": result.get("declared_validation"),
                "progress_review_count": result.get("progress_review_count", len(result.get("progress_reviews", []))),
                "progress_reviews_truncated": result.get("progress_reviews_truncated", False),
                "progress_reviews": self.compact_progress_reviews(result.get("progress_reviews", [])),
                "stdout_source_truncated": bool(result.get("stdout_truncated", False)),
                "stderr_source_truncated": bool(result.get("stderr_truncated", False)),
                "stdout_bytes": result.get("stdout_bytes"),
                "stderr_bytes": result.get("stderr_bytes"),
                "stdout": self.prompt_excerpt(stdout, limit),
                "stderr": self.prompt_excerpt(stderr, limit),
                "stdout_prompt_truncated": len(stdout) > limit,
                "stderr_prompt_truncated": len(stderr) > limit,
            }
            if "validation_reuse_approved" in result:
                item["validation_reuse_approved"] = result.get("validation_reuse_approved")
            if "validation_reuse_reviewed" in result:
                item["validation_reuse_reviewed"] = result.get("validation_reuse_reviewed")
            if result.get("reused_as_identical_plan_validation") is True:
                item["reused_as_identical_plan_validation"] = True
            if result.get("evidence_source"):
                item["evidence_source"] = result.get("evidence_source")
            if isinstance(result.get("validation_replay_review"), dict):
                item["validation_replay_review"] = self.clip_nested_for_transcript(
                    result["validation_replay_review"],
                    string_limit=800,
                    list_limit=5,
                )
            compact.append(item)
        return compact

    def compact_command_for_prompt(self, command: Any, *, limit: int = 1400) -> Any:
        """Bound command text in review payloads without changing execution data."""
        try:
            encoded = json.dumps(command, ensure_ascii=False)
        except (TypeError, ValueError):
            encoded = str(command)
        if len(encoded) <= limit:
            return command
        return {
            "prompt_truncated": True,
            "command_excerpt": self.prompt_excerpt(encoded, limit),
        }

    def compact_commands_for_prompt(self, commands: Any, *, max_total_chars: int = 6000) -> list[Any]:
        if not isinstance(commands, list):
            return []
        if commands and all(isinstance(item, str) for item in commands):
            commands = [commands]
        command_limit = max(240, min(1400, max_total_chars // max(1, len(commands))))
        return [self.compact_command_for_prompt(command, limit=command_limit) for command in commands]

    def compact_progress_reviews(self, reviews: Any) -> list[dict[str, Any]]:
        compact: list[dict[str, Any]] = []
        if not isinstance(reviews, list):
            return compact
        for review in reviews[-3:]:
            if not isinstance(review, dict):
                continue
            compact.append({
                "status": review.get("status"),
                "decision": review.get("decision"),
                "summary": self.prompt_excerpt(str(review.get("summary", "")), 500),
                "evidence": self.clip_list_for_transcript(review.get("evidence", [])),
                "next_check_seconds": review.get("next_check_seconds"),
            })
        return compact

    def compact_implementation_for_prompt(self, implementation: dict[str, Any]) -> dict[str, Any]:
        """Summarize one implementation attempt without echoing huge raw JSON."""
        raw = implementation.get("raw") or {}
        return {
            "written": implementation.get("written", []),
            "skipped_harness_files": implementation.get("skipped_harness_files", []),
            "file_write_failures": self.clip_nested_for_transcript(
                implementation.get("file_write_failures", []),
                string_limit=600,
                list_limit=10,
            ),
            "commands": self.compact_command_results_for_prompt(
                implementation.get("commands", []),
                max_total_output_chars=6000,
            ),
            "plan_note": self.prompt_excerpt(str(raw.get("plan_note") or ""), 1200),
            "test_evidence": self.clip_list_for_transcript(raw.get("test_evidence", [])),
            "resolution_request": raw.get("resolution_request"),
            "parse_error": raw.get("parse_error"),
        }

    def compact_step_evidence_for_prompt(self, evidence: dict[str, Any]) -> dict[str, Any]:
        """Summarize reviewer-owned step evidence for local-model context limits."""
        files, omitted_paths, total_files = self.compact_workspace_files_for_prompt(
            evidence,
            default_limit=1800,
            max_total_chars=max(
                8000,
                min(self.agent.config.context_compaction.transcript_review_max_chars, 16000),
            ),
        )
        git = evidence.get("git") or {}
        validation_commands = evidence.get("validation_commands", [])
        validation_results = evidence.get("validation_results", [])
        accepted_commands = evidence.get("accepted_validation_commands", [])
        accepted_results = evidence.get("accepted_validation_results", [])
        reviewer_commands = evidence.get("reviewer_validation_commands", [])
        reviewer_results = evidence.get("reviewer_validation_results", [])
        return {
            "kind": evidence.get("kind"),
            "step_id": evidence.get("step_id"),
            "workspace_files": files,
            "workspace_files_total": total_files,
            "workspace_files_omitted_count": len(omitted_paths),
            "workspace_files_omitted_paths": omitted_paths[:20],
            "validation_commands": self.compact_commands_for_prompt(
                validation_commands,
                max_total_chars=3000,
            ),
            "validation_command_count": len(validation_commands),
            "validation_results": self.compact_command_results_for_prompt(
                validation_results,
                max_total_output_chars=5000,
            ),
            "validation_result_count": len(validation_results),
            "accepted_validation_commands": self.compact_commands_for_prompt(
                accepted_commands,
                max_total_chars=3000,
            ),
            "accepted_validation_command_count": len(accepted_commands),
            "accepted_validation_results": self.compact_command_results_for_prompt(
                accepted_results,
                max_total_output_chars=5000,
            ),
            "accepted_validation_result_count": len(accepted_results),
            "reviewer_validation_commands": self.compact_commands_for_prompt(
                reviewer_commands,
                max_total_chars=3000,
            ),
            "reviewer_validation_command_count": len(reviewer_commands),
            "reviewer_validation_results": self.compact_command_results_for_prompt(
                reviewer_results,
                max_total_output_chars=5000,
            ),
            "reviewer_validation_result_count": len(reviewer_results),
            "reviewer_validation_terminal_unavailable": bool(
                evidence.get("reviewer_validation_terminal_unavailable")
            ),
            "git": {
                "enabled": git.get("enabled"),
                "head": git.get("head"),
                "status_short": git.get("status_short"),
                "status_truncated": git.get("status_truncated"),
                "meaningful_changed_paths": git.get("meaningful_changed_paths"),
                "diff_stat": git.get("diff_stat"),
                "diff_excerpt": str(git.get("diff", ""))[:2000],
            },
        }

    def compact_final_evidence_for_prompt(self, evidence: dict[str, Any]) -> dict[str, Any]:
        """Summarize final tool evidence without dumping full file contents."""
        files, omitted_paths, total_files = self.compact_workspace_files_for_prompt(
            evidence,
            default_limit=1200,
            max_total_chars=max(
                8000,
                min(self.agent.config.context_compaction.transcript_review_max_chars, 16000),
            ),
        )
        validations = []
        validation_groups = evidence.get("step_validations", [])
        result_set_count = sum(
            int(bool(validation.get("validation_results")))
            + int(bool(validation.get("accepted_validation_results")))
            for validation in validation_groups
        )
        total_output_budget = max(
            8000,
            min(self.agent.config.context_compaction.transcript_review_max_chars, 16000),
        )
        group_budget = max(500, min(5000, total_output_budget // max(1, result_set_count)))
        for validation in validation_groups:
            payload_budget = max(300, group_budget // 2)
            planned_commands = (
                validation.get("final_validation_commands_run", [])
                if "final_validation_commands_run" in validation
                else validation.get("validation_commands", [])
            )
            accepted_commands = validation.get("accepted_validation_commands_run", [])
            validation_results = validation.get("validation_results", [])
            accepted_results = validation.get("accepted_validation_results", [])
            declared_commands = validation.get("validation_commands", [])
            validations.append({
                "step_id": validation.get("step_id"),
                "declared_validation_commands": self.compact_commands_for_prompt(
                    declared_commands,
                    max_total_chars=payload_budget,
                ),
                "declared_validation_command_count": len(declared_commands),
                "validation_commands": self.compact_commands_for_prompt(
                    planned_commands,
                    max_total_chars=payload_budget,
                ),
                "validation_command_count": len(planned_commands),
                "validation_results": self.compact_command_results_for_prompt(
                    validation_results,
                    max_total_output_chars=payload_budget,
                ),
                "validation_result_count": len(validation_results),
                "accepted_validation_commands": self.compact_commands_for_prompt(
                    accepted_commands,
                    max_total_chars=payload_budget,
                ),
                "accepted_validation_command_count": len(accepted_commands),
                "accepted_validation_results": self.compact_command_results_for_prompt(
                    accepted_results,
                    max_total_output_chars=payload_budget,
                ),
                "accepted_validation_result_count": len(accepted_results),
                "skipped_validation_count": len(validation.get("final_validation_commands_skipped", []) or []),
                "skipped_accepted_validation_count": len(
                    validation.get("accepted_validation_commands_skipped", []) or []
                ),
            })
        git = evidence.get("git") or {}
        reviewer_commands = evidence.get("reviewer_validation_commands", [])
        reviewer_results = evidence.get("reviewer_validation_results", [])
        return {
            "kind": evidence.get("kind"),
            "workspace_files": files,
            "workspace_files_total": total_files,
            "workspace_files_omitted_count": len(omitted_paths),
            "workspace_files_omitted_paths": omitted_paths[:20],
            "step_validations": validations,
            "reviewer_validation_commands": self.compact_commands_for_prompt(
                reviewer_commands,
                max_total_chars=3000,
            ),
            "reviewer_validation_command_count": len(reviewer_commands),
            "reviewer_validation_results": self.compact_command_results_for_prompt(
                reviewer_results,
                max_total_output_chars=5000,
            ),
            "reviewer_validation_result_count": len(reviewer_results),
            "reviewer_validation_terminal_unavailable": bool(
                evidence.get("reviewer_validation_terminal_unavailable")
            ),
            "git": {
                "enabled": git.get("enabled"),
                "head": git.get("head"),
                "status_short": git.get("status_short"),
                "status_truncated": git.get("status_truncated"),
                "meaningful_changed_paths": git.get("meaningful_changed_paths"),
                "diff_stat": git.get("diff_stat"),
            },
        }

    def compact_workspace_files_for_prompt(
        self,
        evidence: dict[str, Any],
        *,
        default_limit: int,
        max_total_chars: int,
    ) -> tuple[list[dict[str, Any]], list[str], int]:
        """Select workspace excerpts under one aggregate reviewer budget."""
        prompt_files = self.reviewer_prompt_files(evidence.get("workspace_files", []))
        git = evidence.get("git") if isinstance(evidence.get("git"), dict) else {}
        changed_paths = {str(path) for path in git.get("meaningful_changed_paths", []) or []}

        def priority(item: tuple[int, dict[str, Any]]) -> tuple[int, int]:
            index, value = item
            path = str(value.get("path", ""))
            if path in changed_paths:
                return (0, index)
            return (1, index)

        ordered = [item for _index, item in sorted(enumerate(prompt_files), key=priority)]
        selected: list[dict[str, Any]] = []
        omitted: list[str] = []
        used_chars = 0
        for item in ordered:
            compact = self.compact_file_for_prompt(item, default_limit=default_limit)
            encoded_size = len(json.dumps(compact, ensure_ascii=False, sort_keys=True))
            if selected and used_chars + encoded_size > max_total_chars:
                omitted.append(str(item.get("path", "")))
                continue
            if not selected and encoded_size > max_total_chars:
                content_budget = max(500, max_total_chars // 2)
                compact["content"] = self.prompt_excerpt(str(compact.get("content", "")), content_budget)
                compact["prompt_truncated"] = True
                encoded_size = len(json.dumps(compact, ensure_ascii=False, sort_keys=True))
            selected.append(compact)
            used_chars += encoded_size
        return selected, omitted, len(prompt_files)

    def initial_workspace_context_for_prompt(self) -> dict[str, Any]:
        """Provide bounded source evidence before the model starts planning.

        The harness should not diagnose or solve the task here. It only supplies
        a compact file snapshot so the analysis phase can cite real available
        sources instead of inventing or deferring basic discovery.
        """
        try:
            files = collect_workspace_files(
                self.agent.workspace,
                max_file_bytes=min(self.agent.config.context_compaction.workspace_file_max_bytes, 6000),
                max_files=self.agent.config.context_compaction.workspace_snapshot_max_files,
                max_total_chars=self.agent.config.context_compaction.workspace_snapshot_max_chars,
            )
        except Exception as exc:
            return {
                "status": "unavailable",
                "reason": str(exc),
                "file_count": 0,
                "files": [],
                "omitted_count": 0,
                "omitted_paths": [],
                "omitted_paths_unlisted_count": 0,
            }
        prompt_files = self.reviewer_prompt_files(files)
        selected: list[dict[str, Any]] = []
        total_chars = 0
        max_total_chars = 12000
        max_files = 12
        for item in prompt_files:
            compact = self.compact_file_for_prompt(item, default_limit=1200)
            encoded = json.dumps(compact, ensure_ascii=False, sort_keys=True)
            if len(selected) >= max_files or total_chars + len(encoded) > max_total_chars:
                continue
            selected.append(compact)
            total_chars += len(encoded)
        selected_paths = {str(item.get("path", "")) for item in selected}
        omitted_paths = [
            str(item.get("path", ""))
            for item in prompt_files
            if str(item.get("path", "")) not in selected_paths
        ]
        listed_omitted_paths: list[str] = []
        listed_chars = 0
        for path in omitted_paths:
            clipped = self.prompt_excerpt(path, 240)
            if len(listed_omitted_paths) >= 40 or listed_chars + len(clipped) > 4000:
                continue
            listed_omitted_paths.append(clipped)
            listed_chars += len(clipped)
        return {
            "status": "available",
            "file_count": len(prompt_files),
            "files": selected,
            "omitted_count": len(omitted_paths),
            "omitted_paths": listed_omitted_paths,
            "omitted_paths_unlisted_count": max(0, len(omitted_paths) - len(listed_omitted_paths)),
            "note": "Bounded pre-analysis snapshot only; run explicit commands later when more evidence is needed.",
        }

    def compact_file_for_prompt(self, item: dict[str, Any], *, default_limit: int) -> dict[str, Any]:
        """Prepare a workspace file for reviewer prompts without false truncation signals.

        The workspace snapshot records whether the source file itself was
        truncated. Reviewer prompts may need a smaller excerpt. Keep those two
        facts separate so the feedback model does not misread a prompt-budget
        excerpt as missing test evidence.
        """
        content = str(item.get("content", ""))
        path = str(item.get("path", ""))
        intact_limit = max(default_limit, 8000)
        limit = intact_limit if len(content) <= intact_limit else default_limit
        prompt_truncated = len(content) > limit
        return {
            "path": path,
            "size": item.get("size", len(content.encode("utf-8"))),
            "source_truncated": item.get("truncated", False),
            "prompt_truncated": prompt_truncated,
            "content": self.prompt_excerpt(content, limit),
            "snapshot_boundary": bool(item.get("snapshot_boundary")),
        }

    def reviewer_prompt_files(self, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop harness control-plane documents from reviewer prompt snapshots.

        The reviewer receives the current plan, requirements, and research
        evidence explicitly in structured request fields. Re-sending PLAN.md
        and friends as workspace files wastes context and crowds out the real
        project artifacts the reviewer must inspect.
        """
        harness_names = self.agent.runbook.harness_doc_names()
        prompt_files: list[dict[str, Any]] = []
        for item in files:
            path = str(item.get("path", ""))
            if path in harness_names:
                continue
            prompt_files.append(item)
        return prompt_files

    def prompt_excerpt(self, text: str, limit: int) -> str:
        """Return text for a model prompt with an explicit middle truncation marker."""
        if limit <= 0:
            return ""
        if len(text) <= limit:
            return text
        marker = f"\n[prompt payload truncated from {len(text)} chars; kept head and tail]\n"
        if len(marker) >= limit:
            return marker[:limit]
        available = limit - len(marker)
        head = available // 2
        tail = available - head
        return text[:head] + marker + text[-tail:]

    def original_request_for_prompt(self, limit: int = 12000) -> str:
        """Return one consistently bounded copy of the authoritative request."""
        return self.prompt_excerpt(self.agent.config.project_design.prompt, limit)

    def compact_review_for_transcript(self, review: dict[str, Any]) -> dict[str, Any]:
        """Return review data safe to paste back into the live chat.

        Full review objects can contain reviewer-owned file snapshots, command
        output, and git diffs. Those are kept in `summary.json`, but the next
        implementation turn only needs the decision, concrete requests, and a
        bounded evidence summary. This is the main guard against one verbose
        tool call overflowing the next model context.
        """
        keep_keys = (
            "status",
            "needs_rework",
            "summary",
            "required_changes",
            "verification_evidence",
        )
        compact = {key: review[key] for key in keep_keys if key in review}
        if "deterministic_evidence_findings" in review:
            compact["deterministic_evidence_findings"] = review["deterministic_evidence_findings"]
        evidence = review.get("feedback_tool_evidence")
        if isinstance(evidence, dict):
            if evidence.get("kind") == "final_feedback_tools":
                compact["feedback_tool_evidence_summary"] = self.compact_final_evidence_for_prompt(evidence)
            else:
                compact["feedback_tool_evidence_summary"] = self.compact_step_evidence_for_prompt(evidence)
        as_json = json.dumps(compact, ensure_ascii=False)
        limit = self.agent.config.context_compaction.transcript_review_max_chars
        if len(as_json) <= limit:
            return compact
        truncated = {
            "status": compact.get("status"),
            "needs_rework": compact.get("needs_rework"),
            "summary": self.prompt_excerpt(
                str(compact.get("summary") or ""),
                max(200, min(2000, limit // 4)),
            ),
            "required_changes": self.clip_nested_for_transcript(
                compact.get("required_changes", []),
                string_limit=700,
                list_limit=6,
            ),
            "deterministic_evidence_findings": self.clip_nested_for_transcript(
                compact.get("deterministic_evidence_findings", []),
                string_limit=700,
                list_limit=6,
            ),
            "review_truncation_note": "Review transcript payload was compacted to fit the live chat budget.",
        }
        if "feedback_tool_evidence_summary" in compact:
            truncated["feedback_tool_evidence_summary"] = self.clip_nested_for_transcript(
                compact["feedback_tool_evidence_summary"],
                string_limit=700,
                list_limit=5,
            )
        truncated_json = json.dumps(truncated, ensure_ascii=False)
        if len(truncated_json) <= limit:
            return truncated
        fallback = {
            "status": compact.get("status"),
            "needs_rework": compact.get("needs_rework"),
            "summary": self.prompt_excerpt(
                str(compact.get("summary") or ""),
                max(100, limit // 3),
            ),
            "required_changes": self.clip_nested_for_transcript(
                compact.get("required_changes", []),
                string_limit=max(100, limit // 8),
                list_limit=2,
            ),
            "review_truncation_note": "Review handoff was reduced to its decision and leading repair gaps.",
        }
        if len(json.dumps(fallback, ensure_ascii=False)) <= limit:
            return fallback
        minimal = {
            "status": compact.get("status"),
            "needs_rework": compact.get("needs_rework"),
            "review_truncation_note": "Review handoff was reduced to fit the configured context boundary.",
        }
        remaining = limit - len(json.dumps(minimal, ensure_ascii=False)) - len(', "summary": ""')
        if remaining > 0:
            minimal["summary"] = self.prompt_excerpt(str(compact.get("summary") or ""), remaining)
        return minimal

    def compact_review_for_correction(self, review: dict[str, Any]) -> dict[str, Any]:
        """Return only the review decision needed by the next correction turn.

        Step/final review objects can contain large file snapshots, rerun output,
        and git diffs. That evidence belongs in `summary.json` and the full
        transcript, but feeding it back into the implementation model can turn a
        simple final correction into a tens-of-thousands-token prompt. The
        implementation side needs the verdict, concrete requested changes, and
        deterministic guardrail findings; it does not need the full reviewer
        evidence bundle again.
        """
        payload = {
            key: value
            for key, value in {
                "status": review.get("status"),
                "needs_rework": review.get("needs_rework"),
                "summary": review.get("summary"),
                "required_changes": review.get("required_changes", []),
                "deterministic_evidence_findings": review.get("deterministic_evidence_findings", []),
            }.items()
            if value not in (None, [], "")
        }
        return self.clip_nested_for_transcript(payload, string_limit=800, list_limit=6)

    def clip_list_for_transcript(self, values: Any) -> list[str]:
        if not isinstance(values, list):
            values = [values]
        return [
            clamp_text(str(value), 1200, marker="list item truncated")
            for value in values[:12]
        ]

    def clip_nested_for_transcript(
        self,
        value: Any,
        *,
        string_limit: int = 900,
        list_limit: int = 6,
        depth: int = 0,
    ) -> Any:
        """Recursively trim nested evidence while preserving its shape."""
        if depth > 5:
            return "[nested evidence omitted from live transcript]"
        if isinstance(value, dict):
            return {
                str(key): self.clip_nested_for_transcript(
                    item,
                    string_limit=string_limit,
                    list_limit=list_limit,
                    depth=depth + 1,
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            clipped = [
                self.clip_nested_for_transcript(
                    item,
                    string_limit=string_limit,
                    list_limit=list_limit,
                    depth=depth + 1,
                )
                for item in value[:list_limit]
            ]
            if len(value) > list_limit:
                clipped.append(f"... {len(value) - list_limit} more item(s) omitted from live transcript")
            return clipped
        if isinstance(value, str):
            return self.prompt_excerpt(value, string_limit)
        return value

    def requirements_summary_payload(
        self,
        *,
        include_planning_context: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(self.agent.requirements, dict):
            return {"status": "unavailable"}
        summary = self.prompt_excerpt(
            str(self.agent.requirements.get("project_summary") or self.agent.requirements.get("summary") or ""),
            2000,
        )
        items = self.clip_list_for_transcript(self.agent.requirements.get("refined_requirements", [])[:8])
        assumptions = self.clip_list_for_transcript(self.agent.requirements.get("assumptions", [])[:5])
        questions = self.agent.requirements.get("open_questions", [])
        payload: dict[str, Any] = {
            "summary": summary,
            "key_requirements": items,
            "final_state": self.clip_nested_for_transcript(
                self.agent.requirements.get("final_state", {}),
                string_limit=800,
                list_limit=8,
            ),
            "assumptions": assumptions,
            "open_questions": self.clip_nested_for_transcript(
                questions[:5] if isinstance(questions, list) else [],
                string_limit=800,
                list_limit=5,
            ),
        }
        if include_planning_context:
            payload["planning_confirmation"] = self.clip_nested_for_transcript(
                self.agent.requirements.get("planning_confirmation", {}),
                string_limit=800,
                list_limit=5,
            )
        return payload

    def requirements_summary_for_prompt(self) -> str:
        return json.dumps(
            self.requirements_summary_payload(include_planning_context=True),
            ensure_ascii=False,
        )

    def analysis_summary_for_prompt(self) -> str:
        if not isinstance(self.agent.problem_analysis, dict) or not self.agent.problem_analysis:
            return "No problem analysis available yet."
        paths = self.agent.problem_analysis.get("possible_solution_paths") or []
        recommended = self.agent.problem_analysis.get("recommended_path") or {}
        # The original analysis may have been compacted before planning. Keep
        # the proposed check for the selected route, not every alternative.
        for path in paths:
            if isinstance(path, dict) and path.get("id") == recommended.get("path_id"):
                strategy = path.get("verification_strategy")
                if isinstance(strategy, str) and strategy.strip():
                    recommended = dict(recommended, verification_strategy=self.prompt_excerpt(strategy, 320))
                break
        return json.dumps({
            "problem_restatement": self.agent.problem_analysis.get("problem_restatement"),
            "domain_and_constraints": self.agent.problem_analysis.get("domain_and_constraints", [])[:8],
            "source_gaps": (self.agent.problem_analysis.get("initial_source_check") or {}).get("source_gaps", [])[:5],
            "remaining_unknowns": self.agent.problem_analysis.get("remaining_unknowns", [])[:5],
            "possible_solution_paths": [
                {
                    "id": path.get("id"),
                    "description": path.get("description"),
                    "risks": path.get("risks", [])[:3],
                }
                for path in paths[:5]
                if isinstance(path, dict)
            ],
            "recommended_path": recommended,
        }, ensure_ascii=False)

    def approach_history_summary_for_prompt(self) -> str:
        if not self.agent.approach_history:
            return "No completed approach attempts yet."
        history = self.agent.approach_history
        if len(history) > 10:
            selected: list[dict[str, Any] | None] = [
                *history[:3],
                None,
                *history[-7:],
            ]
            omitted_count = len(history) - 10
        else:
            selected = list(history)
            omitted_count = 0
        compact = []
        for item in selected:
            if item is None:
                compact.append({
                    "omitted_approach_attempts": omitted_count,
                    "note": "Middle approach summaries omitted; earliest and most recent attempts are retained.",
                })
                continue
            review = item.get("approach_review") or {}
            compact.append({
                "approach_attempt": item.get("approach_attempt"),
                "final_status": item.get("final_status"),
                "approach_decision": review.get("decision") or review.get("status"),
                "summary": self.prompt_excerpt(str(review.get("summary") or ""), 1000),
                "required_changes": self.clip_list_for_transcript(review.get("required_changes", [])),
                "runbook_updates": self.clip_list_for_transcript(review.get("runbook_updates", [])),
            })
        return json.dumps(compact, ensure_ascii=False)
