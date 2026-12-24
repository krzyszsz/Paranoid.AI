from __future__ import annotations

import re
from typing import Any

from .component import WorkflowComponent
from .transcript_text import (
    _normalize_workspace_path_text,
)


class Evidence(WorkflowComponent):
    """Assess artifact and validation evidence against accepted decisions."""

    def workspace_artifact_paths(self, evidence: dict[str, Any]) -> list[str]:
        files = self.agent.context.reviewer_prompt_files(evidence.get("workspace_files", []))
        return sorted({
            str(item.get("path"))
            for item in files
            if str(item.get("path") or "").strip() and not item.get("snapshot_boundary")
        })

    def evidence_findings(
        self,
        step: dict[str, Any],
        implementation: dict[str, Any],
        feedback_tool_evidence: dict[str, Any] | None = None,
    ) -> list[str]:
        """Return factual boundary failures without guessing task semantics."""
        findings: list[str] = []
        skipped = implementation.get("skipped_harness_files") or []
        if skipped:
            findings.append(
                "Implementation supplied invalid file entries or attempted to write harness-owned state: "
                + ", ".join(str(path) for path in skipped)
            )
        for failure in implementation.get("file_write_failures") or []:
            if isinstance(failure, dict):
                findings.append(
                    f"Model file write failed for {failure.get('path', '<unknown>')}: {failure.get('error', 'unknown error')}"
                )
            else:
                findings.append(f"Model file write failed: {failure}")

        evidence = feedback_tool_evidence or {}
        validation_results = evidence.get("validation_results") or []
        accepted_results = evidence.get("accepted_validation_results") or []
        reviewer_results = evidence.get("reviewer_validation_results") or []
        validation_commands = step.get("validation_commands") or []
        accepted_commands = evidence.get("accepted_validation_commands") or []
        reviewer_commands = evidence.get("reviewer_validation_commands") or []
        reviewer_round_passed = self.reviewer_validation_round_passed(evidence)
        # A rejected check is not a deliberate choice of non-command evidence.
        # A solver's request for replay is not independent validation.
        if step.get("_harness_needs_replacement_check") and not (
            validation_commands or accepted_commands or reviewer_commands
        ):
            findings.append(
                "All planned checks were rejected. No independent replacement check ran. "
                "Request a safe observation of the current work or revise the plan if execution is inappropriate."
            )
        if not reviewer_round_passed:
            if len(validation_results) != len(validation_commands):
                findings.append(
                    f"{step.get('id', 'step')} produced {len(validation_results)} reviewer-owned results for "
                    f"{len(validation_commands)} planned validation commands."
                )
            if len(accepted_results) != len(accepted_commands):
                findings.append(
                    f"{step.get('id', 'step')} produced {len(accepted_results)} reviewer-owned results for "
                    f"{len(accepted_commands)} accepted validation commands."
                )
        if len(reviewer_results) != len(reviewer_commands):
            findings.append(
                f"{step.get('id', 'step')} produced {len(reviewer_results)} results for "
                f"{len(reviewer_commands)} reviewer-requested validation commands."
            )
        if not reviewer_round_passed:
            accepted_all_passed = bool(accepted_results) and all(
                isinstance(result, dict)
                and self.command_returncode_matches_expected(result)
                and not result.get("timed_out")
                and not result.get("stopped_by_progress_review")
                for result in accepted_results
            )
            if not accepted_all_passed:
                findings.extend(self.command_result_findings(validation_results, "Planned validation"))
            findings.extend(self.command_result_findings(accepted_results, "Accepted validation rerun"))
        findings.extend(self.command_result_findings(reviewer_results, "Reviewer-requested validation"))
        findings.extend(self.step_persistent_artifact_findings(step))
        findings.extend(self.agent.environment.git_diff_findings(step, implementation, evidence))
        findings.extend(self.final_state_artifact_findings(evidence))
        return findings

    def step_persistent_artifact_findings(self, step: dict[str, Any]) -> list[str]:
        """Confirm that the step left every model-declared persistent path."""
        missing: list[str] = []
        for item in step.get("persistent_paths") or []:
            if not isinstance(item, str) or not item.strip():
                continue
            normalized = _normalize_workspace_path_text(item)
            if not (self.agent.workspace / normalized).exists():
                missing.append(normalized)
        if not missing:
            return []
        return [
            f"{step.get('id', 'step')} did not leave declared persistent path: {path}."
            for path in missing
        ]

    def final_state_artifact_findings(self, evidence: dict[str, Any]) -> list[str]:
        """Compare current files with an accepted explicit new-path policy."""
        final_state = self.agent.requirements.get("final_state")
        if not isinstance(final_state, dict) or final_state.get("allow_unrequested_new_paths") is not False:
            return []
        if self.agent.initial_project_paths_truncated:
            return []
        required = [
            _normalize_workspace_path_text(item)
            for item in final_state.get("required_project_paths", [])
            if isinstance(item, str) and item.strip()
        ]
        current = self.workspace_artifact_paths(evidence)
        unexpected = [
            path
            for path in current
            if path not in self.agent.initial_project_paths
            and not self.agent.runbook.path_matches_final_state(path, required)
        ]
        if not unexpected:
            return []
        rendered = ", ".join(unexpected[:12])
        if len(unexpected) > 12:
            rendered += f", and {len(unexpected) - 12} more"
        return [
            "Accepted final-state requirements disallow unrequested new project paths, but the current "
            f"workspace still contains: {rendered}."
        ]

    def command_result_findings(self, results: Any, label: str) -> list[str]:
        findings: list[str] = []
        if not isinstance(results, list):
            return [f"{label} results have an invalid non-list shape."]
        for result in results:
            if not isinstance(result, dict):
                findings.append(f"{label} produced an invalid result object: {result!r}")
                continue
            command = result.get("command")
            if result.get("timed_out"):
                findings.append(f"{label} timed out: {command}")
            if result.get("stopped_by_progress_review"):
                findings.append(f"{label} was stopped by progress review: {command}")
            if result.get("blocked_by_tool_verifier") or result.get("blocked_git_mutation"):
                findings.append(f"{label} was blocked before execution: {command}{self.command_failure_excerpt(result)}")
            if result.get("invalid_command"):
                findings.append(f"{label} had an invalid command payload: {command}{self.command_failure_excerpt(result)}")
            if result.get("spawn_error"):
                findings.append(f"{label} could not start: {command}{self.command_failure_excerpt(result)}")
            boundary_failure = any(result.get(key) for key in (
                "timed_out",
                "stopped_by_progress_review",
                "blocked_by_tool_verifier",
                "blocked_git_mutation",
                "invalid_command",
                "spawn_error",
            ))
            if not boundary_failure and not self.command_returncode_matches_expected(result):
                findings.append(
                    f"{label} returned {result.get('returncode')} but expected "
                    f"{result.get('expected_returncode', 0)}: {command}{self.command_failure_excerpt(result)}"
                )
        return list(dict.fromkeys(findings))

    def command_failure_excerpt(self, result: dict[str, Any], *, limit: int = 700) -> str:
        """Return a bounded output excerpt for deterministic repair findings."""
        chunks = []
        stdout = str(result.get("stdout") or "").strip()
        stderr = str(result.get("stderr") or "").strip()
        if stdout:
            chunks.append(f"stdout: {stdout}")
        if stderr:
            chunks.append(f"stderr: {stderr}")
        if not chunks:
            return ""
        text = " | ".join(chunks)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > limit:
            text = "..." + text[-limit:]
        return f". Output excerpt: {text}"

    def command_returncode_matches_expected(self, result: dict[str, Any]) -> bool:
        """Return True when a command produced its accepted outcome.

        Negative-path validation is legitimate. For example, argparse should
        exit with code 2 when a required CLI argument is missing. The command
        schema therefore supports expected_returncode so the reviewer can check
        error messages without the deterministic gate treating the test itself
        as failed. A progress reviewer may also end an open-ended observation
        after its intended evidence is present; that outcome is recorded
        separately from the synthetic process return code.
        """
        if any(result.get(key) for key in (
            "timed_out",
            "blocked_by_tool_verifier",
            "blocked_git_mutation",
            "invalid_command",
            "spawn_error",
        )):
            return False
        if result.get("satisfied_by_progress_review") is True:
            return True
        if result.get("stopped_by_progress_review"):
            return False
        expected = int(result.get("expected_returncode", 0))
        return int(result.get("returncode", 0)) == expected

    def reviewer_validation_round_passed(self, evidence: dict[str, Any]) -> bool:
        """Return whether a complete reviewer-selected evidence round passed.

        A reviewer requests this round after seeing the original validation and
        its failure. When every requested check runs successfully, the original
        command failures remain visible evidence for causal review but are no
        longer automatic artifact blockers. The reviewer still decides whether
        the fresh checks actually close the stated gap.
        """
        commands = evidence.get("reviewer_validation_commands")
        results = evidence.get("reviewer_validation_results")
        if not isinstance(commands, list) or not commands:
            return False
        if not isinstance(results, list) or len(results) != len(commands):
            return False
        return all(
            isinstance(result, dict)
            and self.command_returncode_matches_expected(result)
            and not result.get("timed_out")
            and not result.get("stopped_by_progress_review")
            for result in results
        )

    def project_evidence_findings(
        self,
        step_results: list[dict[str, Any]],
        feedback_tool_evidence: dict[str, Any] | None = None,
    ) -> list[str]:
        """Return final factual workflow and command failures for model review."""
        findings: list[str] = []
        evidence = feedback_tool_evidence or {}
        reviewer_round_passed = self.reviewer_validation_round_passed(evidence)
        final_validations = {
            str(item.get("step_id")): item
            for item in evidence.get("step_validations", [])
            if isinstance(item, dict)
        }
        for step_result in step_results:
            if not isinstance(step_result, dict):
                findings.append(f"Invalid step result object: {step_result!r}")
                continue
            step_id = str(step_result.get("step_id"))
            status = str(step_result.get("status") or "")
            if status in {"superseded", "rescheduled"}:
                continue
            validation = final_validations.get(step_id)
            if status != "resolved" and not self.skipped_step_is_superseded_by_final_evidence(
                step_result,
                validation,
            ):
                findings.append(f"Step {step_id} ended with status {status or 'missing'}.")
            attempts = step_result.get("attempts") or []
            if not attempts:
                findings.append(f"Step {step_id} has no implementation attempts.")
            for attempt in attempts[-1:]:
                implementation = attempt.get("implementation") if isinstance(attempt, dict) else None
                if not isinstance(implementation, dict):
                    continue
                for failure in implementation.get("file_write_failures") or []:
                    findings.append(f"Step {step_id} has an unresolved model file-write failure: {failure}")

            if validation is None:
                continue
            planned_commands = validation.get("final_validation_commands_run") or []
            planned_results = validation.get("validation_results") or []
            accepted_commands = validation.get("accepted_validation_commands_run") or []
            accepted_results = validation.get("accepted_validation_results") or []
            if not reviewer_round_passed:
                if len(planned_results) != len(planned_commands):
                    findings.append(
                        f"Step {step_id} final validation produced {len(planned_results)} reviewer-owned results "
                        f"for {len(planned_commands)} commands."
                    )
                if len(accepted_results) != len(accepted_commands):
                    findings.append(
                        f"Step {step_id} accepted validation produced {len(accepted_results)} reviewer-owned results "
                        f"for {len(accepted_commands)} commands."
                    )
                accepted_all_passed = bool(accepted_results) and all(
                    isinstance(result, dict)
                    and self.command_returncode_matches_expected(result)
                    and not result.get("timed_out")
                    and not result.get("stopped_by_progress_review")
                    for result in accepted_results
                )
                if not accepted_all_passed:
                    findings.extend(
                        self.command_result_findings(planned_results, f"Step {step_id} final validation")
                    )
                findings.extend(
                    self.command_result_findings(accepted_results, f"Step {step_id} accepted validation")
                )
        reviewer_commands = evidence.get("reviewer_validation_commands") or []
        reviewer_results = evidence.get("reviewer_validation_results") or []
        if len(reviewer_results) != len(reviewer_commands):
            findings.append(
                "Final review produced "
                f"{len(reviewer_results)} results for {len(reviewer_commands)} reviewer-requested commands."
            )
        findings.extend(
            self.command_result_findings(reviewer_results, "Final reviewer-requested validation")
        )
        findings.extend(self.final_state_artifact_findings(evidence))
        return list(dict.fromkeys(findings))

    def skipped_step_is_superseded_by_final_evidence(
        self,
        step_result: dict[str, Any],
        validation: dict[str, Any] | None,
    ) -> bool:
        """Allow final review to rescue a bounded-retry skipped step.

        A step can exhaust its per-step review budget, then be corrected during
        final review. In that case the historical step status remains
        ``skipped_with_note`` even though the final workspace is now healthy.
        This helper keeps deterministic review strict by requiring fresh
        reviewer-owned command evidence before suppressing the historical status
        warning.
        """
        if step_result.get("status") != "skipped_with_note" or validation is None:
            return False
        results = list(validation.get("validation_results") or [])
        accepted_results = list(validation.get("accepted_validation_results") or [])
        all_results = results + accepted_results
        if not all_results:
            return False
        return all(
            self.command_returncode_matches_expected(result) and not result.get("timed_out")
            for result in all_results
        )

    def enforce_evidence_policy(
        self,
        review: dict[str, Any],
        evidence_findings: list[str],
        _review_mode: str,
    ) -> dict[str, Any]:
        if not evidence_findings:
            return review
        review = dict(review)
        if self.agent.decisions.status(review) not in {"resolved", "resolved_with_compromise", "skipped_with_note"}:
            existing = [str(item) for item in review.get("required_changes", [])]
            review["required_changes"] = existing + [item for item in evidence_findings if item not in existing]
            return review
        existing = [str(item) for item in review.get("required_changes", [])]
        review["status"] = "needs_rework"
        review["needs_rework"] = True
        first_finding = evidence_findings[0]
        review["summary"] = (
            "Please rework this step: deterministic evidence checks failed. "
            f"First finding: {first_finding}"
        )
        review["required_changes"] = existing + [item for item in evidence_findings if item not in existing]
        review.pop("compromise_note", None)
        return review
