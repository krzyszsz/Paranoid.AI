from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .component import WorkflowComponent
from .prompts import (
    ANTI_TUNNEL_VISION_GUIDANCE,
    EVIDENCE_TRUST_GUIDANCE,
    ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE,
    PLAN_REFINEMENT_CONTRACT,
    PLAN_REVIEW_PAYLOAD_DECISION_GATE,
    PLAN_SCOPE_RULES,
    REQUIREMENTS_CONTRACT,
    REVIEW_PAYLOAD_DECISION_GATE,
    SELF_CHECK_GUIDANCE,
    _review_payload_text,
    _review_prompt_guidance,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
    review_directive_text,
)
from .transcript_text import (
    _normalize_workspace_path_text,
)
from .web_research import (
    compact_research_for_prompt,
)
from .workspace import (
    normalize_plan_steps,
)


class Planning(WorkflowComponent):
    """Review requirements and validate step dependencies and command lifecycle."""

    def plan_needs_lifecycle_review(self) -> bool:
        """Return whether later steps could invalidate an earlier validation."""
        for index, step in enumerate(self.agent.plan_steps[:-1]):
            if step.get("validation_commands") and any(
                later.get("status", "pending") not in {"superseded", "skipped"}
                for later in self.agent.plan_steps[index + 1:]
            ):
                return True
        return False

    def confirm_plan_validation_lifecycle(
        self,
        review: dict[str, Any],
        *,
        prompt: dict[str, Any],
    ) -> dict[str, Any]:
        """Confirm prescribed process constraints and final validation lifecycle."""
        accepting = {"resolved", "skipped_with_note", "resolved_with_compromise"}
        if self.agent.decisions.status(review) not in accepting:
            return review
        phase = "PLAN_VALIDATION_LIFECYCLE_PHASE"
        contract_payload = {
            "decision": "valid",
            "summary": "validation lifecycle result",
            "required_changes": [],
        }
        lifecycle_prompt = {
            "phase": phase,
            "original_request": prompt.get("original_request"),
            "plan": prompt.get("plan", []),
            "expected_json": contract_payload,
        }
        contract = json.dumps(contract_payload, ensure_ascii=False)
        raw = self.agent.model_turns.feedback_chat(
            phase
            + "\nFirst compare the plan with the original request for explicitly prescribed invocations, "
            "sequences, timeout behavior, and verification processes. A supplemental check may coexist with a "
            "prescribed process, but it cannot replace it; require a plan change when the prescribed process is "
            "missing or contradicted. Do not require exact mechanics that the user did not specify. Then review "
            "validation lifecycle: the harness reruns every validation command after the last plan step unless "
            "that command object "
            "sets `final_state` to false. Trace the supplied plan in order. Decide whether every command that will "
            "be replayed should still return its expected code after all later cleanup and state transitions. If "
            "later work intentionally invalidates an earlier observation, require `final_state: false` on that "
            "earlier command. Do not reject the intended final state. Review only these process-fit and lifecycle "
            "questions. Use "
            "`decision: \"valid\"` with an empty `required_changes` list, or `decision: \"needs_plan_change\"` "
            "with one or more concrete corrections.\n\n"
            + json.dumps(lifecycle_prompt, ensure_ascii=False)
            + "\n\nRequired contract:\n"
            + contract,
            critical_reasoning=True,
        )
        decision = self.agent.response_repair.extract_json_or_retry(
            raw,
            phase=phase,
            contract=contract,
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=True,
        )
        if self.agent.decisions.status(decision) == HARNESS_PROTOCOL_ERROR_STATUS:
            effective = dict(decision)
            effective["_harness_effective_review"] = True
            self.agent.model_turns.record_effective_review_if_needed(
                "PLAN_VALIDATION_PHASE",
                effective,
                reason="plan_validation_lifecycle_protocol_failure",
            )
            return effective
        if decision.get("decision") == "valid":
            return review

        effective = dict(review)
        effective["status"] = (
            "needs_plan_change"
            if decision.get("decision") == "needs_plan_change"
            else "cannot_resolve"
        )
        effective["needs_rework"] = True
        effective["reviewer_summary"] = str(review.get("summary") or "")
        effective["summary"] = str(decision.get("summary") or "")
        effective["required_changes"] = [
            str(item)
            for item in decision.get("required_changes", [])
            if str(item).strip()
        ]
        effective["_harness_effective_review"] = True
        self.agent.model_turns.record_effective_review_if_needed(
            "PLAN_VALIDATION_PHASE",
            effective,
            reason=(
                "validated_plan_validation_lifecycle"
                if decision.get("decision") == "needs_plan_change"
                else "plan_validation_lifecycle_protocol_failure"
            ),
        )
        return effective

    def validation_command_compromise_review(
        self,
        scope: str,
        findings: list[str],
        *,
        status: str,
    ) -> dict[str, Any]:
        unique_findings: list[str] = []
        for finding in findings:
            if finding not in unique_findings:
                unique_findings.append(finding)
        return {
            "status": status,
            "needs_rework": False,
            "summary": (
                f"Repeated {scope} repairs now concern only rejected planned validation commands. "
                "Continue with the user-visible requirements and require fresh executable evidence later."
            ),
            "required_changes": unique_findings,
            "cross_check_questions": [
                "Would another planned-command edit improve user-facing work, or only repeat a reviewer-owned verification change?"
            ],
            "verification_evidence": [],
            "_harness_finding_scope": "validation_commands",
        }

    def apply_validation_command_compromise_to_plan(self, review: dict[str, Any]) -> None:
        """Remove only validation commands rejected by deterministic checks.

        Later implementation and review phases can still use fresh commands the
        model actually runs, and those commands are verified before execution.
        """
        removed = 0
        for step in self.agent.plan_steps:
            commands = list(step.get("validation_commands") or [])
            kept_commands: list[Any] = []
            removed_commands: list[Any] = []
            for command in commands:
                probe_step = dict(step)
                probe_step["validation_commands"] = [command]
                command_findings = self.validation_command_protocol_findings(probe_step)
                if command_findings:
                    removed_commands.append(command)
                else:
                    kept_commands.append(command)
            if not removed_commands:
                continue
            removed += len(removed_commands)
            step["validation_commands"] = kept_commands
            notes = list(step.get("validation_notes") or [])
            notes.append(
                "Removed rejected planned validation command(s) after repeated validation-command-only repairs; "
                "implementation and review must provide fresh executable evidence for this step."
            )
            step["validation_notes"] = notes
        if removed:
            self.agent.requirements["plan"] = self.agent.plan_steps
            self.agent.runbook.append_plan_note(
                f"[plan] removed {removed} rejected planned validation command(s) after compromise: "
                f"{review.get('summary', '')}"
            )

    @staticmethod
    def normalize_model_requirements_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """Translate the neutral model path-policy choice into control state."""
        normalized = dict(payload)
        final_state = normalized.get("final_state")
        if not isinstance(final_state, dict):
            return normalized
        final_state = dict(final_state)
        policy = final_state.pop("unrequested_new_paths_policy", None)
        if policy in {"allow", "restrict"}:
            final_state["allow_unrequested_new_paths"] = policy == "allow"
        normalized["final_state"] = final_state
        return normalized

    def requirements_refinement_phase(
        self,
        extra_context: str | None = None,
        *,
        preserve_plan_state: bool = False,
    ) -> dict:
        """Turn an underspecified project brief into requirements and a draft plan."""
        iterations: list[dict[str, Any]] = []
        latest: dict[str, Any] = {}
        review: dict[str, Any] = {}
        for index in range(1, self.agent.config.phases.requirements_refinement.max_iterations + 1):
            critical_reasoning = self.agent.model_turns.critical_reasoning_for_iteration(
                index,
                inherited_rework=bool(extra_context),
            )
            prompt = (
                f"REQUIREMENTS_REFINEMENT_PHASE iteration={index}\n"
                "Turn the original request and analysis into clear requirements, explicit assumptions, and an "
                "ordered verifiable plan. Do not write project files. Preserve requested inclusions, exclusions, "
                "interfaces, artifacts, and final-state limits; resolve only gaps needed to proceed. Make steps "
                "coherent dependency or review boundaries, and complete planning_confirmation from the actual "
                "plan. If prior review evidence rejects a choice, "
                "reconsider it rather than copying the rejected draft.\n"
                f"{self.agent.environment.default_quality_instruction()}\n"
                f"{self.agent.environment.execution_environment_guidance()}\n"
                f"{self.agent.runbook.harness_state_file_guidance()}\n"
                f"Problem analysis summary: {self.agent.context.analysis_summary_for_prompt()}\n"
                "Use the recommended path only while it remains supported; preserve its fallback trigger.\n"
                f"Web research evidence: {compact_research_for_prompt(self.agent.web_research_result)}\n"
                "Use fetched sources when present and do not invent citations when research was unavailable.\n"
                    f"{SELF_CHECK_GUIDANCE}\n"
                    f"{ANTI_TUNNEL_VISION_GUIDANCE}\n"
                    f"{EVIDENCE_TRUST_GUIDANCE}\n"
                    f"Extra context: {extra_context or 'none'}\n\n{REQUIREMENTS_CONTRACT}"
            )
            raw = self.agent.model_turns.implementation_chat(
                prompt,
                max_tokens=self.agent.model_turns.structured_control_tokens(
                    critical_reasoning=critical_reasoning,
                ),
                critical_reasoning=critical_reasoning,
            )
            try:
                latest = self.agent.response_repair.extract_json_or_retry(
                    raw,
                    phase="REQUIREMENTS_REFINEMENT_PHASE",
                    contract=REQUIREMENTS_CONTRACT,
                    critical_reasoning=critical_reasoning,
                )
            except Exception as exc:
                latest = {
                    "project_summary": "Requirements refinement failed to return parseable JSON.",
                    "refined_requirements": [
                        "The implementation model must retry with valid JSON before implementation can start."
                    ],
                    "final_state": {
                        "required_project_paths": [],
                        "allow_unrequested_new_paths": True,
                        "other_constraints": [],
                    },
                    "assumptions": [f"Requirements parse failure recorded: {exc}"],
                    "open_questions": [],
                    "planning_confirmation": {
                        "is_feasible": False,
                        "is_clear": False,
                        "is_verifiable": False,
                        "verification_strategy": "",
                        "remaining_risks": ["No validated requirements or plan yet."],
                    },
                    "plan": [],
                    "parse_error": str(exc),
                }
            latest = self.normalize_model_requirements_payload(latest)
            previous_steps = self.agent.plan_steps
            self.agent.requirements = latest
            normalized_steps = normalize_plan_steps(latest.get("plan", []))
            self.agent.plan_steps = (
                self.merge_refined_plan_steps(previous_steps, normalized_steps)
                if preserve_plan_state
                else normalized_steps
            )
            self.agent.requirements["plan"] = self.agent.plan_steps
            for step in self.agent.plan_steps:
                step.setdefault("status", "pending")
            self.agent.runbook.write_requirements_doc()
            self.agent.runbook.write_plan_doc()
            review = self.requirements_review(
                index,
                latest,
                critical_reasoning=critical_reasoning,
            )
            iterations.append({"iteration": index, "requirements": latest, "review": review})
            review_status = self.agent.decisions.status(review)
            if review_status == HARNESS_PROTOCOL_ERROR_STATUS:
                resolution = self.agent.decisions.protocol_error_resolution("requirements review", review)
                self.agent.last_requirements_review = self.agent.context.compact_review_for_transcript(review)
                self.agent.runbook.append_plan_note(f"[requirements] {resolution['note']}")
                self.agent.runbook.write_requirements_doc(review)
                return {
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "iterations": iterations,
                    "resolution": resolution,
                }
            if review_status == "resolved" or (
                review_status == "skipped_with_note"
                and review.get("_harness_finding_scope") == "validation_commands"
            ):
                self.agent.last_requirements_review = {}
                doc_review = self.requirements_review_for_doc(review)
                self.agent.runbook.write_requirements_doc(doc_review)
                if review_status == "skipped_with_note":
                    self.agent.runbook.append_plan_note(
                        "[requirements] accepted with validation-command compromise after iteration "
                        f"{index}: {doc_review.get('summary', '')}"
                    )
                else:
                    self.agent.runbook.append_plan_note(f"[requirements] resolved after iteration {index}: {doc_review.get('summary', '')}")
                return {"status": review_status, "iterations": iterations}
            self.agent.last_requirements_review = self.agent.context.compact_review_for_transcript(review)
            self.agent.conversation.append(
                "user",
                review_directive_text(
                    "REQUIREMENTS_REWORK_DIRECTIVE",
                    "Revise requirements using this review while preserving the original request as the scope boundary.",
                    self.agent.context.compact_review_for_transcript(review),
                ),
            )
        fallback = self.agent.decisions.fallback_resolution("requirements", review)
        self.agent.requirements.setdefault("assumptions", []).append(fallback["note"])
        self.agent.runbook.write_requirements_doc(review)
        return {"status": fallback["status"], "iterations": iterations, "resolution": fallback}

    def requirements_review(
        self,
        index: int,
        requirements: dict[str, Any],
        *,
        critical_reasoning: bool = False,
    ) -> dict:
        """Ask the feedback agent whether requirements are actionable enough."""
        prompt = {
            "phase": "REQUIREMENTS_REVIEW_PHASE",
            "iteration": index,
            "project_design": self.agent.context.original_request_for_prompt(),
            "requirements": requirements,
            "web_research_evidence": self.agent.web_research_result,
            "default_quality_policy": self.agent.environment.default_quality_policy_payload(),
            "execution_environment": self.agent.environment.execution_environment_payload(),
            "expected_json": {
                "status": "resolved",
                "summary": "review summary",
                "required_changes": [],
            },
        }
        raw = self.agent.model_turns.feedback_chat(
            "REQUIREMENTS_REVIEW_PHASE\n"
            "Decide whether the requirements preserve the original request, resolve necessary gaps, and support "
            "a feasible verifiable plan. Reject concrete ambiguity, contradiction, scope expansion, or missing "
            "verification strategy. Cross-check refined requirements, final-state constraints, planning confirmation, "
            "and the embedded plan; reject a mandatory constraint or promised check that the plan leaves to an "
            "unspecified later phase. Check separately whether an explicit source constraint limits artifact contents "
            "or retained project paths. A requested-deliverable list alone is not an exclusive path inventory; "
            "accept a restrictive path policy only when its stated basis identifies an explicit original-request or "
            "workspace constraint. Detailed step boundaries "
            "and semantic command adequacy belong to the separate "
            "plan-validation phase; do not reject otherwise sound requirements merely to prescribe a preferred "
            "validator. Apply the supplied environment, quality, and research context only under its stated "
            "conditions. Request a specific assumption when it can safely resolve a gap; otherwise "
            "use one of needs_rework, needs_requirements_change, or cannot_resolve. Use resolved only when the "
            "current requirements are adequate. Do not invent a replacement interface.\n"
            f"{_review_prompt_guidance(ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE)}\n"
            + _review_payload_text(prompt, REVIEW_PAYLOAD_DECISION_GATE),
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="REQUIREMENTS_REVIEW_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.decisions.normalize_review(review)
        self.agent.model_turns.record_validated_feedback_decision("REQUIREMENTS_REVIEW_PHASE", review)
        return review

    def deterministic_requirements_review(self, findings: list[str]) -> dict[str, Any]:
        """Return an authoritative requirements review for deterministic blockers.

        Deterministic checks are local harness invariants, not reviewer opinions.
        Asking the feedback model anyway can produce contradictory durable
        history such as "resolved" immediately followed by a rework directive.
        """
        unique_findings: list[str] = []
        for finding in findings:
            if finding not in unique_findings:
                unique_findings.append(finding)
        return {
            "status": "needs_requirements_change",
            "needs_rework": True,
            "summary": "Deterministic requirements checks found unresolved validation or environment issues.",
            "required_changes": unique_findings,
            "cross_check_questions": [],
            "verification_evidence": [],
        }

    def requirements_review_for_doc(self, review: dict[str, Any]) -> dict[str, Any]:
        """Avoid preserving stale reviewer prose as authoritative requirements memory."""
        sanitized = dict(review)
        return sanitized

    def plan_validation_phase(self, *, inherited_rework: bool = False) -> dict:
        """Block implementation until the ordered plan is executable and checkable."""
        iterations: list[dict[str, Any]] = []
        review: dict[str, Any] = {}
        for index in range(1, self.agent.config.phases.plan_validation.max_iterations + 1):
            critical_reasoning = self.agent.model_turns.critical_reasoning_for_iteration(
                index,
                inherited_rework=inherited_rework,
            )
            review = self.plan_validation_review(
                index,
                critical_reasoning=critical_reasoning,
            )
            iterations.append({"iteration": index, "review": review, "plan": self.agent.plan_steps})
            status = self.agent.decisions.status(review)
            if status == HARNESS_PROTOCOL_ERROR_STATUS:
                resolution = self.agent.decisions.protocol_error_resolution("plan validation", review)
                self.agent.runbook.append_plan_note(f"[plan] {resolution['note']}")
                self.agent.runbook.write_plan_doc()
                return {
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "iterations": iterations,
                    "resolution": resolution,
                }
            if status in {"resolved", "resolved_with_compromise"}:
                if status == "resolved_with_compromise":
                    self.apply_validation_command_compromise_to_plan(review)
                self.agent.runbook.append_plan_note(f"[plan] validated after iteration {index}: {review.get('summary', '')}")
                self.agent.runbook.write_plan_doc()
                return {"status": status, "iterations": iterations}
            if status == "needs_requirements_change":
                requirements_result = self.requirements_refinement_phase(
                    extra_context=json.dumps(self.agent.context.compact_review_for_transcript(review)),
                    preserve_plan_state=True,
                )
                iterations[-1]["requirements_refinement"] = requirements_result
                blocker = self.agent._blocking_phase_step("requirements", requirements_result)
                if blocker is not None:
                    blocker_status = str(blocker.get("status") or "cannot_resolve")
                    return {
                        "status": blocker_status,
                        "iterations": iterations,
                        "resolution": blocker.get("resolution", {
                            "status": blocker_status,
                            "note": blocker.get("last_review_summary", "Requirements change did not resolve."),
                        }),
                    }
                if index >= self.agent.config.phases.plan_validation.max_iterations:
                    note = (
                        "Requirements changed on the final plan-validation iteration, so the revised plan has not "
                        "received a fresh validation review. Increase the plan-validation budget or retry the "
                        "approach before implementation."
                    )
                    self.agent.runbook.append_plan_note(f"[plan] {note}")
                    return {
                        "status": "cannot_resolve",
                        "iterations": iterations,
                        "resolution": {"status": "cannot_resolve", "note": note},
                    }
                continue
            if status == "cannot_resolve":
                note = str(review.get("summary") or "Plan reviewer could not resolve the plan.")
                self.agent.runbook.append_plan_note(f"[plan] cannot resolve: {note}")
                return {
                    "status": "cannot_resolve",
                    "iterations": iterations,
                    "resolution": {"status": "cannot_resolve", "note": note},
                }
            refined = self.plan_refinement_pass(
                index,
                review,
                critical_reasoning=critical_reasoning,
            )
            iterations[-1]["refinement"] = refined
        fallback = self.agent.decisions.fallback_resolution("plan", review)
        self.agent.runbook.append_plan_note(fallback["note"])
        self.agent.runbook.write_plan_doc()
        return {"status": fallback["status"], "iterations": iterations, "resolution": fallback}

    def plan_validation_review(self, index: int, *, critical_reasoning: bool = False) -> dict:
        """Combine deterministic plan checks with model-based plan critique."""
        validation_command_findings: list[str] = []
        requirements_boundary_findings: list[str] = []
        structural_findings = self.plan_structural_findings(
            command_findings_out=validation_command_findings,
            requirements_boundary_findings_out=requirements_boundary_findings,
        )
        deterministic_blockers = [
            finding
            for finding in structural_findings
            if finding not in requirements_boundary_findings
        ]
        prompt = {
            "phase": "PLAN_VALIDATION_PHASE",
            "iteration": index,
            "original_request": self.agent.context.original_request_for_prompt(),
            "requirements": self.agent.context.requirements_summary_payload(include_planning_context=True),
            "default_quality_policy": self.agent.environment.default_quality_policy_payload(),
            "web_research_evidence": compact_research_for_prompt(self.agent.web_research_result),
            "execution_environment": self.agent.environment.execution_environment_payload(),
            "plan": self.agent.plan_steps,
            "deterministic_structural_findings": structural_findings,
            "checks": self.plan_validation_prompt_checks(),
            "expected_json": {
                "status": "resolved",
                "summary": "review summary",
                "required_changes": [],
            },
        }
        if deterministic_blockers:
            if index > 1 and set(deterministic_blockers).issubset(set(validation_command_findings)):
                return self.validation_command_compromise_review(
                    "plan",
                    deterministic_blockers,
                    status="resolved_with_compromise",
                )
            return self.deterministic_plan_validation_review(deterministic_blockers)

        raw = self.agent.model_turns.feedback_chat(
            "PLAN_VALIDATION_PHASE\n"
            "Confirm that the plan preserves the original request, including explicit exclusions and final-state "
            "limits, and is feasible, ordered, proportionate, and verifiable. Each step needs a real boundary and "
            "evidence that tests what it owns. Treat "
            "deterministic findings as authoritative observations; otherwise identify only concrete semantic or "
            "planning gaps. Set status to exactly resolved, needs_plan_change, needs_requirements_change, or "
            "cannot_resolve. A retained-path conflict needs requirements change when the original request requires "
            "that artifact but the accepted path policy excludes it; it needs plan change when the path is only an "
            "unnecessary helper.\n"
            f"{_review_prompt_guidance(PLAN_SCOPE_RULES, ORIGINAL_REQUEST_FIT_CHECK_GUIDANCE, self.agent.runbook.harness_state_file_guidance())}\n"
            + _review_payload_text(prompt, PLAN_REVIEW_PAYLOAD_DECISION_GATE),
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="PLAN_VALIDATION_PHASE",
            contract=json.dumps(prompt["expected_json"], ensure_ascii=False),
            feedback=True,
            record_feedback_decision=False,
            critical_reasoning=critical_reasoning,
        ))
        if self.plan_needs_lifecycle_review():
            review = self.confirm_plan_validation_lifecycle(
                review,
                prompt=prompt,
            )
        if not review.get("_harness_effective_review"):
            self.agent.model_turns.record_validated_feedback_decision("PLAN_VALIDATION_PHASE", review)
        return review

    def plan_validation_prompt_checks(self) -> list[str]:
        """Return phase-local checks; the reviewer owns semantic judgment."""
        checks = [
            "the plan preserves requested deliverables, exclusions, interfaces, examples, behaviors, and constraints",
            "the plan represents every mandatory constraint and verification promise in the accepted requirements rather than deferring it to an unspecified later phase",
            "steps are coherent boundaries in executable dependency order",
            "persistent_paths declares every path retained by a step and does not both require and forbid an acceptance artifact",
            "relative plan and validation paths use execution_environment.workspace_cwd rather than a guessed parent directory",
            "each step has acceptance criteria and proportional evidence for its user-facing surface",
            "each explicitly listed success or failure class has direct evidence or one inspected common mechanism that covers it",
            "validation checks semantics, can fail on a plausible wrong result, and requires exact representation only when requested",
            "validation is observational and leaves no persistent byproducts",
            "replayable checks survive the last step; intentional intermediate checks set final_state false",
            "harness state files are not treated as project deliverables",
            "the configured quality and research policies are applied only when their conditions hold",
        ]
        return checks

    def deterministic_plan_validation_review(self, findings: list[str]) -> dict[str, Any]:
        """Return an authoritative plan review for local structural blockers."""
        unique_findings: list[str] = []
        for finding in findings:
            if finding not in unique_findings:
                unique_findings.append(finding)
        return {
            "status": "needs_plan_change",
            "needs_rework": True,
            "summary": "Deterministic plan checks found unresolved structural validation issues.",
            "required_changes": unique_findings,
            "cross_check_questions": [],
            "verification_evidence": [],
        }

    def plan_refinement_pass(
        self,
        index: int,
        review: dict[str, Any],
        *,
        critical_reasoning: bool = False,
    ) -> dict:
        """Let the implementation model repair the plan while preserving context."""
        prompt = (
            f"PLAN_REFINEMENT_PHASE iteration={index}\n"
            "Revise only the ordered plan so every step has a distinct boundary and is verifiable. "
            "Keep requirements unless the review explicitly says they must change.\n"
            "Return the plan/refined planning confirmation contract below; do not repeat "
            "the full requirements list unless those details are needed for clarity. Apply the shared plan-scope "
                "and validation-command rules in the contract below.\n"
                f"{SELF_CHECK_GUIDANCE}\n"
                f"{ANTI_TUNNEL_VISION_GUIDANCE}\n"
                f"{self.agent.environment.execution_environment_guidance()}\n"
            f"{self.agent.runbook.harness_state_file_guidance()}\n"
            f"Requirements summary: {self.agent.context.requirements_summary_for_prompt()}\n"
            f"Current plan: {json.dumps(self.agent.plan_steps)}\n"
            f"Web research evidence: {compact_research_for_prompt(self.agent.web_research_result)}\n"
            f"Review: {json.dumps(self.agent.context.compact_review_for_transcript(review))}\n\n"
            f"{PLAN_REFINEMENT_CONTRACT}"
        )
        raw = self.agent.model_turns.implementation_chat(
            prompt,
            max_tokens=self.agent.model_turns.structured_control_tokens(
                critical_reasoning=critical_reasoning,
            ),
            critical_reasoning=critical_reasoning,
        )
        try:
            payload = self.agent.response_repair.extract_json_or_retry(
                raw,
                phase="PLAN_REFINEMENT_PHASE",
                contract=PLAN_REFINEMENT_CONTRACT,
                critical_reasoning=critical_reasoning,
            )
        except Exception as exc:
            payload = {
                "plan": self.agent.plan_steps,
                "parse_error": str(exc),
                "planning_confirmation": self.agent.requirements.get("planning_confirmation", {}),
            }
            self.agent.runbook.append_plan_note(
                "Plan refinement output could not be parsed after repair; keeping previous plan for another review."
            )
        if payload.get("refined_requirements"):
            self.agent.requirements = payload
        elif isinstance(payload.get("planning_confirmation"), dict):
            self.agent.requirements["planning_confirmation"] = payload["planning_confirmation"]
        previous_steps = self.agent.plan_steps
        self.agent.plan_steps = self.merge_refined_plan_steps(
            previous_steps,
            normalize_plan_steps(payload.get("plan", self.agent.plan_steps)),
        )
        # Keep the embedded requirements copy consistent with the authoritative
        # top-level plan so later reviews do not see both old and new commands.
        self.agent.requirements["plan"] = self.agent.plan_steps
        self.agent.runbook.append_plan_note(f"Plan refined after review iteration {index}.")
        self.agent.runbook.write_plan_doc()
        return payload

    def merge_refined_plan_steps(
        self,
        previous_steps: list[dict[str, Any]],
        refined_steps: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Merge model-owned plan content with harness-owned execution state.

        A feedback review may request a plan change in the middle of a step.
        The implementation loop already holds a reference to that step dict, so
        simply assigning ``self.plan_steps = new_steps`` leaves reviewer-owned
        validation stuck on stale commands. Updating matching step dictionaries
        in place keeps the active loop, plan document, and final review aligned.
        """
        plan_fields = {
            "id",
            "title",
            "description",
            "depends_on",
            "persistent_paths",
            "acceptance_criteria",
            "validation_method",
            "validation_commands",
        }
        state_invalidating_fields = plan_fields - {"title"}
        previous_by_id = {str(step.get("id")): step for step in previous_steps if step.get("id") is not None}
        merged: list[dict[str, Any]] = []
        for refined in refined_steps:
            step_id = str(refined.get("id")) if refined.get("id") is not None else ""
            existing = previous_by_id.get(step_id)
            if existing is None:
                merged.append(refined)
                continue
            if refined is existing:
                merged.append(existing)
                continue
            state_invalidating_change = any(
                existing.get(field) != refined.get(field)
                for field in state_invalidating_fields
            )
            workflow_state = {
                key: value
                for key, value in existing.items()
                if key not in plan_fields
            }
            existing.clear()
            existing.update({key: value for key, value in refined.items() if key in plan_fields})
            if state_invalidating_change:
                existing["status"] = "pending"
            else:
                # A title is only a display label. Rewording it while
                # regenerating a full plan does not invalidate accepted work.
                existing.update(workflow_state)
                existing.setdefault("status", "pending")
            merged.append(existing)
        return merged

    def next_pending_step(self) -> dict[str, Any] | None:
        """Return the next unresolved step from the current, possibly refined plan."""
        for step in self.agent.plan_steps:
            if str(step.get("status", "pending")).strip() not in {
                "resolved",
                "cannot_resolve",
                HARNESS_PROTOCOL_ERROR_STATUS,
                "skipped",
                "skipped_with_note",
            }:
                return step
        return None

    def dependency_blocker_for_step(self, step: dict[str, Any]) -> dict[str, Any] | None:
        """Return a blocker when a step cannot run because a prerequisite is unresolved.

        The scheduler may continue after a failed step when configured to do so,
        but dependency edges must still be authoritative. Running a dependent
        implementation after its prerequisite failed produces misleading repair
        loops and can hide the actual failure.
        """
        steps_by_id = {str(candidate.get("id")): candidate for candidate in self.agent.plan_steps if candidate.get("id") is not None}
        for dep in step.get("depends_on", []) or []:
            dep_id = str(dep)
            dep_step = steps_by_id.get(dep_id)
            if dep_step is None:
                return {
                    "dependency": dep_id,
                    "dependency_status": "missing",
                    "summary": f"Step {step.get('id')} depends on missing step {dep_id}.",
                }
            dep_status = str(dep_step.get("status", "pending")).strip()
            if dep_status in {"resolved", "skipped_with_note"}:
                continue
            return {
                "dependency": dep_id,
                "dependency_status": dep_status,
                "summary": (
                    f"Step {step.get('id')} depends on {dep_id}, but {dep_id} is {dep_status}; "
                    "the dependent step cannot be executed until its prerequisite is resolved."
                ),
            }
        return None

    def blocked_dependency_step_result(self, step: dict[str, Any], blocker: dict[str, Any]) -> dict[str, Any]:
        """Mark a step as blocked by dependency state without calling the model."""
        step["status"] = "cannot_resolve"
        summary = str(blocker.get("summary") or "A required dependency was not resolved.")
        self.agent.runbook.append_plan_note(f"[{step['id']}] cannot resolve due to dependency: {summary}")
        self.agent.runbook.write_plan_doc()
        return {
            "step_id": step["id"],
            "status": "cannot_resolve",
            "blocked_by_dependency": blocker,
            "attempts": [],
        }

    def plan_structural_findings(
        self,
        *,
        command_findings_out: list[str] | None = None,
        requirements_boundary_findings_out: list[str] | None = None,
    ) -> list[str]:
        """Cheap deterministic guardrails before the model-based plan review.

        The reviewer still makes the judgment call, but these findings prevent
        obvious misses such as empty validation commands or broken dependencies
        from slipping through just because a model review was too generous.
        """
        findings: list[str] = []
        if not self.agent.plan_steps:
            return ["Plan has no steps."]
        final_state = self.agent.requirements.get("final_state") if isinstance(self.agent.requirements, dict) else None
        restrict_new_paths = (
            isinstance(final_state, dict)
            and final_state.get("allow_unrequested_new_paths") is False
            and not self.agent.initial_project_paths_truncated
        )
        required_paths = [
            _normalize_workspace_path_text(path)
            for path in (final_state or {}).get("required_project_paths", [])
            if isinstance(path, str) and path.strip()
        ]
        declared_persistent_paths: list[str] = []
        available_project_paths = set(self.agent.initial_project_paths)
        seen_ids: set[str] = set()
        for step in self.agent.plan_steps:
            step_id = str(step.get("id") or "<missing>")
            if step_id in seen_ids:
                findings.append(f"Duplicate step id: {step_id}.")
            seen_ids.add(step_id)
            if not step.get("acceptance_criteria"):
                findings.append(f"{step_id} has no acceptance criteria.")
            if not step.get("validation_commands") and not str(step.get("validation_method") or "").strip():
                findings.append(f"{step_id} has no validation commands or explicit validation method.")
            persistent_paths = step.get("persistent_paths", [])
            if not isinstance(persistent_paths, list):
                findings.append(f"{step_id} persistent_paths must be a list.")
                persistent_paths = []
            for path in persistent_paths:
                normalized = _normalize_workspace_path_text(path)
                declared_persistent_paths.append(normalized)
                available_project_paths.add(normalized)
                if (
                    restrict_new_paths
                    and normalized not in self.agent.initial_project_paths
                    and not self.agent.runbook.path_matches_final_state(normalized, required_paths)
                ):
                    finding = (
                        f"{step_id} declares unrequested persistent path {normalized}; accepted final-state "
                        "requirements allow only listed new project paths. Make the helper temporary or revise "
                        "the plan without it."
                    )
                    findings.append(finding)
                    if requirements_boundary_findings_out is not None:
                        requirements_boundary_findings_out.append(finding)
            command_findings = self.validation_command_protocol_findings(step)
            findings.extend(command_findings)
            if command_findings_out is not None:
                command_findings_out.extend(command_findings)
            for index, command in enumerate(step.get("validation_commands") or []):
                entrypoint = self.direct_validation_entrypoint_path(command)
                if entrypoint and entrypoint not in available_project_paths:
                    findings.append(
                        f"{step_id} validation command {index} invokes local entrypoint {entrypoint}, but it "
                        "is absent from the initial workspace and no current or earlier step declares it in "
                        "persistent_paths. Use an existing or declared artifact, or a self-contained "
                        "observational command."
                    )
            for dep in step.get("depends_on", []):
                if dep not in seen_ids:
                    findings.append(f"{step_id} depends on {dep}, which has not appeared earlier in the ordered plan.")
        if restrict_new_paths:
            for required in required_paths:
                if required in self.agent.initial_project_paths:
                    continue
                if any(self.agent.runbook.path_matches_final_state(path, [required]) for path in declared_persistent_paths):
                    continue
                findings.append(f"No plan step declares required final project path {required} in persistent_paths.")
        confirmation = self.agent.requirements.get("planning_confirmation") if isinstance(self.agent.requirements, dict) else None
        if not isinstance(confirmation, dict):
            findings.append("Requirements are missing planning_confirmation.")
        elif confirmation.get("is_verifiable") is True and not confirmation.get("verification_strategy"):
            findings.append("planning_confirmation.verification_strategy is empty for a verifiable plan.")
        return findings

    @staticmethod
    def direct_validation_entrypoint_path(command: Any) -> str:
        """Return a direct local script entrypoint, without parsing task content."""
        value = command.get("cmd") if isinstance(command, dict) else command
        if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
            return ""
        parts = list(value)
        executable_text = parts[0]
        executable = Path(executable_text).name.lower()
        if executable_text.startswith("./"):
            return _normalize_workspace_path_text(executable_text)

        script_arg = ""
        if executable == "python" or executable.startswith("python3"):
            index = 1
            while index < len(parts):
                arg = parts[index]
                if arg in {"-c", "-m"} or arg == "-":
                    return ""
                if arg in {"-W", "-X"}:
                    index += 2
                    continue
                if arg.startswith("-"):
                    index += 1
                    continue
                script_arg = arg
                break
        elif executable in {"bash", "dash", "sh", "zsh"}:
            for arg in parts[1:]:
                if arg.startswith("-"):
                    if "c" in arg[1:]:
                        return ""
                    continue
                script_arg = arg
                break
        elif executable in {"node", "nodejs", "perl", "php", "ruby"}:
            inline_options = {"-e", "--eval", "-p", "--print", "-r"}
            for arg in parts[1:]:
                if arg in inline_options or any(arg.startswith(option + "=") for option in inline_options):
                    return ""
                if arg.startswith("-"):
                    continue
                script_arg = arg
                break
        if not script_arg:
            return ""
        candidate = Path(script_arg)
        if candidate.is_absolute() or ".." in candidate.parts:
            return ""
        return _normalize_workspace_path_text(script_arg)

    def validation_command_protocol_findings(self, step: dict[str, Any]) -> list[str]:
        """Validate command transport and statically parseable inline programs."""
        step_id = str(step.get("id") or "step")
        commands = step.get("validation_commands") or []
        if not isinstance(commands, list):
            return [f"{step_id} validation_commands must be a list."]
        findings: list[str] = []
        for index, command in enumerate(commands):
            label = f"{step_id} validation command {index}"
            parts: list[str] | None = None
            if isinstance(command, dict):
                command_parts = command.get("cmd")
                if not isinstance(command_parts, list) or not command_parts:
                    findings.append(f"{label} must contain a non-empty list-valued cmd.")
                elif not all(isinstance(part, str) and part for part in command_parts):
                    findings.append(f"{label} cmd must contain only non-empty strings.")
                else:
                    parts = list(command_parts)
                for field in ("timeout_seconds", "expected_returncode"):
                    if field in command and (
                        isinstance(command[field], bool) or not isinstance(command[field], int)
                    ):
                        findings.append(f"{label} has a non-integer {field} value.")
                for field in ("validation", "final_state"):
                    if field in command and not isinstance(command[field], bool):
                        findings.append(f"{label} has a non-boolean {field} value.")
            elif not isinstance(command, list) or not command:
                findings.append(f"{label} must be a non-empty argv list or command object.")
            elif not all(isinstance(part, str) and part for part in command):
                findings.append(f"{label} must contain only non-empty strings.")
            else:
                parts = list(command)
            if parts is None:
                continue
            if parts[0] in {"|", "||", "&&", ";", "<", ">", ">>", "2>", "2>>", "&>"}:
                findings.append(
                    f"{label} starts with shell operator {parts[0]!r}; shell syntax must be inside an explicit "
                    "shell command."
                )
            inline_error = self.agent.command_checks.inline_python_static_syntax_error(parts)
            if inline_error:
                findings.append(f"{label} contains invalid inline Python: {inline_error}.")
            shell_error = self.agent.command_checks.shell_static_syntax_error(parts)
            if shell_error:
                findings.append(f"{label} contains invalid shell syntax: {shell_error}.")
            for target in self.agent.command_checks.inline_python_project_mutation_targets(parts):
                findings.append(
                    f"{label} appears to write or mutate project path {target}; validation must inspect the "
                    "implementation result rather than recreate it."
                )
        return findings
