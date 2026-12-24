from __future__ import annotations

import json
from typing import Any

from . import skills
from .bounds import attempt_numbers
from .component import WorkflowComponent
from .prompts import (
    ANALYSIS_CONTRACT,
    ANALYSIS_INSTRUCTION,
    ANALYSIS_REVIEW_CONTRACT,
    ANTI_TUNNEL_VISION_GUIDANCE,
    EVIDENCE_TRUST_GUIDANCE,
    REASSESSMENT_CONTRACT,
    RESEARCH_DECISION_CONTRACT,
    REVIEW_PAYLOAD_DECISION_GATE,
    SELF_CHECK_GUIDANCE,
    _review_payload_text,
    _review_prompt_guidance,
    analysis_contract,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
    review_directive_text,
)
from .web_research import (
    compact_research_for_prompt,
    extract_urls,
    research_to_markdown,
    run_web_research,
)


class Discovery(WorkflowComponent):
    """Research and compare approaches before committing to a plan."""

    def research_decision(self) -> dict[str, Any]:
        """Ask the model whether and how the evidence tool should research."""
        supplied_urls = extract_urls(self.agent.config.project_design.prompt)
        prompt = {
            "phase": "RESEARCH_DECISION_PHASE",
            "original_request": self.agent.context.original_request_for_prompt(8000),
            "workspace_source_snapshot": self.agent.context.initial_workspace_context_for_prompt(),
            "source_urls_present_in_request": supplied_urls,
            "fetch_limits": {
                "max_pages": self.agent.config.web_research.max_pages,
                "max_search_results": self.agent.config.web_research.max_search_results,
            },
            "expected_json": {
                "decision": "skip",
                "rationale": "decision reason",
                "queries": ["focused query"],
                "urls": ["http or https URL"],
            },
        }
        raw = self.agent.model_turns.implementation_chat(
            "RESEARCH_DECISION_PHASE\n"
            "Decide whether bounded external evidence is needed before problem analysis. Use the original request "
            "and workspace snapshot; do not infer from a fixed task category. If research is needed, choose the "
            "queries or supplied URLs yourself.\n"
            f"{SELF_CHECK_GUIDANCE}\n"
            + json.dumps(prompt, ensure_ascii=False)
            + "\n\n"
            + RESEARCH_DECISION_CONTRACT,
            max_tokens=self.agent.model_turns.structured_control_tokens(1536),
        )
        decision = self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="RESEARCH_DECISION_PHASE",
            contract=RESEARCH_DECISION_CONTRACT,
        )
        normalized = self.normalize_research_decision(decision, supplied_urls)
        if normalized["decision"] == "research":
            if not normalized["queries"] and not normalized["urls"]:
                repair_raw = self.agent.model_turns.implementation_chat(
                    "RESEARCH_DECISION_INPUT_REPAIR\n"
                    "Your response selected external research but supplied no query or URL. The question is still "
                    "whether external evidence is needed before analysis. Return the same research-decision JSON "
                    "again, with at least one focused query or valid URL when decision=research; otherwise choose skip.\n\n"
                    + RESEARCH_DECISION_CONTRACT,
                    max_tokens=self.agent.model_turns.structured_control_tokens(1536, critical_reasoning=True),
                    critical_reasoning=True,
                )
                repaired = self.agent.response_repair.extract_json_or_retry(
                    repair_raw,
                    phase="RESEARCH_DECISION_PHASE",
                    contract=RESEARCH_DECISION_CONTRACT,
                    critical_reasoning=True,
                )
                normalized = self.normalize_research_decision(repaired, supplied_urls)
        return normalized

    @staticmethod
    def normalize_research_decision(
        decision: dict[str, Any],
        supplied_urls: list[str],
    ) -> dict[str, Any]:
        normalized = {
            "decision": str(decision["decision"]),
            "rationale": str(decision["rationale"]),
            "queries": [str(value).strip() for value in decision["queries"] if str(value).strip()],
            "urls": [str(value).strip() for value in decision["urls"] if str(value).strip()],
        }
        if normalized["decision"] == "research":
            for url in supplied_urls:
                if url not in normalized["urls"]:
                    normalized["urls"].append(url)
        return normalized

    def web_research_phase(self) -> dict[str, Any]:
        """Use a model decision to fetch bounded external source evidence."""
        if not self.agent.config.mcp_tools.web_scraping:
            result = {
                "status": "skipped",
                "requested": False,
                "reason": "mcp_tools.web_scraping is disabled.",
                "targets": [],
            }
        elif not self.agent.config.web_research.enabled:
            result = {
                "status": "skipped",
                "requested": False,
                "reason": "web_research.enabled is false.",
                "targets": [],
            }
        else:
            try:
                decision = self.research_decision()
            except Exception as exc:
                result = {
                    "status": "failed",
                    "requested": False,
                    "reason": (
                        "The model could not return a valid research decision after protocol repair; "
                        "analysis will continue with workspace evidence and this recorded source gap."
                    ),
                    "protocol_error": str(exc),
                    "targets": [],
                }
            else:
                result = run_web_research(decision, self.agent.config.web_research)
                result["decision"] = decision
        self.agent.web_research_result = result
        self.agent.runbook.research_path().write_text(research_to_markdown(result), encoding="utf-8")
        self.agent.conversation.append("user", "WEB_RESEARCH_TOOL_RESULT:\n" + json.dumps(result, indent=2))
        if result.get("requested"):
            self.agent.runbook.append_plan_note(
                f"[research] {result.get('status')}: web research evidence written to {self.agent.config.runtime.research_file}"
            )
        return result

    def _analyse(self, prompt: str, critical_reasoning: bool, *, index: str = "") -> dict[str, Any]:
        raw = self.agent.model_turns.implementation_chat(
            prompt + ANALYSIS_CONTRACT,
            skill_offer=(index, prompt + analysis_contract(index)) if index else None,
            use_skill=True,
            max_tokens=self.agent.model_turns.structured_control_tokens(
                critical_reasoning=critical_reasoning,
            ),
            critical_reasoning=critical_reasoning,
        )
        try:
            return self.agent.response_repair.extract_json_or_retry(
                raw,
                phase="PROBLEM_ANALYSIS_PHASE",
                contract=ANALYSIS_CONTRACT,
                critical_reasoning=critical_reasoning,
            )
        except Exception as exc:
            return {
                "problem_restatement": "Problem analysis failed to return parseable JSON.",
                "domain_and_constraints": [f"Analysis parse failure recorded: {exc}"],
                "initial_source_check": {"sources_checked": [], "source_gaps": ["analysis parse failure"], "freshness_risks": []},
                "possible_solution_paths": [],
                "recommended_path": {"path_id": "", "rationale": "", "fallback_trigger": ""},
                "remaining_unknowns": ["No valid analysis yet."],
                "parse_error": str(exc),
            }

    def _reassess(
        self, draft: dict[str, Any], key: str, critical_reasoning: bool,
    ) -> dict[str, Any]:
        turns = self.agent.model_turns
        prompt = (
            "PROBLEM_ANALYSIS_REASSESSMENT\n"
            "Reassess the original request against the evidence. Keep its scope and constraints.\n"
            + REASSESSMENT_CONTRACT
        )
        tokens = turns.structured_control_tokens(critical_reasoning=critical_reasoning)
        if not turns.activate_skill(key, prompt, tokens):
            return draft
        raw = turns.implementation_chat(
            prompt, use_skill=True, max_tokens=tokens, critical_reasoning=critical_reasoning,
        )
        try:
            paths = self.agent.response_repair.extract_json_or_retry(
                raw, phase="PROBLEM_ANALYSIS_REASSESSMENT", contract=REASSESSMENT_CONTRACT,
                critical_reasoning=critical_reasoning,
            )
        except ValueError:
            self.agent.conversation.append(
                "user", "HARNESS: Reassessment was malformed. The original analysis still needs review."
            )
            return draft
        # A reference may inform the method, never rewrite the task or its sources.
        return {**draft, **paths}

    def analysis_phase(self, *, extra_context: str | None = None, approach_attempt: int = 1) -> dict[str, Any]:
        """Analyze the problem before requirements and planning.

        The harness asks the model to compare approaches and identify source
        gaps, but it does not decide the solution. A reviewer pass pushes back
        on shallow or single-path analysis before planning can begin.
        """
        iterations: list[dict[str, Any]] = []
        latest: dict[str, Any] = {}
        review: dict[str, Any] = {}
        for index in attempt_numbers(self.agent.config.phases.analysis.max_iterations):
            critical_reasoning = self.agent.model_turns.critical_reasoning_for_iteration(
                index,
                inherited_rework=approach_attempt > 1,
            )
            workspace_context = self.agent.context.initial_workspace_context_for_prompt()
            prompt = (
                f"PROBLEM_ANALYSIS_PHASE approach_attempt={approach_attempt} iteration={index}\n"
                f"{ANALYSIS_INSTRUCTION}"
                f"{SELF_CHECK_GUIDANCE}\n"
                f"{ANTI_TUNNEL_VISION_GUIDANCE}\n"
                f"{EVIDENCE_TRUST_GUIDANCE}\n"
                f"Later capabilities: {json.dumps(self.agent.environment.execution_environment_payload())}\n"
                f"{self.agent.runbook.harness_state_file_guidance()}\n"
                f"Workspace source snapshot: {json.dumps(workspace_context, ensure_ascii=False)}\n"
                f"Web research evidence: {compact_research_for_prompt(self.agent.web_research_result)}\n"
                f"Prior approach history: {self.agent.context.approach_history_summary_for_prompt()}\n"
                f"Extra context from prior approach review: {extra_context or 'none'}\n\n"
            )
            turns = self.agent.model_turns
            allowed = self.agent.config.skills
            offer = skills.index(allowed) if index == approach_attempt == 1 and not turns.offered_index else ""
            latest = self._analyse(prompt, critical_reasoning, index=offer)
            requested = latest.pop("skill", None)
            if offer and turns.offered_index and requested is not None:
                key = skills.select(requested, allowed)
                if key:
                    latest = self._reassess(latest, key, critical_reasoning)
                else:
                    self.agent.conversation.append_full_audit(skills.AUDIT_MARKER + "invalid selection ignored")
            self.agent.problem_analysis = latest
            review = self.analysis_review(
                index,
                latest,
                critical_reasoning=critical_reasoning,
            )
            iterations.append({"iteration": index, "analysis": latest, "review": review})
            review_status = self.agent.decisions.status(review)
            if review_status == HARNESS_PROTOCOL_ERROR_STATUS:
                resolution = self.agent.decisions.protocol_error_resolution("analysis review", review)
                self.agent.runbook.append_plan_note(f"[analysis] {resolution['note']}")
                return {
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "iterations": iterations,
                    "resolution": resolution,
                }
            if review_status in {"resolved", "cannot_resolve"}:
                self.agent.runbook.append_plan_note(
                    f"[analysis] {review_status} after iteration {index}: {review.get('summary', '')}"
                )
                return {"status": review_status, "iterations": iterations}
            self.agent.conversation.append(
                "user",
                review_directive_text(
                    "ANALYSIS_REWORK_DIRECTIVE",
                    "Revise the problem analysis using this review. Preserve the active request's scope and "
                    "viable alternatives; do not overfit the next approach to one failed attempt.",
                    self.agent.context.compact_review_for_transcript(review),
                ),
            )
        fallback = self.agent.decisions.fallback_resolution("analysis", review)
        return {"status": fallback["status"], "iterations": iterations, "resolution": fallback}

    def analysis_review(
        self,
        index: int,
        analysis: dict[str, Any],
        *,
        critical_reasoning: bool = False,
    ) -> dict[str, Any]:
        prompt = {
            "phase": "PROBLEM_ANALYSIS_REVIEW_PHASE",
            "iteration": index,
            "project_design": self.agent.context.original_request_for_prompt(),
            "analysis": analysis,
            "workspace_source_snapshot": self.agent.context.initial_workspace_context_for_prompt(),
            "web_research_evidence": self.agent.web_research_result,
            "prior_approach_history": self.agent.context.approach_history_summary_for_prompt(),
            "checks": [
                "the request is restated before planning",
                "available workspace, research, or source context is acknowledged",
                "claims attributed to supplied workspace sources agree with the supplied bounded source content",
                "uncertainties and impossible constraints are preserved",
                "multiple candidate paths are compared, or the nearest rejected alternative is explained",
                "a recommended first path and fallback trigger are named",
                "domain reasoning supports planning without claiming a finished deliverable",
            ],
            "expected_json": {
                "status": "resolved",
                "summary": "review summary",
                "required_changes": [],
            },
        }
        raw = self.agent.model_turns.feedback_chat(
            "PROBLEM_ANALYSIS_REVIEW_PHASE\n"
            "Review the pre-plan problem analysis. Push back if it skips source/context checks, "
            "fails to compare a material alternative, or claims implementation/completion before grounded "
            "requirements and planning. Necessary domain reasoning is valid analysis, not a defect. An accurate "
            "path citation plus a fact supported by the supplied source snapshot is grounded evidence here; do "
            "not require verbatim quotations or commands that belong to later execution. Set status "
            "to exactly resolved, needs_rework, or cannot_resolve.\n"
            f"{_review_prompt_guidance()}\n"
            + _review_payload_text(prompt, REVIEW_PAYLOAD_DECISION_GATE),
            critical_reasoning=critical_reasoning,
        )
        review = self.agent.decisions.normalize_review(self.agent.response_repair.extract_json_or_retry(
            raw,
            phase="PROBLEM_ANALYSIS_REVIEW_PHASE",
            contract=ANALYSIS_REVIEW_CONTRACT,
            feedback=True,
            critical_reasoning=critical_reasoning,
        ))
        deterministic = self.analysis_structural_findings(analysis)
        if deterministic:
            existing = [str(item) for item in review.get("required_changes", [])]
            review["required_changes"] = existing + [item for item in deterministic if item not in existing]
            if self.agent.decisions.status(review) == "resolved":
                review["status"] = "needs_rework"
                review["needs_rework"] = True
                review["summary"] = "Deterministic analysis checks found missing pre-plan coverage."
            self.agent.model_turns.record_effective_review_if_needed(
                "PROBLEM_ANALYSIS_REVIEW_PHASE",
                review,
                reason="deterministic_analysis_findings",
            )
        return review

    def analysis_structural_findings(self, analysis: dict[str, Any]) -> list[str]:
        findings: list[str] = []
        if not str(analysis.get("problem_restatement") or "").strip():
            findings.append("Analysis is missing a problem_restatement.")
        paths = analysis.get("possible_solution_paths") or []
        if not isinstance(paths, list) or len(paths) < 2:
            findings.append("Analysis must compare at least two possible solution paths before planning.")
        recommended = analysis.get("recommended_path")
        if not isinstance(recommended, dict) or not recommended.get("path_id"):
            findings.append("Analysis is missing a recommended_path.path_id.")
        return findings
