from __future__ import annotations

import json
from typing import Any

from .component import WorkflowComponent
from .prompts import (
    EVIDENCE_REVIEW_PAYLOAD_DECISION_GATE,
    ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE,
    REPAIR_REVIEW_CAUSAL_RECHECK_GUIDANCE,
    REVIEW_PAYLOAD_DECISION_GATE,
    REVIEWER_VALIDATION_REQUEST_GUIDANCE,
    _review_payload_text,
    _review_prompt_guidance,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
)
from .web_research import (
    compact_research_for_prompt,
)
from .workspace import (
    collect_workspace_files,
)


class StepReview(WorkflowComponent):
    """Review step evidence, plan changes and additional validation requests."""

    def step_control_request_review(
        self,
        step: dict[str, Any],
        attempt: int,
        implementation: dict[str, Any],
        review_mode: str,
        *,
        critical_reasoning: bool = False,
    ) -> dict[str, Any]:
        """Validate a model control request without replaying the disputed plan."""
        control_request = self.agent.implementation.implementation_resolution_request(implementation)
        evidence = {
            "kind": "step_control_request_review",
            "step_id": step.get("id"),
            "workspace_files": collect_workspace_files(
                self.agent.workspace,
                self.agent.config.context_compaction.workspace_file_max_bytes,
                max_files=self.agent.config.context_compaction.workspace_snapshot_max_files,
                max_total_chars=self.agent.config.context_compaction.workspace_snapshot_max_chars,
            ),
            "validation_commands": [],
            "validation_results": [],
            "accepted_validation_commands": [],
            "accepted_validation_results": [],
            "git": self.agent.runbook.git_evidence() if self.agent.config.git_policy.enabled else {"enabled": False},
        }
        prompt = {
            "phase": "STEP_REVIEW_PHASE",
            "review_question": "Is the implementation model's control request justified by current context and evidence?",
            "original_request": self.agent.context.original_request_for_prompt(8000),
            "step": self.agent.context.compact_step_for_review_prompt(step),
            "attempt": attempt,
            "review_mode": review_mode,
            "requirements": self.agent.context.requirements_summary_payload(include_planning_context=True),
            "plan_status": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "status": item.get("status"),
                }
                for item in self.agent.plan_steps
            ],
            "control_request": control_request,
            "implementation": self.agent.context.compact_implementation_for_prompt(implementation),
            "current_workspace_evidence": self.agent.context.compact_step_evidence_for_prompt(evidence),
            "disputed_plan_validation_replayed": False,
            "expected_json": {
                "status": control_request,
                "summary": "why the request is or is not justified",
                "required_changes": [],
                "verification_evidence": [],
            },
        }
        instruction = (
            "STEP_REVIEW_PHASE\n"
            "The implementation model returned a structured control request instead of claiming completion. "
            "Treat it as a proposal, not accepted workflow state. Decide whether current context supports changing "
            "the plan, changing requirements, declaring the step infeasible, or returning the implementation for "
            "rework. The current plan's validation commands were intentionally not replayed because that plan "
            "boundary is being challenged; their absence is not failed evidence. Use status needs_plan_change, "
            "needs_requirements_change, or cannot_resolve only when justified; otherwise use needs_rework and name "
            "the smallest remaining implementation action. Do not use an accepting completion status and leave "
            "validation_commands empty.\n"
            f"{_review_prompt_guidance(ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE, evidence_challenge=False)}\n"
            + _review_payload_text(prompt, REVIEW_PAYLOAD_DECISION_GATE)
        )
        raw = self.agent.model_turns.feedback_chat_with_compact_context(
            instruction,
            context_note=(
                "Use active recent turns, compacted durable memory, current runbook state, and this control-request "
                "payload. No stale plan command was run merely to decide whether that plan should change."
            ),
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="STEP_REVIEW_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=critical_reasoning,
        ))
        permitted = {"needs_rework", "needs_plan_change", "needs_requirements_change", "cannot_resolve"}
        if self.agent.decisions.status(review) not in permitted:
            repair_raw = self.agent.model_turns.feedback_chat_with_compact_context(
                "STEP_REVIEW_PHASE\n"
                "STEP_CONTROL_REQUEST_REVIEW_STATUS_REPAIR\n"
                f"Your response used status {self.agent.decisions.status(review)!r}, which does not answer the pending control "
                "request. Answer the same contextual question again. Use exactly one of needs_rework, "
                "needs_plan_change, needs_requirements_change, or cannot_resolve; do not claim step completion "
                "before its disputed boundary is settled.\n"
                + _review_payload_text(prompt, REVIEW_PAYLOAD_DECISION_GATE),
                context_note="The original request, current runbook, control request, and current evidence remain authoritative.",
                critical_reasoning=critical_reasoning,
            )
            review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
                repair_raw,
                phase="STEP_REVIEW_PHASE",
                contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
                feedback=True,
                record_feedback_decision=False,
                critical_reasoning=critical_reasoning,
            ))
        if self.agent.decisions.status(review) not in permitted:
            review = {
                "status": HARNESS_PROTOCOL_ERROR_STATUS,
                "needs_rework": False,
                "summary": "The reviewer did not return a usable decision for the pending control request.",
                "required_changes": [
                    "No workflow boundary change was accepted because the reviewer twice used a completion status."
                ],
                "verification_evidence": [],
                "review_protocol_error": True,
                "status_provenance": "harness_protocol_validation",
            }
            self.agent.model_turns.record_effective_review_if_needed(
                "STEP_REVIEW_PHASE",
                review,
                reason="control_request_review_protocol_failure",
            )
        else:
            self.agent.model_turns.record_validated_feedback_decision("STEP_REVIEW_PHASE", review)
        review["control_request"] = control_request
        review["feedback_tool_evidence"] = evidence
        self.agent.runbook.append_plan_note(
            f"[{step['id']} attempt {attempt}] control request review: {review.get('summary', 'no summary')}"
        )
        return review

    def run_reviewer_validation_round(
        self,
        review: dict[str, Any],
        *,
        source: str,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Verify and execute one reviewer-selected evidence request."""
        commands = list(review.get("validation_commands") or [])
        if not commands:
            return {"commands": [], "results": [], "terminal_unavailable": False}
        if not self.agent.config.mcp_tools.terminal:
            return {"commands": commands, "results": [], "terminal_unavailable": True}
        results = self.agent.tool_review.run_verified_commands(
            commands,
            source=source,
            context={
                **context,
                "purpose": (
                    "One bounded reviewer-requested evidence round. Commands must be observational, "
                    "proportional, and directed at a concrete unresolved acceptance criterion."
                ),
            },
        )
        return {"commands": commands, "results": results, "terminal_unavailable": False}

    def evidence_with_reviewer_validation(
        self,
        evidence: dict[str, Any],
        validation_round: dict[str, Any],
    ) -> dict[str, Any]:
        """Attach requested results and refresh mutable workspace evidence."""
        updated = dict(evidence)
        updated["reviewer_validation_commands"] = validation_round.get("commands", [])
        updated["reviewer_validation_results"] = validation_round.get("results", [])
        updated["reviewer_validation_terminal_unavailable"] = bool(
            validation_round.get("terminal_unavailable")
        )
        updated["workspace_files"] = collect_workspace_files(
            self.agent.workspace,
            self.agent.config.context_compaction.workspace_file_max_bytes,
            max_files=self.agent.config.context_compaction.workspace_snapshot_max_files,
            max_total_chars=self.agent.config.context_compaction.workspace_snapshot_max_chars,
        )
        if self.agent.config.git_policy.enabled:
            updated["git"] = self.agent.runbook.git_evidence()
        return updated

    def step_review_pass(
        self,
        step: dict[str, Any],
        attempt: int,
        implementation: dict[str, Any],
        review_mode: str,
        *,
        critical_reasoning: bool = False,
        _feedback_tool_evidence: dict[str, Any] | None = None,
        _reviewer_validation_round_used: bool = False,
        _prior_review: dict[str, Any] | None = None,
        _evidence_reassessment: dict[str, Any] | None = None,
    ) -> dict:
        """Critique one step using reviewer-owned file and command evidence."""
        if self.agent.implementation.implementation_resolution_request(implementation) != "none":
            return self.step_control_request_review(
                step,
                attempt,
                implementation,
                review_mode,
                critical_reasoning=critical_reasoning,
            )
        feedback_tool_evidence = (
            _feedback_tool_evidence
            if _feedback_tool_evidence is not None
            else self.agent.validation.step_feedback_tool_evidence(step, implementation=implementation)
        )
        evidence_findings = self.agent.evidence.evidence_findings(step, implementation, feedback_tool_evidence)
        workspace_artifact_paths = self.agent.evidence.workspace_artifact_paths(feedback_tool_evidence)
        prompt = {
            "phase": "STEP_REVIEW_PHASE",
            "original_request": self.agent.context.original_request_for_prompt(8000),
            "step": self.agent.context.compact_step_for_review_prompt(step),
            "attempt": attempt,
            "review_mode": review_mode,
            "requirements": self.agent.context.requirements_summary_payload(),
            "web_research_evidence": (
                compact_research_for_prompt(self.agent.web_research_result)
                if self.agent.web_research_result.get("requested")
                else {"status": self.agent.web_research_result.get("status", "not_run")}
            ),
            "plan_status": [
                {
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "status": item.get("status"),
                }
                for item in self.agent.plan_steps
            ],
            "evidence_at_a_glance": self.agent.context.review_evidence_at_a_glance(
                feedback_tool_evidence,
                implementation=implementation,
            ),
            "implementation": self.agent.context.compact_implementation_for_prompt(implementation),
            "feedback_tool_evidence": self.agent.context.compact_step_evidence_for_prompt(feedback_tool_evidence),
            "workspace_artifact_paths": workspace_artifact_paths,
            "deterministic_evidence_findings": evidence_findings,
            "reviewer_validation_round": {
                "used": _reviewer_validation_round_used,
                "terminal_available": bool(self.agent.config.mcp_tools.terminal),
                "additional_round_available": (
                    not _reviewer_validation_round_used and bool(self.agent.config.mcp_tools.terminal)
                ),
                "prior_review": (
                    self.agent.context.clip_nested_for_transcript(
                        _prior_review,
                        string_limit=800,
                        list_limit=6,
                    )
                    if _prior_review
                    else None
                ),
            },
            "review_policy": {
                "hard_pushback_iterations": self.agent.config.review_policy.hard_pushback_iterations,
                "compromise_iterations": self.agent.config.review_policy.compromise_iterations,
            },
            "expected_json": {
                "status": "resolved",
                "summary": "review summary",
                "required_changes": [],
                "verification_evidence": [],
                "validation_commands": [],
            },
        }
        if _evidence_reassessment is not None:
            prompt["evidence_reassessment"] = _evidence_reassessment
        validation_round_instruction = (
            "A reviewer-requested validation round has already been used. Decide from the supplied results; "
            "leave validation_commands empty and name any remaining implementation, plan, requirements, or "
            "environment gap directly.\n"
            if _reviewer_validation_round_used
            else ""
        )
        reassessment_instruction = (
            "A validated plan or requirements change altered this step after evidence was collected. No new "
            "implementation ran. Reassess the supplied prior implementation and reviewer-owned evidence against "
            "the current step. Do not repeat work merely because evidence predates the boundary change; accept it "
            "only when it still proves the current criteria.\n"
            if _evidence_reassessment is not None
            else ""
        )
        raw = self.agent.model_turns.feedback_chat_with_compact_context(
            "STEP_REVIEW_PHASE\n"
            f"Review exactly one step against the original request and acceptance criteria using the supplied "
            "current artifacts, reviewer-run validation, and git evidence. Apply review mode "
                f"`{review_mode}` only after that evidence check: hard pushback rejects material gaps; compromise "
                "accepts only an explicit unavoidable limitation. Set status to exactly resolved, needs_rework, "
                "cannot_resolve, needs_requirements_change, needs_plan_change, skipped_with_note, or "
                "resolved_with_compromise. Use resolved only when evidence is sufficient.\n"
                f"{validation_round_instruction}"
                f"{reassessment_instruction}"
                f"{REPAIR_REVIEW_CAUSAL_RECHECK_GUIDANCE if attempt > 1 else ''}\n"
                f"{_review_prompt_guidance(ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE, REVIEWER_VALIDATION_REQUEST_GUIDANCE, deliverable_evidence=True, completion_countercheck=True)}\n"
                + _review_payload_text(prompt, EVIDENCE_REVIEW_PAYLOAD_DECISION_GATE),
            context_note=(
                "Use the active recent turns, compacted durable memory, this step-review payload, and "
                "reviewer-owned validation reruns. Deterministic findings are authoritative. The append-only full "
                "transcript is an audit artifact, not an unbounded prompt. "
                "Do not request git add/commit."
            ),
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="STEP_REVIEW_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=critical_reasoning,
        ))
        requested_validation = list(review.get("validation_commands") or [])
        if requested_validation and not _reviewer_validation_round_used:
            validation_round = self.run_reviewer_validation_round(
                review,
                source="step_reviewer_requested_validation",
                context={
                    "step": self.agent.context.compact_step_for_review_prompt(step),
                    "attempt": attempt,
                    "review_gap": review.get("required_changes", []),
                },
            )
            augmented_evidence = self.evidence_with_reviewer_validation(
                feedback_tool_evidence,
                validation_round,
            )
            final_review = self.step_review_pass(
                step,
                attempt,
                implementation,
                review_mode,
                critical_reasoning=critical_reasoning,
                _feedback_tool_evidence=augmented_evidence,
                _reviewer_validation_round_used=True,
                _prior_review={
                    "status": review.get("status"),
                    "summary": review.get("summary"),
                    "required_changes": review.get("required_changes", []),
                    "validation_commands": requested_validation,
                },
                _evidence_reassessment=_evidence_reassessment,
            )
            final_review["reviewer_validation_request"] = {
                "review": {
                    "status": review.get("status"),
                    "summary": review.get("summary"),
                    "required_changes": review.get("required_changes", []),
                },
                "commands": validation_round.get("commands", []),
                "result_count": len(validation_round.get("results", [])),
                "terminal_unavailable": validation_round.get("terminal_unavailable", False),
            }
            return final_review
        if requested_validation and _reviewer_validation_round_used:
            evidence_findings = [
                *evidence_findings,
                (
                    "Reviewer requested another validation round after the one-round evidence limit. "
                    "Use the supplied results or name a concrete remaining work, plan, requirements, or "
                    "environment gap."
                ),
            ]
        review = self.agent.evidence.enforce_evidence_policy(review, evidence_findings, review_mode)
        review["deterministic_evidence_findings"] = evidence_findings
        self.agent.implementation.update_active_repair_findings(step, attempt, review, evidence_findings)
        if evidence_findings:
            review["_harness_effective_review"] = True
            self.agent.model_turns.record_effective_review_if_needed(
                "STEP_REVIEW_PHASE",
                review,
                reason="deterministic_evidence_findings",
            )
        if not review.get("_harness_effective_review"):
            self.agent.model_turns.record_validated_feedback_decision("STEP_REVIEW_PHASE", review)
        review["feedback_tool_evidence"] = feedback_tool_evidence
        self.agent.runbook.append_plan_note(f"[{step['id']} attempt {attempt}] review: {review.get('summary', 'no summary')}")
        if evidence_findings:
            self.agent.runbook.append_plan_note(self.agent.implementation.deterministic_findings_plan_note(step, attempt, evidence_findings))
        return review
