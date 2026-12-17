from __future__ import annotations

import hashlib
import json
from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .prompts import (
    ANTI_TUNNEL_VISION_GUIDANCE,
    EVIDENCE_TRUST_GUIDANCE,
    IMPLEMENTATION_CONTRACT,
    REPAIR_CAUSAL_RECHECK_GUIDANCE,
    SELF_CHECK_GUIDANCE,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
    review_directive_text,
)
from .web_research import (
    compact_research_for_prompt,
)


class Implementation(WorkflowComponent):
    """Execute a step and select the next action from accepted reviews."""

    def implementation_loop_for_step(
        self,
        step: dict[str, Any],
        *,
        inherited_rework: bool = False,
    ) -> dict:
        """Run bounded implement/review attempts for one validated plan step."""
        attempts: list[dict[str, Any]] = []
        unchanged_evidence_count = 0
        unchanged_artifact_count = 0
        last_progress_signature = ""
        last_artifact_signature = ""
        reassessment_signature = ""
        implementation_budget = max(1, self.agent.config.phases.implementation.max_iterations)
        allocated_review_attempts = max(1, (
            max(0, self.agent.config.review_policy.hard_pushback_iterations)
            + max(0, self.agent.config.review_policy.compromise_iterations)
        ))
        max_attempts = min(implementation_budget, allocated_review_attempts)
        for attempt in range(1, max_attempts + 1):
            critical_reasoning = self.agent.model_turns.critical_reasoning_for_iteration(
                attempt,
                inherited_rework=inherited_rework,
            )
            review_mode = self.agent.environment.review_mode(attempt)
            implementation = self.implementation_pass(
                step,
                attempt,
                critical_reasoning=critical_reasoning,
            )
            review = self.agent.step_review.step_review_pass(
                step,
                attempt,
                implementation,
                review_mode,
                critical_reasoning=critical_reasoning,
            )
            attempts.append({"attempt": attempt, "implementation": implementation, "review": review})
            if self.agent.validation.review_has_passing_accepted_validation(review):
                if self.agent.validation.adopt_accepted_validation_commands_for_step(step, attempts[-1]):
                    self.agent.runbook.write_plan_doc()
            status = self.agent.decisions.status(review)
            summary = str(review.get("summary", ""))
            progress_signature = self.repair_progress_signature(review)
            artifact_signature = self.repair_artifact_signature(review)
            guard_kind = "evidence" if progress_signature else "artifact"
            guard_signature = (
                f"{guard_kind}:{progress_signature or artifact_signature}"
                if progress_signature or artifact_signature
                else ""
            )
            unchanged_evidence_count = (
                unchanged_evidence_count + 1
                if progress_signature and progress_signature == last_progress_signature
                else 1
            )
            unchanged_artifact_count = (
                unchanged_artifact_count + 1
                if artifact_signature and artifact_signature == last_artifact_signature
                else 1
            )
            last_progress_signature = progress_signature
            last_artifact_signature = artifact_signature
            if reassessment_signature and guard_signature != reassessment_signature:
                reassessment_signature = ""
            if status == HARNESS_PROTOCOL_ERROR_STATUS:
                resolution = self.agent.decisions.protocol_error_resolution(
                    f"step {step['id']} review",
                    review,
                )
                step["status"] = HARNESS_PROTOCOL_ERROR_STATUS
                self.agent.runbook.append_plan_note(f"[{step['id']}] {resolution['note']}")
                self.agent.runbook.write_plan_doc()
                return {
                    "step_id": step["id"],
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "attempts": attempts,
                    "resolution": resolution,
                }
            if status in {"resolved", "resolved_with_compromise"}:
                step["status"] = "resolved"
                self.agent.validation.adopt_accepted_validation_commands_for_step(step, attempts[-1])
                self.agent.runbook.append_plan_note(f"[{step['id']}] resolved: {summary}")
                self.agent.runbook.write_plan_doc()
                attempts[-1]["git_commit"] = self.agent.runbook.git_commit_completed_step(step)
                return {"step_id": step["id"], "status": "resolved", "attempts": attempts}
            if status == "skipped_with_note":
                step["status"] = "skipped_with_note"
                self.agent.runbook.append_plan_note(f"[{step['id']}] skipped with note: {summary}")
                self.agent.runbook.write_plan_doc()
                return {"step_id": step["id"], "status": "skipped_with_note", "attempts": attempts}
            if status == "needs_plan_change":
                self.agent.planning.plan_refinement_pass(
                    attempt,
                    review,
                    critical_reasoning=True,
                )
                control_result = self.agent.planning.plan_validation_phase(inherited_rework=True)
            elif status == "needs_requirements_change":
                requirements_result = self.agent.planning.requirements_refinement_phase(
                    extra_context=json.dumps(self.agent.context.compact_review_for_transcript(review)),
                    preserve_plan_state=True,
                )
                attempts[-1]["requirements_refinement"] = requirements_result
                requirements_blocker = self.agent._blocking_phase_step("requirements", requirements_result)
                if requirements_blocker is not None:
                    blocker_status = str(requirements_blocker.get("status") or "cannot_resolve")
                    step["status"] = blocker_status
                    return {
                        "step_id": step["id"],
                        "status": blocker_status,
                        "attempts": attempts,
                        "control_state_blocker": requirements_blocker,
                        "resolution": requirements_blocker.get("resolution", {}),
                    }
                control_result = self.agent.planning.plan_validation_phase(inherited_rework=True)
            else:
                control_result = None
            if control_result is not None:
                attempts[-1]["plan_revalidation"] = control_result
                control_blocker = self.agent._blocking_phase_step("plan", control_result)
                if control_blocker is not None:
                    blocker_status = str(control_blocker.get("status") or "cannot_resolve")
                    current = self.current_step_by_id(step["id"])
                    if current is not None:
                        current["status"] = blocker_status
                    return {
                        "step_id": step["id"],
                        "status": blocker_status,
                        "attempts": attempts,
                        "control_state_blocker": control_blocker,
                        "resolution": control_blocker.get("resolution", {}),
                    }
                current = self.current_step_by_id(step["id"])
                if current is None:
                    self.agent.runbook.append_plan_note(
                        f"[{step['id']}] implementation attempt superseded by a validated plan change."
                    )
                    return {"step_id": step["id"], "status": "superseded", "attempts": attempts}
                step = current
                if self.agent.planning.next_pending_step() is not step:
                    self.agent.runbook.append_plan_note(
                        f"[{step['id']}] returning to the scheduler after validated plan ordering changed."
                    )
                    return {"step_id": step["id"], "status": "rescheduled", "attempts": attempts}
                evidence_attempt = self.latest_material_evidence_attempt(attempts[:-1])
                if evidence_attempt is not None:
                    evidence_attempt_number = int(evidence_attempt.get("attempt") or attempt)
                    reassessment = self.agent.step_review.step_review_pass(
                        step,
                        attempt,
                        evidence_attempt["implementation"],
                        review_mode,
                        critical_reasoning=True,
                        _evidence_reassessment={
                            "reason": "validated workflow boundary changed",
                            "evidence_source_attempt": evidence_attempt_number,
                            "new_implementation_ran": False,
                        },
                    )
                    attempts[-1]["control_request_review"] = attempts[-1]["review"]
                    attempts[-1]["review"] = reassessment
                    attempts[-1]["reviewed_evidence_attempt"] = evidence_attempt_number
                    reassessment_status = self.agent.decisions.status(reassessment)
                    reassessment_summary = str(reassessment.get("summary") or "")
                    if reassessment_status == HARNESS_PROTOCOL_ERROR_STATUS:
                        resolution = self.agent.decisions.protocol_error_resolution(
                            f"step {step['id']} evidence reassessment",
                            reassessment,
                        )
                        step["status"] = HARNESS_PROTOCOL_ERROR_STATUS
                        self.agent.runbook.append_plan_note(f"[{step['id']}] {resolution['note']}")
                        self.agent.runbook.write_plan_doc()
                        return {
                            "step_id": step["id"],
                            "status": HARNESS_PROTOCOL_ERROR_STATUS,
                            "attempts": attempts,
                            "resolution": resolution,
                        }
                    if reassessment_status in {"resolved", "resolved_with_compromise"}:
                        step["status"] = "resolved"
                        self.agent.runbook.append_plan_note(
                            f"[{step['id']}] resolved after validated boundary change: {reassessment_summary}"
                        )
                        self.agent.runbook.write_plan_doc()
                        attempts[-1]["git_commit"] = self.agent.runbook.git_commit_completed_step(step)
                        return {"step_id": step["id"], "status": "resolved", "attempts": attempts}
                    if reassessment_status == "skipped_with_note":
                        step["status"] = "skipped_with_note"
                        self.agent.runbook.append_plan_note(
                            f"[{step['id']}] skipped after validated boundary change: {reassessment_summary}"
                        )
                        self.agent.runbook.write_plan_doc()
                        return {"step_id": step["id"], "status": "skipped_with_note", "attempts": attempts}
                    if reassessment_status == "cannot_resolve":
                        step["status"] = "cannot_resolve"
                        self.agent.runbook.append_plan_note(f"[{step['id']}] cannot resolve: {reassessment_summary}")
                        self.agent.runbook.write_plan_doc()
                        return {"step_id": step["id"], "status": "cannot_resolve", "attempts": attempts}
                    if attempt < max_attempts:
                        self.agent.conversation.append(
                            "user",
                            self.next_implementation_directive(
                                reassessment,
                                repeated_evidence_count=0,
                                repeated_artifact_count=0,
                            ),
                        )
                        continue
                    resolution = self.agent.decisions.fallback_resolution(f"step {step['id']}", reassessment)
                    step["status"] = resolution["status"]
                    return {
                        "step_id": step["id"],
                        "status": resolution["status"],
                        "attempts": attempts,
                        "resolution": resolution,
                    }
            elif status == "cannot_resolve":
                step["status"] = "cannot_resolve"
                self.agent.runbook.append_plan_note(f"[{step['id']}] cannot resolve: {summary}")
                return {"step_id": step["id"], "status": "cannot_resolve", "attempts": attempts}
            if (
                status == "needs_rework"
                and reassessment_signature
                and guard_signature == reassessment_signature
            ):
                resolution = {
                    "status": "cannot_resolve",
                    "note": (
                        f"Observable {guard_kind} state remained unchanged after one dedicated reassessment. "
                        "The harness stopped this step instead of repeating repairs without evidence of progress."
                    ),
                    "provenance": "harness_no_progress_guard",
                }
                attempts[-1]["no_progress_guard"] = {
                    "decision": "stop_after_reassessment",
                    "state_kind": guard_kind,
                    "state_signature": guard_signature,
                }
                step["status"] = "cannot_resolve"
                self.agent.runbook.append_plan_note(f"[{step['id']}] {resolution['note']}")
                self.agent.model_turns.record_effective_review_if_needed(
                    "STEP_REVIEW_PHASE",
                    {
                        "status": "cannot_resolve",
                        "needs_rework": False,
                        "summary": resolution["note"],
                        "required_changes": [],
                        "resolution": resolution,
                    },
                    reason="no_progress_guard",
                )
                self.agent.runbook.write_plan_doc()
                return {
                    "step_id": step["id"],
                    "status": "cannot_resolve",
                    "attempts": attempts,
                    "resolution": resolution,
                }
            no_progress_threshold = max(1, self.agent.config.resolution_policy.max_same_error_repeats)
            guard_repeat_count = (
                unchanged_evidence_count
                if progress_signature
                else unchanged_artifact_count
            )
            if (
                status == "needs_rework"
                and not reassessment_signature
                and guard_signature
                and guard_repeat_count >= no_progress_threshold
                and attempt < max_attempts
            ):
                reassessment_signature = guard_signature
                attempts[-1]["no_progress_guard"] = {
                    "decision": "reassess_once",
                    "state_kind": guard_kind,
                    "state_signature": guard_signature,
                }
                repeated_state = (
                    "validation evidence and deterministic findings"
                    if guard_kind == "evidence"
                    else "project artifact state"
                )
                self.agent.runbook.append_plan_note(
                    f"[{step['id']}] unchanged {repeated_state} repeated {guard_repeat_count} times; "
                    "the next model turn must reassess the blocker before editing.",
                )
            elif (
                attempt < max_attempts
                and bool(progress_signature)
                and unchanged_evidence_count < no_progress_threshold
                and unchanged_artifact_count >= no_progress_threshold
            ):
                self.agent.runbook.append_plan_note(
                    f"[{step['id']}] artifact state repeated {unchanged_artifact_count} times while repair evidence "
                    "changed; the next model turn must distinguish an implementation defect from validator churn.",
                )
            if attempt < max_attempts:
                self.agent.conversation.append(
                    "user",
                    self.next_implementation_directive(
                        review,
                        repeated_evidence_count=unchanged_evidence_count,
                        repeated_artifact_count=unchanged_artifact_count,
                    ),
                )
        resolution = self.agent.decisions.fallback_resolution(f"step {step['id']}", attempts[-1]["review"] if attempts else {})
        step["status"] = resolution["status"]
        return {"step_id": step["id"], "status": resolution["status"], "attempts": attempts, "resolution": resolution}

    @staticmethod
    def latest_material_evidence_attempt(attempts: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Find prior executed or artifact evidence worth reviewing after replanning."""
        for attempt in reversed(attempts):
            implementation = attempt.get("implementation")
            if not isinstance(implementation, dict):
                continue
            review = attempt.get("review") if isinstance(attempt.get("review"), dict) else {}
            evidence = review.get("feedback_tool_evidence") if isinstance(review, dict) else {}
            if not isinstance(evidence, dict):
                evidence = {}
            if (
                implementation.get("written")
                or implementation.get("commands")
                or implementation.get("file_write_failures")
                or implementation.get("skipped_harness_files")
                or evidence.get("validation_results")
                or evidence.get("accepted_validation_results")
                or evidence.get("reviewer_validation_results")
            ):
                return attempt
        return None

    def repair_progress_signature(self, review: dict[str, Any]) -> str:
        """Fingerprint observable repair state without relying on model wording."""
        evidence = review.get("feedback_tool_evidence") if isinstance(review, dict) else {}
        if not isinstance(evidence, dict):
            evidence = {}

        def command_state(result: Any) -> dict[str, Any]:
            if not isinstance(result, dict):
                return {"invalid_result": str(result)}
            stdout = str(result.get("stdout") or "")
            stderr = str(result.get("stderr") or "")
            state = {
                "command": result.get("command"),
                "returncode": result.get("returncode"),
                "expected_returncode": result.get("expected_returncode"),
                "timed_out": bool(result.get("timed_out")),
                "satisfied_by_progress_review": bool(result.get("satisfied_by_progress_review")),
                "stopped_by_progress_review": bool(result.get("stopped_by_progress_review")),
                "blocked_by_tool_verifier": bool(result.get("blocked_by_tool_verifier")),
                "blocked_git_mutation": bool(result.get("blocked_git_mutation")),
                "invalid_command": bool(result.get("invalid_command")),
                "spawn_error": bool(result.get("spawn_error")),
                "stdout_truncated": bool(result.get("stdout_truncated")),
                "stderr_truncated": bool(result.get("stderr_truncated")),
            }
            boundary_failure = any(state[key] for key in (
                "timed_out",
                "stopped_by_progress_review",
                "blocked_by_tool_verifier",
                "blocked_git_mutation",
                "invalid_command",
                "spawn_error",
            ))
            if not boundary_failure:
                state["stdout_sha256"] = hashlib.sha256(
                    stdout.encode("utf-8", errors="replace")
                ).hexdigest()
                state["stderr_sha256"] = hashlib.sha256(
                    stderr.encode("utf-8", errors="replace")
                ).hexdigest()
            return state

        state = {
            "deterministic_findings": sorted({
                str(item)
                for item in review.get("deterministic_evidence_findings", []) or []
            }),
            "validation_results": [
                command_state(result)
                for result in evidence.get("validation_results", []) or []
            ],
            "accepted_validation_results": [
                command_state(result)
                for result in evidence.get("accepted_validation_results", []) or []
            ],
            "reviewer_validation_results": [
                command_state(result)
                for result in evidence.get("reviewer_validation_results", []) or []
            ],
        }
        if not any(state.values()):
            return ""
        encoded = json.dumps(state, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def repair_artifact_signature(self, review: dict[str, Any]) -> str:
        """Fingerprint project artifacts independently from validation mechanics."""
        evidence = review.get("feedback_tool_evidence") if isinstance(review, dict) else {}
        if not isinstance(evidence, dict):
            return ""
        files = evidence.get("workspace_files")
        if not isinstance(files, list):
            return ""
        artifact_state = []
        for item in files:
            if not isinstance(item, dict):
                continue
            if item.get("snapshot_boundary"):
                continue
            path = str(item.get("path", ""))
            if path in self.agent.runbook.harness_doc_names():
                continue
            content = str(item.get("content", ""))
            artifact_state.append({
                "path": path,
                "size": item.get("size"),
                "truncated": bool(item.get("truncated")),
                "content_sha256": hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest(),
            })
        if not artifact_state:
            return ""
        encoded = json.dumps(
            sorted(artifact_state, key=lambda item: item["path"]),
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def next_implementation_directive(
        self,
        review: dict[str, Any],
        *,
        repeated_evidence_count: int = 0,
        repeated_artifact_count: int = 0,
    ) -> str:
        compact_review = self.agent.context.compact_review_for_transcript(review)
        deterministic_note = ""
        if compact_review.get("deterministic_evidence_findings"):
            deterministic_note = (
                "Deterministic findings are authoritative observations, not a diagnosis. Resolve each through "
                "corrected work or evidence, or request a plan/requirements change when the validator or boundary is "
                "wrong. Do not ignore a finding or assume it proves an implementation defect.\n"
            )
        progress_checkpoint = ""
        if repeated_evidence_count >= max(1, self.agent.config.resolution_policy.max_same_error_repeats):
            progress_checkpoint = (
                "REPAIR_PROGRESS_CHECKPOINT:\n"
                f"The last {repeated_evidence_count} unresolved reviews had the same validation outcome and "
                "deterministic findings. Before editing, reassess the blocker from the original request and current "
                "evidence. Decide whether the remaining issue is an implementation defect, missing evidence, a "
                "stale validator or plan, a requirements conflict, or an environment limit. Rewrite a file only "
                "when a concrete defect remains. Otherwise use resolution_request to ask for a plan/requirements "
                "change or report that the step cannot currently be resolved. Do not repeat a near-identical "
                "command or edit merely to consume another attempt.\n"
            )
        elif repeated_artifact_count >= max(1, self.agent.config.resolution_policy.max_same_error_repeats):
            progress_checkpoint = (
                "ARTIFACT_PROGRESS_CHECKPOINT:\n"
                f"The project artifact snapshot has stayed unchanged for {repeated_artifact_count} unresolved "
                "reviews even though validation details changed. Determine whether the artifact has a concrete "
                "remaining defect or whether the validator, evidence method, plan, assumption, or environment is "
                "the real blocker. A new validator is useful only if it distinguishes the required behavior more "
                "reliably; do not edit a correct artifact merely to make the attempt look different.\n"
            )
        instruction = (
            "Apply this step review in the next attempt. "
            "Keep previous requirements, analysis, plan validation, repair history, and this step context in mind. "
            "Summarize what remains incomplete and complete those gaps if possible. Request a command for each "
            "rejected validation gap when terminal execution is appropriate; otherwise leave a concrete artifact "
            "that the reviewer can inspect under the accepted validation method. Do not rely on plan_note claims "
            "for evidence. If the plan "
            "is now stale, impossible, or no longer useful, request "
            "needs_plan_change instead of burning attempts on it.\n"
            + deterministic_note
            + progress_checkpoint
        )
        return review_directive_text("NEXT_IMPLEMENTATION_DIRECTIVE", instruction, compact_review)

    def update_active_repair_findings(
        self,
        step: dict[str, Any],
        attempt: int,
        review: dict[str, Any],
        deterministic_findings: list[str],
    ) -> None:
        """Persist unresolved repair blockers into deterministic workflow memory."""
        status = self.agent.decisions.status(review)
        if status in {"resolved", "resolved_with_compromise", "skipped_with_note"} and not deterministic_findings:
            self.agent.active_repair_findings = []
            return
        findings: list[str] = []
        for item in deterministic_findings:
            findings.append(f"{step.get('id', 'step')} attempt {attempt} deterministic: {item}")
        for item in review.get("required_changes", []) or []:
            findings.append(f"{step.get('id', 'step')} attempt {attempt} reviewer: {item}")
        self.agent.active_repair_findings = self.agent.context.clip_list_for_transcript(findings)

    def deterministic_findings_plan_note(self, step: dict[str, Any], attempt: int, findings: list[str]) -> str:
        clipped = [clamp_text(str(item), 320, marker="finding truncated") for item in findings[:5]]
        return f"[{step.get('id', 'step')} attempt {attempt}] deterministic findings: " + " | ".join(clipped)

    def current_step_by_id(self, step_id: Any) -> dict[str, Any] | None:
        """Find the latest plan step by id after requirements or plan refinement."""
        for candidate in self.agent.plan_steps:
            if str(candidate.get("id")) == str(step_id):
                return candidate
        return None

    def implementation_pass(
        self,
        step: dict[str, Any],
        attempt: int,
        *,
        critical_reasoning: bool = False,
    ) -> dict:
        """Ask for complete-file edits and run the model-requested validations."""
        repair_recheck = REPAIR_CAUSAL_RECHECK_GUIDANCE if attempt > 1 else ""
        prompt = (
            f"IMPLEMENT_PLAN_STEP_PHASE step_id={step['id']} attempt={attempt}\n"
            "Work on this single plan step only. Do not silently jump ahead. If the step is impossible, "
            "use resolution_request and explain why. Cross-check your edits against this step's acceptance "
            "criteria. Request validation commands when terminal execution is an appropriate way to prove them; "
            "otherwise preserve the plan's explicit non-command validation method.\n"
            "You are responsible for choosing the repair strategy. Use the recorded analysis, review findings, "
            "command evidence, and prior repair history to decide what to change; the harness provides evidence "
            "and boundaries, not a predetermined solution.\n"
            f"{repair_recheck}\n"
            f"{SELF_CHECK_GUIDANCE}\n"
            f"{ANTI_TUNNEL_VISION_GUIDANCE}\n"
            f"{EVIDENCE_TRUST_GUIDANCE}\n"
            "Do not stage or commit with git. The harness owns git add/commit after feedback accepts a step. "
            "You may run read-only git commands such as git status or git diff for your own evidence.\n"
            f"Harness-owned state files are read-only to this response: "
            f"{', '.join(sorted(self.agent.runbook.harness_doc_names()))}. Put progress in plan_note; if their workflow "
            "content must change, use the corresponding resolution_request so the harness can update it.\n"
            "If the current plan step asks for one of those harness-owned files as a project deliverable, request "
            "needs_plan_change instead of trying to satisfy that conflicting instruction.\n"
            "Address all concrete review gaps that belong to this step. If a real constraint prevents "
            "completion, identify the remainder and use resolution_request when its boundary must change. Do not "
            "rewrite unrelated or already-correct project content. A necessary repair may update a path declared "
            "by another accepted step; explain that dependency in plan_note.\n"
            f"Workflow state context:\n{self.agent.runbook.workflow_state_for_prompt(step)}\n"
            f"Current step: {json.dumps(step)}\n\n{IMPLEMENTATION_CONTRACT}"
        )
        if self.agent.environment.has_completed_research():
            prompt += (
                "\nWEB_RESEARCH_USAGE_REQUIREMENT:\n"
                "Use this fetched evidence where it is relevant to the current step. Preserve source URLs in a "
                "deliverable only when the request or accepted plan calls for sourced output; do not create an "
                "extra citation artifact or treat a bounded excerpt as a complete source: "
                f"{compact_research_for_prompt(self.agent.web_research_result)}\n"
            )
        raw = self.agent.model_turns.implementation_chat(
            prompt,
            max_tokens=self.agent.model_turns.implementation_payload_tokens(
                critical_reasoning=critical_reasoning,
            ),
            critical_reasoning=critical_reasoning,
        )
        try:
            payload = self.agent.response_repair.extract_json_or_retry(
                raw,
                phase="IMPLEMENT_PLAN_STEP_PHASE",
                contract=IMPLEMENTATION_CONTRACT,
                critical_reasoning=critical_reasoning,
            )
        except Exception as exc:
            payload = {
                "plan_note": (
                    "Implementation output could not be parsed as JSON after repair. "
                    "No files were written; next attempt must return a valid parseable JSON payload."
                ),
                "files": [],
                "commands": [],
                "test_evidence": [],
                "resolution_request": "none",
                "parse_error": str(exc),
                "raw_tail": raw[-2000:],
            }
        payload = self.normalize_implementation_payload(payload)
        allowed_files, skipped_harness_files = self.agent.runbook.split_model_writable_files(payload.get("files", []))
        allowed_files, plan_path_failures = self.agent.runbook.filter_files_for_plan_step(allowed_files, step)
        allowed_files, final_state_failures = self.agent.runbook.filter_files_for_final_state(allowed_files)
        written, file_write_failures = self.agent.runbook.write_model_files(allowed_files)
        file_write_failures = [*plan_path_failures, *final_state_failures, *file_write_failures]
        command_results = []
        if self.agent.config.mcp_tools.terminal:
            command_results = self.agent.tool_review.run_verified_commands(
                payload.get("commands", []),
                source="implementation",
                context={
                    "step": step,
                    "attempt": attempt,
                    "plan_note": payload.get("plan_note"),
                    "test_evidence": payload.get("test_evidence", []),
                    "test_evidence_note": (
                        "Implementation test_evidence in this proposal is model-provided prose before "
                        "the harness executes these commands. Treat it as intended validation, not proof "
                        "that the command already passed."
                    ),
                    "purpose": "Implementation-agent requested terminal commands for the current plan step.",
                },
            )
        note = payload.get("plan_note") or f"{step['id']} attempt {attempt} implementation pass completed."
        self.agent.runbook.append_plan_note(f"[{step['id']} attempt {attempt}] {note}")
        return {
            "written": written,
            "commands": command_results,
            "raw": payload,
            "skipped_harness_files": skipped_harness_files,
            "file_write_failures": file_write_failures,
        }

    @staticmethod
    def as_list_field(value: Any) -> list[Any]:
        """Canonicalize internal and fallback fields for bounded display helpers."""
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [value]

    def normalize_implementation_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Copy a payload already validated against the implementation protocol."""
        normalized = dict(payload)
        normalized.setdefault("test_evidence", [])
        return normalized

    @staticmethod
    def implementation_resolution_request(implementation: dict[str, Any]) -> str:
        """Return a validated implementation control request, or ``none``."""
        raw = implementation.get("raw")
        if not isinstance(raw, dict):
            return "none"
        request = str(raw.get("resolution_request") or "none").strip()
        if request in {"needs_requirements_change", "needs_plan_change", "cannot_resolve"}:
            return request
        return "none"
