from __future__ import annotations

import json
from typing import Any

from .bounds import reached
from .component import WorkflowComponent
from .prompts import (
    ANTI_TUNNEL_VISION_GUIDANCE,
    APPROACH_REVIEW_CONTRACT,
    EVIDENCE_REVIEW_PAYLOAD_DECISION_GATE,
    EVIDENCE_TRUST_GUIDANCE,
    IMPLEMENTATION_CONTRACT,
    JSON_OUTPUT_RULES,
    ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE,
    REVIEWER_VALIDATION_REQUEST_GUIDANCE,
    SELF_CHECK_GUIDANCE,
    _review_payload_text,
    _review_prompt_guidance,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
)


class Completion(WorkflowComponent):
    """Final project verification, correction and approach selection."""

    def final_review_phase(self, step_results: list[dict[str, Any]]) -> dict:
        """Run whole-project review after individual plan steps complete."""
        iterations: list[dict[str, Any]] = []
        max_corrections = self.agent.config.review_policy.final_review_iterations
        corrections_used = 0
        attempt = 1
        while True:
            review = self.final_project_review(attempt, step_results)
            item: dict[str, Any] = {"attempt": attempt, "review": review}
            review_status = self.agent.decisions.status(review)
            if review_status in {"resolved", "resolved_with_compromise", "skipped_with_note"}:
                self.apply_final_review_rescues(step_results, review)
                self.agent.runbook.append_plan_note(f"[final review] resolved: {review.get('summary', '')}")
                self.agent.runbook.write_plan_doc()
                item["git_commit"] = self.agent.runbook.git_commit_final_review()
                iterations.append(item)
                return {"status": review_status, "iterations": iterations}
            if review_status in {
                "needs_plan_change",
                "needs_requirements_change",
                "cannot_resolve",
                HARNESS_PROTOCOL_ERROR_STATUS,
            }:
                iterations.append(item)
                self.agent.runbook.append_plan_note(
                    f"[final review] {review_status}: correction cannot safely bypass this workflow boundary; "
                    "approach review will decide whether to retry or stop."
                )
                break
            if reached(corrections_used, max_corrections):
                iterations.append(item)
                break
            correction = self.final_correction_pass(attempt, review)
            item["correction"] = correction
            iterations.append(item)
            resolution_request = str(
                (correction.get("raw") or {}).get("resolution_request") or "none"
            )
            if resolution_request != "none":
                item["control_request"] = resolution_request
                self.agent.runbook.append_plan_note(
                    f"[final correction attempt {attempt}] requested {resolution_request}; "
                    "approach review will decide whether to retry from analysis and planning."
                )
                break
            corrections_used += 1
            attempt += 1
        last_review = iterations[-1]["review"] if iterations else {}
        protocol_compromise = self.final_review_protocol_failure_compromise(step_results, last_review)
        if protocol_compromise:
            iterations[-1]["protocol_compromise"] = protocol_compromise
            self.agent.runbook.append_plan_note(f"[final review] resolved_with_compromise: {protocol_compromise['summary']}")
            self.agent.runbook.write_plan_doc()
            iterations[-1]["git_commit"] = self.agent.runbook.git_commit_final_review()
            self.agent.model_turns.record_effective_review_if_needed(
                "FINAL_PROJECT_REVIEW_PHASE",
                protocol_compromise,
                reason="final_review_protocol_failure_compromise",
            )
            return {
                "status": "resolved_with_compromise",
                "iterations": iterations,
                "resolution": protocol_compromise["resolution"],
            }
        if self.agent.decisions.status(last_review) == HARNESS_PROTOCOL_ERROR_STATUS:
            resolution = self.agent.decisions.protocol_error_resolution("final review", last_review)
            self.agent.runbook.append_plan_note(f"[final review] {resolution['note']}")
            return {
                "status": HARNESS_PROTOCOL_ERROR_STATUS,
                "iterations": iterations,
                "resolution": resolution,
            }
        fallback = self.agent.decisions.fallback_resolution("final review", last_review)
        self.agent.runbook.append_plan_note(f"[final review] {fallback['status']}: {fallback['note']}")
        final_review = {
            "status": fallback["status"],
            "needs_rework": fallback["status"] not in {"resolved", "skipped_with_note", "resolved_with_compromise"},
            "summary": fallback["note"],
            "required_changes": (iterations[-1]["review"].get("required_changes", []) if iterations else []),
            "resolution": fallback,
        }
        self.agent.model_turns.record_effective_review_if_needed(
            "FINAL_PROJECT_REVIEW_PHASE",
            final_review,
            reason="bounded_final_review_resolution",
        )
        return {"status": fallback["status"], "iterations": iterations, "resolution": fallback}

    def final_review_protocol_failure_compromise(
        self,
        step_results: list[dict[str, Any]],
        review: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not self.is_reviewer_protocol_failure(review):
            return None
        effective_results = [
            item for item in step_results
            if str(item.get("status")) not in {"superseded", "rescheduled"}
        ]
        if not effective_results or any(str(item.get("status")) != "resolved" for item in effective_results):
            return None
        if review.get("deterministic_evidence_findings"):
            return None
        if not self.final_feedback_evidence_all_passed(review.get("feedback_tool_evidence")):
            return None
        summary = (
            "All plan steps and final validation commands passed, but the final-review model could not "
            "return a parseable protocol response after repair. Keeping the verified result with an explicit "
            "review-protocol compromise instead of restarting the whole approach."
        )
        resolution = {
            "status": "resolved_with_compromise",
            "note": summary,
            "provenance": "harness_verified_evidence_protocol_compromise",
        }
        return {
            "status": "resolved_with_compromise",
            "needs_rework": False,
            "summary": summary,
            "required_changes": [],
            "verification_evidence": [
                "Step reviews are resolved.",
                "Final reviewer-owned validation commands passed.",
                "Only the reviewer JSON protocol repair failed.",
            ],
            "resolution": resolution,
            "review_protocol_error": True,
            "status_provenance": "harness_verified_evidence_protocol_compromise",
        }

    @staticmethod
    def is_reviewer_protocol_failure(review: dict[str, Any]) -> bool:
        return review.get("review_protocol_error") is True

    def final_feedback_evidence_all_passed(self, evidence: Any) -> bool:
        if not isinstance(evidence, dict):
            return False
        validation_groups = evidence.get("step_validations") or []
        seen_result = False
        for group in validation_groups:
            for result_key in ("validation_results", "accepted_validation_results"):
                for result in group.get(result_key, []) or []:
                    seen_result = True
                    if result.get("timed_out") or result.get("stopped_by_progress_review"):
                        return False
                    if not self.agent.evidence.command_returncode_matches_expected(result):
                        return False
        for result in evidence.get("reviewer_validation_results", []) or []:
            seen_result = True
            if result.get("timed_out") or result.get("stopped_by_progress_review"):
                return False
            if not self.agent.evidence.command_returncode_matches_expected(result):
                return False
        return seen_result

    def approach_review_phase(
        self,
        approach_attempt: int,
        step_results: list[dict[str, Any]],
        final_review: dict[str, Any],
    ) -> dict[str, Any]:
        """Ask whether the executed approach was the right response.

        This is separate from correctness review. A project can pass its plan
        but still reveal that another approach is needed, for example a
        periodic monitoring task that must check again later or a plan that
        satisfied narrow tests while missing the user's broader intent.
        """
        available_evidence = self.approach_review_evidence_catalog(step_results, final_review)
        limit = self.agent.config.loop.max_approach_reattempts
        retry_available = not reached(approach_attempt, limit)
        final_status = self.agent._final_status(step_results, final_review)
        choices = ["stop_unresolved"]
        guidance = []
        if final_status == "resolved":
            choices.insert(0, "keep_result")
            guidance.append("Keep the result if the evidence covers the request.")
        if retry_available:
            choices.append("retry_with_new_approach")
            guidance.append("Retry only if another approach is likely to close a material gap. Otherwise stop for unresolved gaps.")
        else:
            guidance.append("No attempts remain. For any material gap choose stop_unresolved.")
        prompt = {
            "phase": "APPROACH_REVIEW_PHASE",
            "approach_attempt": approach_attempt,
            "max_approach_reattempts": limit,
            "remaining_approach_attempts": "unlimited" if limit is None else max(0, limit - approach_attempt),
            "retry_available": retry_available,
            "workflow_final_status": final_status,
            "available_evidence": available_evidence,
            "expected_json": {
                "decision": choices[0] if len(choices) == 1 else "<" + " | ".join(choices) + ">",
                "summary": "what the evidence confirms and what remains unresolved, if anything",
                "recommended_next_approach": "specific alternative if retrying, otherwise empty" if retry_available else "",
                "evidence_reviewed": ["available_evidence id"],
                "runbook_updates": [],
            },
        }
        raw = self.agent.model_turns.feedback_chat_with_compact_context(
            "APPROACH_REVIEW_PHASE\n"
            f"{ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE}\n"
            f"{APPROACH_REVIEW_CONTRACT}\n"
            f"{' '.join(guidance)}\n"
            f"{JSON_OUTPUT_RULES}\n"
            + _review_payload_text(prompt),
            context_note=(
                "Use the active recent turns, compacted durable memory, and supplied evidence catalog. "
                "This phase reviews approach adequacy, not implementation details already covered by final review."
            ),
            critical_reasoning=True,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="APPROACH_REVIEW_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=True,
        ))
        if self.agent.decisions.status(review) == HARNESS_PROTOCOL_ERROR_STATUS:
            review.setdefault("decision", "stop_unresolved")
            review.setdefault("evidence_reviewed", [])
            review.setdefault("runbook_updates", [])
            review["status_provenance"] = "harness_protocol_validation"
            self.agent.conversation.append(
                "user",
                "APPROACH_REVIEW_RESULT:\n"
                + json.dumps(self.compact_approach_review_for_transcript(review), indent=2),
            )
            self.agent.runbook.append_plan_note(
                f"[approach review {approach_attempt}] protocol error: {review.get('summary', 'no summary')}"
            )
            return review
        evidence_issue = self.approach_review_context_issue(review, available_evidence)
        decision_conflict = final_status != "resolved" and review.get("decision") == "keep_result"
        if evidence_issue or decision_conflict:
            concerns = []
            if evidence_issue:
                concerns.append(evidence_issue)
            if decision_conflict:
                concerns.append(
                    f"The workflow final status is {final_status!r}, but the response selected keep_result. "
                    "Use a listed decision and describe the remaining gap."
                )
            repair_raw = self.agent.model_turns.feedback_chat(
                "APPROACH_REVIEW_CONTEXT_REPAIR\n"
                "Your response followed the JSON shape but has a current-context issue:\n- "
                + "\n- ".join(concerns)
                + "\nAnswer the same approach-review question again. Use only IDs in available_evidence and make the "
                "decision consistent with the evidence. Choose only a listed decision.\n\n"
                + json.dumps(prompt, ensure_ascii=False)
                + "\n\n"
                + "Return only one JSON object matching expected_json. Respect retry_available.",
                critical_reasoning=True,
            )
            review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
                repair_raw,
                phase="APPROACH_REVIEW_PHASE",
                contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
                feedback=True,
                record_feedback_decision=False,
                critical_reasoning=True,
            ))
            if self.agent.decisions.status(review) == HARNESS_PROTOCOL_ERROR_STATUS:
                review.setdefault("decision", "stop_unresolved")
                review.setdefault("evidence_reviewed", [])
                review.setdefault("runbook_updates", [])
                review["status_provenance"] = "harness_protocol_validation"
                evidence_issue = "Approach-review protocol repair did not produce accepted control state."
                decision_conflict = False
            else:
                evidence_issue = self.approach_review_context_issue(review, available_evidence)
                decision_conflict = final_status != "resolved" and review.get("decision") == "keep_result"
            if evidence_issue or decision_conflict:
                unresolved_context = evidence_issue or (
                    f"Workflow final status {final_status!r} remained incompatible with keep_result after repair."
                )
                review = {
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "needs_rework": False,
                    "summary": "Approach review remained inconsistent with supplied workflow evidence after repair.",
                    "decision": "stop_unresolved",
                    "evidence_reviewed": [],
                    "runbook_updates": [unresolved_context],
                    "required_changes": [],
                    "review_protocol_error": True,
                    "status_provenance": "harness_protocol_validation",
                    "_harness_effective_review": True,
                }
                self.agent.model_turns.record_effective_review_if_needed(
                    "APPROACH_REVIEW_PHASE",
                    review,
                    reason="approach_review_context_failure",
                )
        if not review.get("_harness_effective_review"):
            self.agent.model_turns.record_validated_feedback_decision("APPROACH_REVIEW_PHASE", review)
            # A valid assessment can still request an unavailable action. Keep
            # its evidence and next step, but never spend a turn negotiating a limit.
            if not retry_available and self.approach_review_requests_retry(review):
                review = dict(
                    review, decision="stop_unresolved", status="cannot_resolve",
                    needs_rework=False, status_provenance="approach_limit",
                )
                self.agent.model_turns.record_effective_review_if_needed(
                    "APPROACH_REVIEW_PHASE", review, reason="approach_limit",
                )
        self.agent.conversation.append(
            "user",
            "APPROACH_REVIEW_RESULT:\n"
            + json.dumps(self.compact_approach_review_for_transcript(review), indent=2),
        )
        self.agent.runbook.append_plan_note(f"[approach review {approach_attempt}] {review.get('summary', 'no summary')}")
        return review

    def compact_approach_review_for_transcript(self, review: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "status",
            "needs_rework",
            "summary",
            "decision",
            "recommended_next_approach",
            "evidence_reviewed",
            "runbook_updates",
            "required_changes",
            "reviewer_rationale",
            "review_protocol_error",
            "status_provenance",
        )
        payload = {
            key: review.get(key)
            for key in keys
            if review.get(key) not in (None, "", [])
        }
        return self.agent.context.clip_nested_for_transcript(payload, string_limit=800, list_limit=6)

    @staticmethod
    def approach_review_context_issue(
        review: dict[str, Any],
        available_evidence: list[dict[str, str]],
    ) -> str:
        allowed_ids = {str(item.get("id")) for item in available_evidence if item.get("id")}
        cited_ids = review.get("evidence_reviewed")
        if not isinstance(cited_ids, list) or not cited_ids:
            return "evidence_reviewed must cite at least one supplied available_evidence ID"
        unknown = [str(item) for item in cited_ids if str(item) not in allowed_ids]
        if unknown:
            return "evidence_reviewed contains IDs that were not supplied: " + ", ".join(unknown[:5])
        return ""

    def approach_review_evidence_catalog(
        self,
        step_results: list[dict[str, Any]],
        final_review: dict[str, Any],
    ) -> list[dict[str, str]]:
        evidence: list[dict[str, str]] = [
            {
                "id": "project_design:prompt",
                "text": self.agent.context.original_request_for_prompt(1200),
            },
            {
                "id": "analysis:summary",
                "text": self.agent.context.prompt_excerpt(self.agent.context.analysis_summary_for_prompt(), 1200),
            },
            {
                "id": "requirements:summary",
                "text": self.agent.context.prompt_excerpt(self.agent.context.requirements_summary_for_prompt(), 1200),
            },
            {
                "id": "plan:summary",
                "text": self.agent.context.prompt_excerpt(json.dumps(self.agent.context.compact_plan_for_prompt(), ensure_ascii=False), 1200),
            },
        ]
        compact_final = self.compact_final_review_for_approach(final_review)
        for key in ("status", "summary"):
            value = compact_final.get(key)
            if value:
                evidence.append({
                    "id": f"final_review:{key}",
                    "text": self.agent.context.prompt_excerpt(str(value), 1200),
                })
        for key in ("required_changes", "verification_evidence"):
            values = compact_final.get(key)
            if not isinstance(values, list):
                continue
            for index, value in enumerate(values[:8]):
                evidence.append({
                    "id": f"final_review:{key}:{index}",
                    "text": self.agent.context.prompt_excerpt(str(value), 1200),
                })
        for index, result in enumerate(step_results[:8]):
            resolution = result.get("resolution") if isinstance(result.get("resolution"), dict) else {}
            summary = {
                "status": result.get("status"),
                "step_id": result.get("step_id"),
                "attempts": len(result.get("attempts", []) or []),
                "resolution_note": self.agent.context.prompt_excerpt(str(resolution.get("note") or ""), 800),
                "resolution_provenance": resolution.get("provenance"),
            }
            evidence.append({
                "id": f"step_result:{index}",
                "text": self.agent.context.prompt_excerpt(json.dumps(summary, ensure_ascii=False), 1200),
            })
        if self.agent.approach_history:
            evidence.append({
                "id": "approach_history:summary",
                "text": self.agent.context.prompt_excerpt(self.agent.context.approach_history_summary_for_prompt(), 1200),
            })
        return evidence

    def approach_review_requests_retry(self, review: dict[str, Any]) -> bool:
        return str(review.get("decision")) == "retry_with_new_approach"

    def partial_report(self, step_results, final_review, approach_review, *, at_limit: bool) -> str:
        """Describe the reviewed work without promoting plan text to proof of completion."""
        titles = {str(step["id"]): step.get("title") for step in self.agent.plan_steps}
        done, pending = [], []
        for result in step_results:
            if result.get("status") in {"superseded", "rescheduled"}:
                continue
            key = str(result.get("step_id"))
            items = done if result.get("status") == "resolved" else pending
            items.append(str(titles.get(key) or key))
        lines = [
            "Approach limit reached." if at_limit else "Stopped before completion.",
            "Completed steps: " + ("; ".join(done) or "none confirmed"),
        ]
        if pending:
            lines.append("Unfinished steps: " + "; ".join(pending))
        final = self.compact_final_review_for_approach(final_review)
        if final["summary"] and final["summary"] != approach_review["summary"]:
            lines.append("Final review: " + final["summary"])
        lines.append("Unresolved: " + approach_review["summary"])
        for change in final["required_changes"]:
            lines.append("- " + change)
        if approach_review.get("status_provenance") == "approach_limit":
            lines.append("Suggested next approach: " + str(approach_review["recommended_next_approach"]))
        return "\n\n".join(lines)

    def compact_approach_review_for_retry(self, review: dict[str, Any]) -> dict[str, Any]:
        payload = {
            key: value
            for key, value in {
                "status": review.get("status"),
                "summary": review.get("summary"),
                "decision": review.get("decision"),
                "recommended_next_approach": review.get("recommended_next_approach"),
                "runbook_updates": review.get("runbook_updates", []),
                "required_changes": review.get("required_changes", []),
            }.items()
            if value not in (None, "", [])
        }
        return self.agent.context.clip_nested_for_transcript(payload, string_limit=800, list_limit=6)

    def compact_final_review_for_approach(self, final_review: dict[str, Any]) -> dict[str, Any]:
        iterations = final_review.get("iterations") or []
        last = iterations[-1] if iterations else {}
        review = last.get("review") or {}
        return {
            "status": final_review.get("status"),
            "resolution": self.agent.context.clip_nested_for_transcript(
                final_review.get("resolution"),
                string_limit=800,
                list_limit=4,
            ),
            "last_review_status": review.get("status"),
            "last_review_summary": self.agent.context.prompt_excerpt(str(review.get("summary") or ""), 1200),
            "summary": self.agent.context.prompt_excerpt(str(review.get("summary") or final_review.get("summary") or ""), 1200),
            "required_changes": self.agent.context.clip_list_for_transcript(review.get("required_changes", [])),
            "verification_evidence": self.agent.context.clip_list_for_transcript(review.get("verification_evidence", [])),
            "deterministic_evidence_findings": self.agent.context.clip_list_for_transcript(
                review.get("deterministic_evidence_findings", [])
            ),
        }

    def final_project_review(
        self,
        attempt: int,
        step_results: list[dict[str, Any]],
        *,
        _feedback_tool_evidence: dict[str, Any] | None = None,
        _reviewer_validation_round_used: bool = False,
        _prior_review: dict[str, Any] | None = None,
    ) -> dict:
        feedback_tool_evidence = (
            _feedback_tool_evidence
            if _feedback_tool_evidence is not None
            else self.agent.validation.final_feedback_tool_evidence(step_results)
        )
        evidence_findings = self.agent.evidence.project_evidence_findings(step_results, feedback_tool_evidence)
        workspace_artifact_paths = self.agent.evidence.workspace_artifact_paths(feedback_tool_evidence)
        prompt = {
            "phase": "FINAL_PROJECT_REVIEW_PHASE",
            "attempt": attempt,
            "project_design": self.agent.context.original_request_for_prompt(),
            "requirements": self.agent.context.requirements_summary_payload(),
            "plan": self.agent.context.compact_plan_for_prompt(),
            "step_results": self.agent.context.compact_step_results_for_prompt(step_results),
            "evidence_at_a_glance": self.agent.context.review_evidence_at_a_glance(feedback_tool_evidence),
            "feedback_tool_evidence": self.agent.context.compact_final_evidence_for_prompt(feedback_tool_evidence),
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
            "expected_json": {
                "status": "resolved",
                "summary": "concrete final review summary",
                "required_changes": [],
                "verification_evidence": [],
                "validation_commands": [],
            },
        }
        validation_round_instruction = (
            "A reviewer-requested validation round has already been used. Decide from the supplied results; "
            "leave validation_commands empty and name any remaining concrete gap directly.\n"
            if _reviewer_validation_round_used
            else ""
        )
        raw = self.agent.model_turns.feedback_chat_with_compact_context(
            "FINAL_PROJECT_REVIEW_PHASE\n"
            "Review the final project against the original request using the supplied current artifacts, "
            "reviewer-owned validation, git state, and deterministic findings. Do not treat implementation claims "
            "or generated requirements and tests as proof of completion. Set status to exactly resolved, "
            "needs_rework, cannot_resolve, needs_requirements_change, needs_plan_change, skipped_with_note, or "
            "resolved_with_compromise. Use resolved only when evidence is sufficient.\n"
                f"{validation_round_instruction}"
                f"{_review_prompt_guidance(ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE, REVIEWER_VALIDATION_REQUEST_GUIDANCE, deliverable_evidence=True, completion_countercheck=True)}\n"
                + _review_payload_text(prompt, EVIDENCE_REVIEW_PAYLOAD_DECISION_GATE),
            context_note=(
                "Use the active recent turns, compacted durable memory, this final-review payload, and "
                "reviewer-owned validation reruns. Deterministic findings are authoritative. The append-only full "
                "transcript remains an audit artifact. A recorded step is not proof that it passed."
            ),
            critical_reasoning=True,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="FINAL_PROJECT_REVIEW_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=True,
        ))
        requested_validation = list(review.get("validation_commands") or [])
        if requested_validation and not _reviewer_validation_round_used:
            validation_round = self.agent.step_review.run_reviewer_validation_round(
                review,
                source="final_reviewer_requested_validation",
                context={
                    "attempt": attempt,
                    "review_gap": review.get("required_changes", []),
                    "step_results": self.agent.context.compact_step_results_for_prompt(step_results),
                },
            )
            augmented_evidence = self.agent.step_review.evidence_with_reviewer_validation(
                feedback_tool_evidence,
                validation_round,
            )
            final_review = self.final_project_review(
                attempt,
                step_results,
                _feedback_tool_evidence=augmented_evidence,
                _reviewer_validation_round_used=True,
                _prior_review={
                    "status": review.get("status"),
                    "summary": review.get("summary"),
                    "required_changes": review.get("required_changes", []),
                    "validation_commands": requested_validation,
                },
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
                    "Use the supplied results or name a concrete remaining final-project gap."
                ),
            ]
        if evidence_findings and self.agent.decisions.status(review) in {"resolved", "resolved_with_compromise", "skipped_with_note"}:
            review["status"] = "needs_rework"
            review["needs_rework"] = True
            review["summary"] = "Final review cannot resolve because deterministic evidence checks found gaps."
            review["required_changes"] = evidence_findings
        if self.agent.decisions.status(review) in {"resolved", "resolved_with_compromise"} and not review.get("verification_evidence"):
            review["verification_evidence"] = self.final_verification_evidence_summary(feedback_tool_evidence)
        review["feedback_tool_evidence"] = feedback_tool_evidence
        review["deterministic_evidence_findings"] = evidence_findings
        if evidence_findings:
            review["_harness_effective_review"] = True
            self.agent.model_turns.record_effective_review_if_needed(
                "FINAL_PROJECT_REVIEW_PHASE",
                review,
                reason="deterministic_evidence_findings",
            )
        if not review.get("_harness_effective_review"):
            self.agent.model_turns.record_validated_feedback_decision("FINAL_PROJECT_REVIEW_PHASE", review)
        return review

    def final_verification_evidence_summary(self, evidence: dict[str, Any]) -> list[str]:
        """Attach factual evidence IDs when a reviewer omits the redundant list."""
        summaries: list[str] = []
        for validation in evidence.get("step_validations", []) or []:
            results = [
                *list(validation.get("validation_results", []) or []),
                *list(validation.get("accepted_validation_results", []) or []),
            ]
            if not results:
                continue
            passed = sum(
                1
                for result in results
                if self.agent.evidence.command_returncode_matches_expected(result)
                and not result.get("timed_out")
                and not result.get("stopped_by_progress_review")
            )
            summaries.append(
                f"Step {validation.get('step_id')}: {passed}/{len(results)} reviewer-owned validation commands passed."
            )
        reviewer_results = evidence.get("reviewer_validation_results", []) or []
        if reviewer_results:
            passed = sum(
                1
                for result in reviewer_results
                if self.agent.evidence.command_returncode_matches_expected(result)
                and not result.get("timed_out")
                and not result.get("stopped_by_progress_review")
            )
            summaries.append(
                f"Final reviewer-requested validation: {passed}/{len(reviewer_results)} commands passed."
            )
        files = evidence.get("workspace_files", []) or []
        if files:
            summaries.append(f"Reviewer inspected the current bounded workspace snapshot ({len(files)} files).")
        return summaries[:8]

    def apply_final_review_rescues(self, step_results: list[dict[str, Any]], review: dict[str, Any]) -> None:
        """Update current plan state when final evidence supersedes a skipped step.

        The attempt history still records that a step exhausted its local
        review budget, but later prompts and the runbook should show the current
        verified state. Otherwise approach review sees a contradictory workflow:
        fresh final validation passed, while the current plan still says the
        step is skipped.
        """
        evidence = review.get("feedback_tool_evidence")
        if not isinstance(evidence, dict):
            return
        final_validations = {
            str(item.get("step_id")): item
            for item in evidence.get("step_validations", [])
        }
        rescued_ids: list[str] = []
        for step_result in step_results:
            step_id = str(step_result.get("step_id"))
            if not self.agent.evidence.skipped_step_is_superseded_by_final_evidence(step_result, final_validations.get(step_id)):
                continue
            step_result["historical_status"] = step_result.get("status")
            step_result["status"] = "resolved"
            step_result["resolved_by_final_review"] = True
            rescued_ids.append(step_id)
            for step in self.agent.plan_steps:
                if str(step.get("id")) == step_id:
                    step["historical_status"] = step.get("status")
                    step["status"] = "resolved"
                    step["resolved_by_final_review"] = True
                    break
        if rescued_ids:
            self.agent.runbook.append_plan_note(
                "[final review] fresh reviewer-owned evidence resolved previously skipped step(s): "
                + ", ".join(rescued_ids)
            )

    def final_correction_pass(self, attempt: int, review: dict[str, Any]) -> dict:
        prompt = (
            f"FINAL_PROJECT_CORRECTION_PHASE attempt={attempt}\n"
            "Apply only the final review changes needed to make the whole project consistent with requirements. "
            "Choose the repair strategy from the original request, current workspace, and concrete review evidence; "
            "do not blindly implement an unsupported reviewer suggestion. If the requirements or plan boundary is "
            "wrong, use resolution_request instead of forcing a patch. Request validation commands when terminal "
            "execution is appropriate; otherwise leave concrete artifacts covered by the accepted validation "
            "method for reviewer inspection.\n"
            f"{SELF_CHECK_GUIDANCE}\n"
            f"{ANTI_TUNNEL_VISION_GUIDANCE}\n"
            f"{EVIDENCE_TRUST_GUIDANCE}\n"
            f"Do not include harness-owned state files in the files payload: "
            f"{', '.join(sorted(self.agent.runbook.harness_doc_names()))}. The harness creates and updates those files.\n"
            f"Review: {json.dumps(self.agent.context.compact_review_for_correction(review))}\n\n"
            f"{IMPLEMENTATION_CONTRACT}"
        )
        raw = self.agent.model_turns.implementation_chat(
            prompt,
            use_skill=True,
            max_tokens=self.agent.model_turns.implementation_payload_tokens(critical_reasoning=True),
            critical_reasoning=True,
        )
        payload = self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="FINAL_PROJECT_CORRECTION_PHASE",
            contract=IMPLEMENTATION_CONTRACT,
            critical_reasoning=True,
        )
        payload = self.agent.implementation.normalize_implementation_payload(payload)
        allowed_files, skipped_harness_files = self.agent.runbook.split_model_writable_files(payload.get("files", []))
        allowed_files, final_state_failures = self.agent.runbook.filter_files_for_final_state(allowed_files)
        written, file_write_failures = self.agent.runbook.write_model_files(allowed_files)
        file_write_failures = [*final_state_failures, *file_write_failures]
        command_results = []
        if self.agent.config.mcp_tools.terminal:
            command_results = self.agent.tool_review.run_verified_commands(
                payload.get("commands", []),
                source="final_correction",
                context={
                    "attempt": attempt,
                    "review": self.agent.context.compact_review_for_correction(review),
                    "purpose": "Implementation-agent requested terminal commands for final correction.",
                },
            )
        self.agent.runbook.append_plan_note(f"[final correction attempt {attempt}] {payload.get('plan_note', 'completed')}")
        return {
            "written": written,
            "commands": command_results,
            "raw": payload,
            "skipped_harness_files": skipped_harness_files,
            "file_write_failures": file_write_failures,
        }
