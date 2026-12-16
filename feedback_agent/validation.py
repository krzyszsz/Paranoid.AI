from __future__ import annotations

from typing import Any

from .component import WorkflowComponent
from .workspace import (
    collect_workspace_files,
)


class Validation(WorkflowComponent):
    """Collect step and project evidence, tracking which checks may be repeated."""

    def step_feedback_tool_evidence(
        self,
        step: dict[str, Any],
        *,
        implementation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Collect the evidence the feedback agent can inspect directly.

        The feedback model is not trusted to merely believe the implementation
        model's report. Before each review, the harness takes a fresh workspace
        snapshot and runs the current plan step's validation commands. An exact
        command result from the current implementation attempt is reused rather
        than executed again. Distinct passing commands explicitly approved for
        replay are also run so stale plan commands do not trap the step in
        repeated implementation-only repairs.
        """
        validation_commands = list(step.get("validation_commands", []))
        accepted_validation_commands = self.accepted_validation_commands_from_implementation(implementation or {})
        planned_signatures = {self.command_signature(command) for command in validation_commands}
        accepted_validation_commands = [
            command
            for command in accepted_validation_commands
            if self.command_signature(command) not in planned_signatures
        ]
        implementation_results_by_signature: dict[tuple[tuple[str, ...], int], dict[str, Any]] = {}
        for result in (implementation or {}).get("commands") or []:
            if not isinstance(result, dict):
                continue
            if result.get("blocked_by_tool_verifier"):
                continue
            if "returncode" not in result:
                continue
            implementation_results_by_signature[
                self.command_signature(self.command_spec_from_result(result))
            ] = result

        validation_results: list[dict[str, Any] | None] = [None] * len(validation_commands)
        runnable_planned_commands: list[Any] = []
        runnable_planned_indexes: list[int] = []
        pending_replay_reviews: list[tuple[Any, dict[str, Any]]] = []
        for index, command in enumerate(validation_commands):
            prior_result = implementation_results_by_signature.get(self.command_signature(command))
            if prior_result is None:
                runnable_planned_commands.append(command)
                runnable_planned_indexes.append(index)
                continue
            reused_result = dict(prior_result)
            reused_result["reused_as_identical_plan_validation"] = True
            reused_result["evidence_source"] = (
                "Exact command result from the current implementation attempt; not executed a second time."
            )
            validation_results[index] = reused_result
            if (
                self.agent.evidence.command_returncode_matches_expected(reused_result)
                and not reused_result.get("timed_out")
                and not reused_result.get("stopped_by_progress_review")
                and not self.validation_reuse_decision_is_explicit(reused_result)
            ):
                pending_replay_reviews.append((command, reused_result))

        if pending_replay_reviews:
            replay_review = self.agent.tool_review.tool_call_verification_phase(
                [command for command, _result in pending_replay_reviews],
                source="validation_replay_review",
                context={
                    "step": step,
                    "purpose": (
                        "Replay-only review for exact plan commands that already ran in the current "
                        "implementation attempt. No command will execute during this decision."
                    ),
                    "already_executed_results": [
                        {
                            "index": index,
                            "returncode": result.get("returncode"),
                            "expected_returncode": result.get("expected_returncode", 0),
                            "returncode_matches_expected": self.agent.evidence.command_returncode_matches_expected(result),
                            "timed_out": bool(result.get("timed_out")),
                            "stopped_by_progress_review": bool(result.get("stopped_by_progress_review")),
                        }
                        for index, (_command, result) in enumerate(pending_replay_reviews)
                    ],
                },
            )
            replay_decisions = self.agent.tool_review.tool_verification_decisions(
                replay_review,
                len(pending_replay_reviews),
            )
            for index, (_command, result) in enumerate(pending_replay_reviews):
                decision = replay_decisions.get(index, {})
                result["validation_reuse_requested"] = True
                result["validation_reuse_reviewed"] = True
                result["validation_reuse_approved"] = (
                    decision.get("decision") == "approved"
                    and decision.get("reuse_as_validation") is True
                )
                result["validation_replay_review"] = {
                    "decision": decision.get("decision", "blocked"),
                    "reuse_as_validation": result["validation_reuse_approved"],
                    "reason": self.agent.context.prompt_excerpt(
                        str(decision.get("reason") or replay_review.get("summary") or ""),
                        800,
                    ),
                }

        all_commands = [*runnable_planned_commands, *accepted_validation_commands]
        all_results: list[dict[str, Any]] = []
        if self.agent.config.mcp_tools.terminal and all_commands:
            all_results = self.agent.tool_review.run_verified_commands(
                all_commands,
                source="step_feedback_validation",
                context={
                    "step": step,
                    "purpose": (
                        "Review the supplied commands as current step checks. Commands already executed in this "
                        "implementation attempt remain in separate raw evidence and are not repeated here. "
                        "Use each command's reuse_requested value and return one decision per index."
                    ),
                    "planned_command_count": len(runnable_planned_commands),
                    "accepted_command_count": len(accepted_validation_commands),
                },
            )
        split = len(runnable_planned_commands)
        for index, result in zip(runnable_planned_indexes, all_results[:split]):
            validation_results[index] = result
        accepted_validation_results = all_results[split:]
        complete_validation_results = [
            result
            if isinstance(result, dict)
            else {
                "command": validation_commands[index],
                "returncode": 125,
                "expected_returncode": 0,
                "returncode_matches_expected": False,
                "stdout": "",
                "stderr": "Validation command produced no result.",
                "timed_out": False,
                "missing_validation_result": True,
                "validation_reuse_approved": False,
            }
            for index, result in enumerate(validation_results)
        ]
        return {
            "kind": "step_feedback_tools",
            "step_id": step.get("id"),
            "workspace_files": collect_workspace_files(
                self.agent.workspace,
                self.agent.config.context_compaction.workspace_file_max_bytes,
                max_files=self.agent.config.context_compaction.workspace_snapshot_max_files,
                max_total_chars=self.agent.config.context_compaction.workspace_snapshot_max_chars,
            ),
            "validation_commands": validation_commands,
            "validation_results": complete_validation_results,
            "accepted_validation_commands": accepted_validation_commands,
            "accepted_validation_results": accepted_validation_results,
            "git": (
                self.agent.runbook.git_evidence()
                if self.agent.config.git_policy.enabled
                else {"enabled": False}
            ),
        }

    @staticmethod
    def validation_reuse_decision_is_explicit(result: dict[str, Any]) -> bool:
        """Return whether a verifier actually considered later replay."""
        return (
            result.get("validation_reuse_approved") is True
            or result.get("validation_reuse_reviewed") is True
        )

    def final_feedback_tool_evidence(self, step_results: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Re-run validation commands that still describe the final state.

        A plan may contain checks that are useful only at an intermediate step.
        The command protocol marks those explicitly with `final_state: false`;
        every other command is conservatively treated as a final-state assertion.

        The first draft plan can also contain a stale validation path that the
        agents corrected during the step. In that case final review still runs
        the original command, but it also re-runs the accepted validation command
        from the resolved step. Deterministic review can then distinguish stale
        plan evidence from a genuinely broken final project.
        """
        step_result_by_id = {
            str(item.get("step_id")): item
            for item in (step_results or [])
        }
        step_validations: list[dict[str, Any]] = []
        pending_runs: list[tuple[dict[str, Any], str, Any, dict[str, Any]]] = []
        for step in self.agent.plan_steps:
            commands = step.get("validation_commands", [])
            runnable_commands: list[Any] = []
            skipped_commands: list[dict[str, Any]] = []
            for command in commands:
                if not self.agent.command_checks.command_applies_to_final_state(command):
                    skipped_commands.append({
                        "command": command,
                        "reason": (
                            "Skipped during final review because the command explicitly sets final_state=false."
                        ),
                    })
                else:
                    runnable_commands.append(command)
            accepted_commands = self.accepted_validation_commands_for_step(
                step_result_by_id.get(str(step.get("id")), {})
            )
            accepted_commands_run: list[Any] = []
            accepted_commands_skipped: list[dict[str, Any]] = []
            runnable_signatures = {
                self.command_signature(existing)
                for existing in runnable_commands
            }
            for command in accepted_commands:
                if self.command_signature(command) in runnable_signatures:
                    continue
                if not self.agent.command_checks.command_applies_to_final_state(command):
                    accepted_commands_skipped.append({
                        "command": command,
                        "reason": (
                            "Skipped during final review because this accepted command explicitly sets "
                            "final_state=false."
                        ),
                    })
                    continue
                accepted_commands_run.append(command)
            validation = {
                "step_id": step.get("id"),
                "validation_commands": commands,
                "final_validation_commands_run": runnable_commands,
                "final_validation_commands_skipped": skipped_commands,
                "validation_results": [],
                "accepted_validation_commands_run": accepted_commands_run,
                "accepted_validation_commands_skipped": accepted_commands_skipped,
                "accepted_validation_results": [],
            }
            step_validations.append(validation)
            compact_step = {
                "id": step.get("id"),
                "title": step.get("title"),
                "acceptance_criteria": step.get("acceptance_criteria", []),
            }
            for command in runnable_commands:
                pending_runs.append((validation, "validation_results", command, {
                    "step": compact_step,
                    "evidence_kind": "accepted_plan_validation",
                }))
            for command in accepted_commands_run:
                pending_runs.append((validation, "accepted_validation_results", command, {
                    "step": compact_step,
                    "evidence_kind": "accepted_implementation_validation",
                }))
        if self.agent.config.mcp_tools.terminal and pending_runs:
            self.run_final_validation_batches(pending_runs)
        return {
            "kind": "final_feedback_tools",
            "workspace_files": collect_workspace_files(
                self.agent.workspace,
                self.agent.config.context_compaction.workspace_file_max_bytes,
                max_files=self.agent.config.context_compaction.workspace_snapshot_max_files,
                max_total_chars=self.agent.config.context_compaction.workspace_snapshot_max_chars,
            ),
            "step_validations": step_validations,
            "git": (
                self.agent.runbook.git_evidence()
                if self.agent.config.git_policy.enabled
                else {"enabled": False}
            ),
        }

    def run_final_validation_batches(
        self,
        pending_runs: list[tuple[dict[str, Any], str, Any, dict[str, Any]]],
        *,
        batch_size: int = 12,
    ) -> None:
        """Verify final-state commands in bounded batches, then route evidence.

        One verifier response still contains an explicit decision for every
        command index. Batching only removes repeated model setup and repeated
        copies of the same workflow history.
        """
        for start in range(0, len(pending_runs), max(1, batch_size)):
            batch = pending_runs[start:start + max(1, batch_size)]
            commands = [entry[2] for entry in batch]
            command_contexts = [
                {
                    "index": index,
                    "step": entry[3]["step"],
                    "evidence_kind": entry[3]["evidence_kind"],
                }
                for index, entry in enumerate(batch)
            ]
            results = self.agent.tool_review.run_verified_commands(
                commands,
                source="final_feedback_validation",
                context={
                    "purpose": (
                        "Final-review rerun of accepted plan and implementation validation. "
                        "Each command_contexts entry supplies the matching command index and step boundary."
                    ),
                    "command_contexts": command_contexts,
                },
            )
            for (validation, result_key, _command, _context), result in zip(batch, results):
                validation[result_key].append(result)

    def accepted_validation_commands_for_step(self, step_result: dict[str, Any]) -> list[Any]:
        """Return explicitly declared validation commands from an accepted attempt.

        Implementation turns can contain setup or cleanup commands. Final review
        must not replay those blindly. This helper extracts only commands that
        already passed in the accepted step and were marked `validation: true`,
        so they can be rerun as reviewer-owned evidence.
        """
        commands: list[Any] = []
        seen: set[tuple[tuple[str, ...], int]] = set()
        for attempt in reversed(step_result.get("attempts") or []):
            review_status = self.agent.decisions.status(attempt.get("review") or {})
            if review_status not in {"resolved", "resolved_with_compromise", "skipped_with_note", ""}:
                continue
            implementation = attempt.get("implementation") or {}
            for result in implementation.get("commands") or []:
                if not self.agent.evidence.command_returncode_matches_expected(result) or result.get("timed_out"):
                    continue
                if result.get("declared_validation") is not True:
                    continue
                if result.get("validation_reuse_approved") is not True:
                    continue
                command = self.command_spec_from_result(result)
                signature = self.command_signature(command)
                if signature in seen:
                    continue
                seen.add(signature)
                commands.append(command)
            if commands:
                break
        return commands

    def accepted_validation_commands_from_implementation(self, implementation: dict[str, Any]) -> list[Any]:
        """Return passing commands explicitly declared as reusable validation."""
        commands: list[Any] = []
        seen: set[tuple[tuple[str, ...], int]] = set()
        for result in implementation.get("commands") or []:
            if not self.agent.evidence.command_returncode_matches_expected(result) or result.get("timed_out"):
                continue
            if result.get("declared_validation") is not True:
                continue
            if result.get("validation_reuse_approved") is not True:
                continue
            command = self.command_spec_from_result(result)
            signature = self.command_signature(command)
            if signature in seen:
                continue
            seen.add(signature)
            commands.append(command)
        return commands

    def review_has_passing_accepted_validation(self, review: dict[str, Any]) -> bool:
        """Return whether distinct replacement checks passed reviewer-owned replay."""
        evidence = review.get("feedback_tool_evidence") if isinstance(review, dict) else None
        if not isinstance(evidence, dict):
            return False
        commands = evidence.get("accepted_validation_commands")
        results = evidence.get("accepted_validation_results")
        if not isinstance(commands, list) or not commands:
            return False
        if not isinstance(results, list) or len(results) != len(commands):
            return False
        return all(
            isinstance(result, dict)
            and self.agent.evidence.command_returncode_matches_expected(result)
            and not result.get("timed_out")
            and not result.get("stopped_by_progress_review")
            and not result.get("blocked_by_tool_verifier")
            and not result.get("blocked_git_mutation")
            for result in results
        )

    def adopt_accepted_validation_commands_for_step(
        self,
        step: dict[str, Any],
        attempt: dict[str, Any],
    ) -> bool:
        """Carry all passing validation coverage into the accepted runbook.

        A repair attempt may fix an invalid validator without needing a full
        requirements rewrite. Keep planned commands that passed reviewer-owned
        execution, discard stale planned commands when a passing replacement is
        available, and add passing implementation validation. Replacing the
        entire list with only the newest command can silently lose happy-path or
        negative-path coverage before final review.
        """
        implementation = attempt.get("implementation") or {}
        accepted_commands = self.accepted_validation_commands_from_implementation(implementation)
        current = list(step.get("validation_commands") or [])
        review = attempt.get("review") if isinstance(attempt.get("review"), dict) else {}
        evidence = review.get("feedback_tool_evidence") if isinstance(review, dict) else {}
        planned_results = evidence.get("validation_results") if isinstance(evidence, dict) else []
        if isinstance(planned_results, list) and len(planned_results) == len(current):
            retained_planned = []
            for command, result in zip(current, planned_results):
                if not (
                    isinstance(result, dict)
                    and self.agent.evidence.command_returncode_matches_expected(result)
                    and not result.get("timed_out")
                    and not result.get("stopped_by_progress_review")
                ):
                    continue
                if (
                    "validation_reuse_approved" in result
                    and result.get("validation_reuse_approved") is not True
                ):
                    retained_planned.append(self.command_with_final_state(command, False))
                else:
                    retained_planned.append(command)
        else:
            # Older summaries may not carry the review evidence. Preserve the
            # established replacement behavior in that compatibility case.
            retained_planned = []
        commands: list[Any] = []
        seen: set[tuple[tuple[str, ...], int]] = set()
        for command in [*retained_planned, *accepted_commands]:
            signature = self.command_signature(command)
            if signature in seen:
                continue
            seen.add(signature)
            commands.append(command)
        if commands == current:
            return False
        step["validation_commands"] = commands
        self.agent.requirements["plan"] = self.agent.plan_steps
        self.agent.runbook.append_plan_note(
            f"[{step.get('id', 'step')}] updated validation commands from passing evidence and verifier replay decisions."
        )
        return True

    @staticmethod
    def command_with_final_state(command: Any, final_state: bool) -> dict[str, Any]:
        if isinstance(command, dict):
            updated = dict(command)
        else:
            updated = {"cmd": list(command) if isinstance(command, list) else command}
        updated["final_state"] = final_state
        return updated

    def command_spec_from_result(self, result: dict[str, Any]) -> Any:
        command = [str(part) for part in (result.get("command") or [])]
        expected = int(result.get("expected_returncode", 0))
        metadata = result.get("command_metadata") if isinstance(result.get("command_metadata"), dict) else {}
        spec: dict[str, Any] = {"cmd": command}
        if expected:
            spec["expected_returncode"] = expected
        if metadata.get("timeout_explicit"):
            timeout = result.get("timeout_seconds")
            if timeout is None and result.get("hard_timeout_disabled") is True:
                timeout = 0
            if isinstance(timeout, bool) or not isinstance(timeout, int):
                raise ValueError("Executed command evidence has inconsistent explicit timeout metadata.")
            spec["timeout_seconds"] = timeout
        if result.get("final_state") is False:
            spec["final_state"] = False
        return spec if len(spec) > 1 else command

    def command_signature(self, command: Any) -> tuple[tuple[str, ...], int]:
        if isinstance(command, dict):
            parts = command.get("cmd") or []
            expected = int(command.get("expected_returncode", 0))
        else:
            parts = command
            expected = 0
        return tuple(str(part) for part in parts), expected
