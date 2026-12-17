from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .prompts import (
    JSON_OUTPUT_RULES,
    TOOL_PROGRESS_REVIEW_CONTRACT,
    TOOL_REVIEW_PAYLOAD_DECISION_GATE,
    _review_payload_text,
)
from .workspace import (
    run_commands,
)


class ToolReview(WorkflowComponent):
    """Verify proposed commands and review long-running calls."""

    def run_verified_commands(
        self,
        commands: list[list[str] | dict[str, Any]],
        *,
        source: str,
        context: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not commands:
            return []
        verification = self.tool_call_verification_phase(commands, source=source, context=context or {})
        decisions = self.tool_verification_decisions(verification, len(commands))
        results: list[dict[str, Any] | None] = [None] * len(commands)
        runnable: list[Any] = []
        runnable_indexes: list[int] = []
        for index, command in enumerate(commands):
            decision = decisions.get(index)
            if not isinstance(decision, dict) or decision.get("decision") != "approved":
                if not isinstance(decision, dict):
                    decision = {
                        "index": index,
                        "decision": "blocked",
                        "risk_level": "high",
                        "reason": "No explicit structured verifier approval was available for this command.",
                    }
                results[index] = self.blocked_tool_result(command, decision, verification)
                continue
            runnable.append(command)
            runnable_indexes.append(index)
        if runnable:
            executed = run_commands(
                self.agent.workspace,
                runnable,
                self.agent.config.runtime.command_timeout_seconds,
                self.agent.config.runtime.max_command_timeout_seconds,
                output_limit_chars=self.agent.config.context_compaction.tool_output_max_chars,
                progress_callback=self.running_tool_progress_reviewer(source=source, context=context or {}),
                progress_interval_seconds=self.agent.config.runtime.command_progress_review_interval_seconds,
                progress_min_interval_seconds=self.agent.config.runtime.command_progress_review_min_interval_seconds,
                progress_max_interval_seconds=self.agent.config.runtime.command_progress_review_max_interval_seconds,
                approve_action=self.agent.approve_action,
            )
            for index, command, result in zip(runnable_indexes, runnable, executed):
                result["tool_verification"] = decisions[index]
                result["validation_reuse_requested"] = (
                    decisions[index].get("reuse_requested") is True
                )
                result["validation_reuse_reviewed"] = result["validation_reuse_requested"]
                result["validation_reuse_approved"] = (
                    decisions[index].get("reuse_as_validation") is True
                )
                results[index] = result
        return [result for result in results if result is not None]

    def running_tool_progress_reviewer(
        self,
        *,
        source: str,
        context: dict[str, Any],
    ):
        """Return a callback that lets the feedback model review a live command.

        The process runner owns draining and bounding stdout/stderr. This
        callback owns the model decision: continue, stop with sufficient
        evidence, or terminate unsuccessfully based on the
        active request, plan state, previous repair history, and a compact live
        output snapshot. It deliberately does not encode task-specific answers.
        """
        if self.agent.config.runtime.command_progress_review_interval_seconds <= 0:
            return None

        def review(snapshot: dict[str, Any]) -> dict[str, Any]:
            bounded_context = self.agent.context.clip_nested_for_transcript(
                context,
                string_limit=1200,
                list_limit=20,
            )
            prompt = {
                "phase": "TOOL_PROGRESS_REVIEW_PHASE",
                "source": source,
                "context": bounded_context,
                "workflow_state": self.agent.context.prompt_excerpt(self.agent.runbook.workflow_state_for_prompt(
                    context.get("step") if isinstance(context.get("step"), dict) else None
                ), 12000),
                "running_command": self.compact_running_tool_snapshot(snapshot),
                "runtime_policy": {
                    "workspace": str(self.agent.workspace),
                    "configured_timeout_seconds": snapshot.get("timeout_seconds"),
                    "progress_review_interval_seconds": self.agent.config.runtime.command_progress_review_interval_seconds,
                    "progress_review_min_interval_seconds": self.agent.config.runtime.command_progress_review_min_interval_seconds,
                    "progress_review_max_interval_seconds": self.agent.config.runtime.command_progress_review_max_interval_seconds,
                    "progress_review_request_timeout_seconds": (
                        self.agent.config.runtime.command_progress_review_request_timeout_seconds
                    ),
                    "tool_output_max_chars": self.agent.config.context_compaction.tool_output_max_chars,
                },
                "expected_json": {
                    "decision": "<choose a permitted decision>",
                    "summary": "why continue, stop satisfied, or terminate",
                    "evidence": ["specific observed fact"],
                    "risks": ["risk"],
                    "next_check_seconds": self.agent.config.runtime.command_progress_review_interval_seconds,
                },
            }
            try:
                raw = self.agent.model_turns.feedback_chat(
                    "TOOL_PROGRESS_REVIEW_PHASE\n"
                    "A terminal command is still running. Decide whether it remains useful for the current task. "
                    "Use the transcript, workflow state, and bounded live output snapshot. Do not stop it just "
                    "because it has been running for a while, and do not continue it just because an earlier model "
                    "asked for it. First classify the observed state using the original request and current step. "
                    "Choose stop_satisfied only when that state is explicitly a successful intended observation and "
                    "further execution is unnecessary; later step review still decides whether the evidence completes "
                    "the work. Mere evidence that a command is blocked is not success. Choose terminate when the "
                    "command is wrong, unsafe, waiting for unavailable input, in a hopeless loop, or when the original "
                    "request defines the observed state as unsuccessful. If stop_satisfied and terminate both appear "
                    "plausible, preserve the original request's explicit success or failure meaning. Otherwise "
                    "continue only when another interval can plausibly add material "
                    "evidence, state what that evidence would be, and set a sensible next_check_seconds. Heartbeats, "
                    "health checks, elapsed time, and repeated generic log lines are observability, not task progress "
                    "unless the user requested monitoring.\n"
                    f"{JSON_OUTPUT_RULES}\n"
                    + _review_payload_text(prompt),
                    progress_review_timeout_seconds=(
                        self.agent.config.runtime.command_progress_review_request_timeout_seconds
                    ),
                )
                parsed = self.agent.response_repair.extract_json_or_retry(
                    raw,
                    phase="TOOL_PROGRESS_REVIEW_PHASE",
                    contract=TOOL_PROGRESS_REVIEW_CONTRACT,
                    feedback=True,
                    progress_review_timeout_seconds=(
                        self.agent.config.runtime.command_progress_review_request_timeout_seconds
                    ),
                )
            except Exception as exc:
                parsed = {
                    "status": "continue",
                    "decision": "continue",
                    "summary": f"Progress reviewer output was malformed; continued running command: {exc}",
                    "evidence": ["No parseable progress-review decision was available."],
                    "risks": ["A malformed review cannot safely justify terminating a previously approved command."],
                    "next_check_seconds": self.agent.config.runtime.command_progress_review_interval_seconds,
                    "protocol_error": True,
                    "review_error": clamp_text(str(exc), 1200, marker="progress review error truncated"),
                }
            normalized = self.normalize_running_tool_review(parsed)
            normalized["running_command"] = self.compact_running_tool_review_snapshot(prompt["running_command"])
            self.agent.conversation.append(
                "user",
                "TOOL_PROGRESS_REVIEW_RESULT:\n"
                + json.dumps(self.compact_running_tool_review_for_transcript(normalized), indent=2),
            )
            return normalized

        return review

    def compact_running_tool_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        limit = max(1000, min(self.agent.config.context_compaction.tool_output_max_chars, 8000))
        stdout = str(snapshot.get("stdout", ""))
        stderr = str(snapshot.get("stderr", ""))
        return {
            "command_index": snapshot.get("command_index"),
            "command": self.agent.context.compact_command_for_prompt(snapshot.get("command"), limit=3000),
            "cwd": snapshot.get("cwd"),
            "elapsed_seconds": snapshot.get("elapsed_seconds"),
            "timeout_seconds": snapshot.get("timeout_seconds"),
            "hard_timeout_disabled": snapshot.get("hard_timeout_disabled"),
            "review_count": snapshot.get("review_count"),
            "returncode": snapshot.get("returncode"),
            "stdout_bytes": snapshot.get("stdout_bytes"),
            "stderr_bytes": snapshot.get("stderr_bytes"),
            "stdout_truncated": snapshot.get("stdout_truncated"),
            "stderr_truncated": snapshot.get("stderr_truncated"),
            "stdout": self.agent.context.prompt_excerpt(stdout, limit),
            "stderr": self.agent.context.prompt_excerpt(stderr, limit),
        }

    def normalize_running_tool_review(self, review: dict[str, Any]) -> dict[str, Any]:
        review = dict(review)
        supplied_decision = review.get("decision")
        decision = str(supplied_decision or "").strip()
        if decision not in {"continue", "stop_satisfied", "terminate"}:
            decision = "continue"
            review["protocol_error"] = True
        review["decision"] = decision
        review["status"] = decision
        if not review.get("summary"):
            summary_by_decision = {
                "continue": "Progress review allowed the running command to continue.",
                "stop_satisfied": "Progress review found sufficient evidence and ended the running command.",
                "terminate": "Progress review terminated the running command without satisfying it.",
            }
            review["summary"] = summary_by_decision[decision]
        try:
            next_check = int(review.get("next_check_seconds", self.agent.config.runtime.command_progress_review_interval_seconds))
        except (TypeError, ValueError):
            next_check = self.agent.config.runtime.command_progress_review_interval_seconds
        next_check = max(
            self.agent.config.runtime.command_progress_review_min_interval_seconds,
            next_check,
        )
        if self.agent.config.runtime.command_progress_review_max_interval_seconds > 0:
            next_check = min(next_check, self.agent.config.runtime.command_progress_review_max_interval_seconds)
        review["next_check_seconds"] = next_check
        if not isinstance(review.get("evidence"), list):
            review["evidence"] = [str(review.get("evidence") or review.get("summary") or "")]
        if not isinstance(review.get("risks"), list):
            review["risks"] = [str(review.get("risks") or "")]
        return review

    def compact_running_tool_review_for_transcript(self, review: dict[str, Any]) -> dict[str, Any]:
        running_command = review.get("running_command") if isinstance(review.get("running_command"), dict) else {}
        return {
            "status": review.get("status"),
            "decision": review.get("decision"),
            "summary": self.agent.context.prompt_excerpt(str(review.get("summary") or ""), 1000),
            "running_command": running_command,
            "evidence": self.agent.context.clip_list_for_transcript(review.get("evidence", [])),
            "risks": self.agent.context.clip_list_for_transcript(review.get("risks", [])),
            "next_check_seconds": review.get("next_check_seconds"),
        }

    def compact_running_tool_review_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        return {
            "command": snapshot.get("command"),
            "cwd": snapshot.get("cwd"),
            "elapsed_seconds": snapshot.get("elapsed_seconds"),
            "timeout_seconds": snapshot.get("timeout_seconds"),
            "hard_timeout_disabled": snapshot.get("hard_timeout_disabled"),
            "review_count": snapshot.get("review_count"),
            "stdout_bytes": snapshot.get("stdout_bytes"),
            "stderr_bytes": snapshot.get("stderr_bytes"),
            "stdout_truncated": snapshot.get("stdout_truncated"),
            "stderr_truncated": snapshot.get("stderr_truncated"),
            "stdout_excerpt": self.agent.context.prompt_excerpt(str(snapshot.get("stdout") or ""), 800),
            "stderr_excerpt": self.agent.context.prompt_excerpt(str(snapshot.get("stderr") or ""), 800),
        }

    def tool_call_verification_phase(
        self,
        commands: list[Any],
        *,
        source: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        all_deterministic = self.agent.command_checks.deterministic_tool_call_findings(commands, source=source, context=context)
        advisory_findings = [
            finding for finding in all_deterministic
            if str(finding.get("enforcement") or "").lower() == "advisory"
        ]
        deterministic = [
            finding for finding in all_deterministic
            if str(finding.get("enforcement") or "").lower() != "advisory"
        ]
        critical_reasoning = self.tool_verification_needs_critical_reasoning(
            commands,
            source=source,
            deterministic_findings=deterministic,
            advisory_findings=advisory_findings,
        )
        deterministic_indexes: set[int] = set()
        for finding in deterministic:
            try:
                index = int(finding.get("index", -1))
            except (TypeError, ValueError):
                continue
            if 0 <= index < len(commands):
                deterministic_indexes.add(index)
        if deterministic and len(deterministic_indexes) == len(commands):
            review = self.normalize_tool_verification(
                {
                    "status": "blocked",
                    "summary": "Deterministic tool-call blockers rejected one or more commands before model review.",
                    "commands": [],
                    "deterministic_only": True,
                },
                commands,
                deterministic,
                source=source,
                context=context,
            )
            review["advisory_findings"] = advisory_findings
            self.agent.conversation.append(
                "user",
                "TOOL_CALL_VERIFICATION_RESULT:\n"
                + json.dumps(self.compact_tool_verification_for_transcript(review), indent=2),
            )
            return review
        bounded_context = self.agent.context.clip_nested_for_transcript(
            context,
            string_limit=1200,
            list_limit=20,
        )
        prompt = {
            "phase": "TOOL_CALL_VERIFICATION_PHASE",
            "source": source,
            "commands": [
                {
                    "index": index,
                    "command": command,
                    "reuse_requested": self.tool_validation_reuse_requested(command, source),
                }
                for index, command in enumerate(commands)
            ],
            "context": bounded_context,
            "workflow_state": self.agent.context.prompt_excerpt(
                self.agent.runbook.workflow_state_for_prompt(
                    context.get("step") if isinstance(context.get("step"), dict) else None
                ),
                6000,
            ),
            "deterministic_findings": deterministic,
            "advisory_findings": advisory_findings,
            "runtime_policy": {
                "workspace": str(self.agent.workspace),
                "default_timeout_seconds": self.agent.config.runtime.command_timeout_seconds,
                "max_timeout_seconds": self.agent.config.runtime.max_command_timeout_seconds,
                "timeout_zero_means": "no hard wall-clock deadline; progress review decides continuation",
                "progress_review_interval_seconds": self.agent.config.runtime.command_progress_review_interval_seconds,
                "progress_review_max_interval_seconds": self.agent.config.runtime.command_progress_review_max_interval_seconds,
                "tool_output_max_chars": self.agent.config.context_compaction.tool_output_max_chars,
                "terminal_enabled": self.agent.config.mcp_tools.terminal,
            },
            "expected_json": {
                "commands": [
                    {
                        "index": index,
                        "decision": "approved",
                        "reuse_as_validation": False,
                        "risk_level": "low",
                        "reason": "reason",
                        "safer_alternative": "optional",
                    }
                    for index in range(len(commands))
                ],
            },
        }
        replay_only = source == "validation_replay_review"
        review_instruction = (
            "These exact commands already ran in the current implementation attempt. Do not execute or "
            "retroactively re-judge that completed call. Decide whether a future invocation is safe and whether "
            "it may be replayed as validation. "
            if replay_only
            else "Review every supplied command before its current execution. "
        )
        raw = self.agent.model_turns.feedback_chat(
            "TOOL_CALL_VERIFICATION_PHASE\n"
            + review_instruction
            + "Use current workflow context and return one decision for each supplied index. Block concrete safety, "
            "targeting, quoting, control-flow, false-result, or progress-review defects. Deterministic blockers are "
            "authoritative observations; advisories require judgment. Decide execution separately from replay. "
            "Replay must add useful current evidence, not merely be safe or possible. For a no-deadline or "
            "progress-reviewed command, keep reuse false unless a fresh later run is necessary to judge final "
            "state; the retained result already proves the execution event. A command that creates, deletes, or "
            "overwrites project state may be approved as implementation, but never for validation replay. "
            "A missing hard deadline alone is not a "
            "defect. Do not reuse decisions from older turns.\n"
            f"{JSON_OUTPUT_RULES}\n"
            + _review_payload_text(prompt, TOOL_REVIEW_PAYLOAD_DECISION_GATE),
            critical_reasoning=critical_reasoning,
        )
        try:
            review = self.agent.response_repair.extract_json_or_retry(
                raw,
                phase="TOOL_CALL_VERIFICATION_PHASE",
                contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
                feedback=True,
                critical_reasoning=critical_reasoning,
            )
        except Exception as exc:
            review = {
                "status": "blocked",
                "summary": f"Tool verifier returned malformed or off-contract JSON: {exc}",
                "commands": [
                    {
                        "index": index,
                        "decision": "blocked",
                        "risk_level": "medium",
                        "reason": "Verifier output was malformed or off-contract; retry with clearer command intent.",
                    }
                    for index, _command in enumerate(commands)
                ],
                "repair_error": str(exc),
            }
        context_issue = self.tool_verification_context_issue(review, len(commands))
        if context_issue:
            repair_raw = self.agent.model_turns.feedback_chat(
                "TOOL_CALL_VERIFICATION_CONTEXT_REPAIR\n"
                "Your response used the tool-verification schema but did not provide exactly one current decision "
                f"for every supplied command index: {context_issue}\n"
                "Answer the same verification question again. Use each index from the authoritative commands array "
                "exactly once; do not substitute commands from older chat turns.\n\n"
                + _review_payload_text(prompt, TOOL_REVIEW_PAYLOAD_DECISION_GATE),
                critical_reasoning=True,
            )
            repaired = self.agent.response_repair.extract_json_or_retry(
                repair_raw,
                phase="TOOL_CALL_VERIFICATION_PHASE",
                contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
                feedback=True,
                critical_reasoning=True,
            )
            repaired_issue = self.tool_verification_context_issue(repaired, len(commands))
            if repaired_issue:
                review = {
                    "status": "blocked",
                    "summary": (
                        "Tool verification remained incomplete after contextual protocol repair; "
                        "commands require explicit current approval before execution."
                    ),
                    "commands": [
                        {
                            "index": index,
                            "decision": "blocked",
                            "risk_level": "medium",
                            "reason": repaired_issue,
                        }
                        for index in range(len(commands))
                    ],
                    "review_protocol_error": True,
                    "context_error": repaired_issue,
                }
            else:
                review = repaired
        review = self.normalize_tool_verification(
            review,
            commands,
            deterministic,
            source=source,
            context=context,
        )
        review["advisory_findings"] = advisory_findings
        self.agent.conversation.append(
            "user",
            "TOOL_CALL_VERIFICATION_RESULT:\n"
            + json.dumps(self.compact_tool_verification_for_transcript(review), indent=2),
        )
        return review

    @staticmethod
    def tool_verification_needs_critical_reasoning(
        commands: list[Any],
        *,
        source: str,
        deterministic_findings: list[dict[str, Any]],
        advisory_findings: list[dict[str, Any]],
    ) -> bool:
        """Escalate reviews whose mistakes can have disproportionate impact.

        This classification is deliberately about execution mechanics, not the
        task domain. Straightforward read-only argv calls use the normal budget;
        repairs, shell programs, external transfers, and mutation-capable tools
        receive more reasoning room.
        """
        if source == "final_correction" or deterministic_findings or advisory_findings:
            return True

        mutation_tools = {
            "chmod", "chown", "cp", "dd", "fdisk", "mount", "mv", "parted",
            "rm", "sudo", "su", "umount", "wipefs",
        }
        shell_tools = {"bash", "dash", "sh", "zsh"}
        external_transfer_tools = {"curl", "rsync", "scp", "ssh", "wget"}
        for command in commands:
            command_value = command.get("cmd") if isinstance(command, dict) else command
            if not isinstance(command_value, list) or not command_value:
                continue
            executable = Path(str(command_value[0])).name.lower()
            if (
                executable in mutation_tools
                or executable in external_transfer_tools
                or executable.startswith("mkfs")
            ):
                return True
            if executable in shell_tools and len(command_value) >= 3:
                script = str(command_value[2])
                sensitive_tools = mutation_tools | external_transfer_tools
                if any(
                    re.search(rf"(?:^|(?:&&|\|\||[;&|])\s*){re.escape(tool)}\b", script)
                    for tool in sensitive_tools
                ):
                    return True
        return False

    @staticmethod
    def tool_validation_reuse_requested(command: Any, source: str) -> bool:
        """Return whether this verification also asks permission for later replay."""
        if source in {"step_feedback_validation", "validation_replay_review"}:
            return True
        return isinstance(command, dict) and command.get("validation") is True

    @staticmethod
    def tool_verification_context_issue(review: dict[str, Any], command_count: int) -> str:
        """Require one unambiguous verifier decision for each current command."""
        items = review.get("commands")
        if not isinstance(items, list):
            return "commands is not a list"
        indexes = [item.get("index") for item in items if isinstance(item, dict)]
        if len(indexes) != len(items):
            return "commands contains a non-object decision"
        if any(isinstance(index, bool) or not isinstance(index, int) for index in indexes):
            return "every command decision index must be an integer"
        expected = list(range(command_count))
        if sorted(indexes) != expected:
            return f"received indexes {indexes}; expected each of {expected} exactly once"
        return ""

    def normalize_tool_verification(
        self,
        review: dict[str, Any],
        commands: list[Any],
        deterministic: list[dict[str, Any]],
        *,
        source: str = "",
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        review = dict(review)
        review["source"] = source
        review_status = str(review.get("status") or "").strip()
        default_to_blocked = bool(review.get("needs_rework")) or review_status != "approved"
        default_reason = str(review.get("summary") or "Verifier did not explicitly approve this command.")
        existing: dict[int, dict[str, Any]] = {}
        for item in review.get("commands", []):
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index", -1))
            except (TypeError, ValueError):
                continue
            existing[index] = dict(item)
        deterministic_by_index: dict[int, list[str]] = {}
        for finding in deterministic:
            try:
                index = int(finding.get("index", -1))
            except (TypeError, ValueError):
                continue
            deterministic_by_index.setdefault(index, []).append(str(finding.get("reason", "")))
        missing_decisions = [
            index for index in range(len(commands))
            if index not in existing
        ]
        incomplete_approved_response = (
            not default_to_blocked
            and bool(missing_decisions)
        )
        if incomplete_approved_response:
            default_reason = (
                "Tool verifier returned an approved or resolved status but omitted explicit decisions "
                f"for supplied command indexes {missing_decisions}; blocking all commands so the "
                "implementation can request a complete, current verification."
            )
            review["missing_command_decisions"] = missing_decisions
        normalized = []
        any_blocked = False
        for index, command in enumerate(commands):
            if incomplete_approved_response:
                item = {
                    "index": index,
                    "decision": "blocked",
                    "risk_level": "medium",
                    "reason": default_reason,
                }
            elif index in existing:
                item = existing[index]
            elif default_to_blocked:
                item = {
                    "index": index,
                    "decision": "blocked",
                    "risk_level": "medium",
                    "reason": default_reason,
                }
            else:
                item = {
                    "index": index,
                    "decision": "blocked",
                    "risk_level": "medium",
                    "reason": "No explicit structured verifier approval was supplied for this command.",
                }
            reasons = [str(item.get("reason") or "")]
            if deterministic_by_index.get(index):
                item["decision"] = "blocked"
                item["risk_level"] = "high"
                reasons.extend(deterministic_by_index[index])
                item["reason"] = "; ".join(reason for reason in reasons if reason)
            if str(item.get("decision")) not in {"approved", "blocked"}:
                item["decision"] = "blocked"
                item["reason"] = str(item.get("reason") or "Verifier did not explicitly approve this command.")
            reuse_requested = self.tool_validation_reuse_requested(command, source)
            reuse_as_validation = item.get("reuse_as_validation")
            if not isinstance(reuse_as_validation, bool):
                reuse_as_validation = False
            if item["decision"] == "blocked" or not reuse_requested:
                reuse_as_validation = False
            command_value = command.get("cmd") if isinstance(command, dict) else command
            if (
                reuse_as_validation
                and isinstance(command_value, list)
                and self.agent.command_checks.inline_python_project_mutation_targets(command_value)
            ):
                reuse_as_validation = False
                item["reuse_rejection_reason"] = (
                    "Statically identified project mutation cannot serve as observational validation."
                )
            item["reuse_requested"] = reuse_requested
            item["reuse_as_validation"] = reuse_as_validation
            if item["decision"] == "blocked":
                any_blocked = True
            item["index"] = index
            item["command"] = command
            normalized.append(item)
        review["commands"] = normalized
        if any_blocked:
            review["status"] = "blocked"
        else:
            review["status"] = "approved"
        if not str(review.get("summary") or "").strip():
            review["summary"] = "Aggregate summary omitted; harness used the explicit per-command decisions."
            review["summary_provenance"] = "harness_default"
        unknown_indexes = sorted(index for index in existing if index < 0 or index >= len(commands))
        if unknown_indexes:
            review["ignored_unknown_command_indexes"] = unknown_indexes
            review["summary"] = (
                "Tool calls verified for supplied command indexes only; any verifier text about unsupplied "
                "commands was ignored by harness normalization."
            )
        return review

    def tool_verification_decisions(self, verification: dict[str, Any], command_count: int) -> dict[int, dict[str, Any]]:
        decisions: dict[int, dict[str, Any]] = {}
        for item in verification.get("commands", []):
            if not isinstance(item, dict):
                continue
            index = int(item.get("index", -1))
            if 0 <= index < command_count:
                decisions[index] = item
        return decisions

    def blocked_tool_result(self, command: Any, decision: dict[str, Any], verification: dict[str, Any]) -> dict[str, Any]:
        expected = 0
        if isinstance(command, dict):
            try:
                expected = int(command.get("expected_returncode", 0))
            except (TypeError, ValueError):
                expected = 0
            command_parts = command.get("cmd") or []
        else:
            command_parts = command
        if isinstance(command_parts, str):
            command_parts = [command_parts]
        if not isinstance(command_parts, (list, tuple)):
            command_parts = [command_parts]
        return {
            "command": [str(part) for part in command_parts],
            "returncode": 126,
            "expected_returncode": expected,
            "returncode_matches_expected": 126 == expected,
            "stdout": "",
            "stderr": (
                "Tool call blocked before execution by verification step: "
                + str(decision.get("reason") or verification.get("summary") or "no reason supplied")
            ),
            "timed_out": False,
            "timeout_seconds": self.agent.config.runtime.command_timeout_seconds,
            "stdout_truncated": False,
            "stderr_truncated": False,
            "blocked_by_tool_verifier": True,
            "tool_verification": decision,
            "validation_reuse_requested": decision.get("reuse_requested") is True,
            "validation_reuse_reviewed": decision.get("reuse_requested") is True,
            "validation_reuse_approved": False,
        }

    def compact_tool_verification_for_transcript(self, review: dict[str, Any]) -> dict[str, Any]:
        return {
            "source": review.get("source"),
            "status": review.get("status"),
            "summary": self.agent.context.prompt_excerpt(str(review.get("summary") or ""), 1000),
            "summary_provenance": review.get("summary_provenance", "model"),
            "advisory_findings": [
                {
                    "index": item.get("index"),
                    "risk_level": item.get("risk_level"),
                    "reason": clamp_text(str(item.get("reason", "")), 500, marker="tool advisory truncated"),
                }
                for item in review.get("advisory_findings", [])[:5]
                if isinstance(item, dict)
            ],
            "commands": [
                {
                    "index": item.get("index"),
                    "decision": item.get("decision"),
                    "reuse_as_validation": item.get("reuse_as_validation"),
                    "risk_level": item.get("risk_level"),
                    "reason": clamp_text(str(item.get("reason", "")), 800, marker="tool verification reason truncated"),
                }
                for item in review.get("commands", [])[:20]
                if isinstance(item, dict)
            ],
        }
