from __future__ import annotations

import json
import secrets
from typing import Any, Callable

from .bounds import attempt_numbers, reached
from .command_checks import CommandChecks
from .completion import Completion
from .config import AgentConfig
from .context import Context
from .contracts import ResponseContracts
from .conversation import Conversation
from .decisions import Decisions
from .discovery import Discovery
from .environment import Environment
from .evidence import Evidence
from .git_tools import ensure_git_repo
from .implementation import Implementation
from .llm import OpenAICompatClient
from .model_turns import ModelTurns
from .planning import Planning
from .prompts import (
    EVIDENCE_TRUST_GUIDANCE,
)
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
    SHARED_SYSTEM_CONTEXT_MARKER,
)
from .response_repair import ResponseRepair
from .runbook import Runbook
from .step_review import StepReview
from .tool_review import ToolReview
from .validation import Validation


class FeedbackLoopAgent:
    """Orchestrates phased implementation and review over one durable transcript.

    The implementation and feedback clients may point at the same local model or
    two different OpenAI-compatible endpoints. The orchestration layer owns the
    phase boundaries, file writes, validation commands, retry limits, and the
    transcript discipline that keeps long sessions coherent.
    """

    def __init__(
        self,
        config: AgentConfig,
        *,
        implementation_client: Any | None = None,
        feedback_client: Any | None = None,
        host_session: bool = False,
        approve_action: Callable[[str, dict[str, Any]], None] | None = None,
    ):
        if host_session and config.runtime.docker_isolation:
            raise ValueError("Host commands require a separate local session")
        self.host_session = host_session
        self.approve_action = approve_action if host_session else None
        self.config = config
        self.workspace = config.runtime.workspace
        state = self.workspace / ".agent_state"
        if state.is_symlink():
            raise ValueError("Workflow state cannot be a symlink")
        # Each invocation has its own audit trail. A follow-up gets only the
        # history selected by the controller, never project-supplied JSONL.
        prefix = "host-" if host_session else "run-"
        self.state_dir = state / (prefix + secrets.token_hex(12))
        if self.state_dir.is_symlink() or self.state_dir.exists():
            raise ValueError("Task transcript directory is already in use")
        # Benchmark readers use the latest non-host summary at a stable path.
        self.summary_path = (self.state_dir if host_session else state) / "summary.json"
        self.conversation = Conversation(
            self.state_dir / "conversation.jsonl",
            full_path=self.state_dir / "conversation.full.jsonl",
            echo=config.runtime.print_transcript,
            echo_limit_chars=config.runtime.live_turn_max_chars,
            color=config.runtime.color_transcript,
        )
        self.impl_client = implementation_client or OpenAICompatClient(config.implementation_model)
        self.feedback_client = feedback_client or OpenAICompatClient(config.feedback_model or config.implementation_model)
        self.requirements: dict[str, Any] = {}
        self.problem_analysis: dict[str, Any] = {}
        self.plan_steps: list[dict[str, Any]] = []
        self.plan_notes: list[str] = []
        self.active_repair_findings: list[str] = []
        self.last_requirements_review: dict[str, Any] = {}
        self.approach_history: list[dict[str, Any]] = []
        self.web_research_result: dict[str, Any] = {
            "status": "not_run",
            "requested": False,
            "targets": [],
        }
        self.initial_project_paths: set[str] = set()
        self.initial_project_paths_truncated = False
        self.git_baseline_ref = ""
        self._initialized = False

        self.runbook = Runbook(self)
        self.model_turns = ModelTurns(self)
        self.response_repair = ResponseRepair(self)
        self.contracts = ResponseContracts()
        self.discovery = Discovery(self)
        self.planning = Planning(self)
        self.implementation = Implementation(self)
        self.step_review = StepReview(self)
        self.completion = Completion(self)
        self.context = Context(self)
        self.command_checks = CommandChecks(self)
        self.environment = Environment(self)
        self.tool_review = ToolReview(self)
        self.validation = Validation(self)
        self.evidence = Evidence(self)
        self.decisions = Decisions(self)

    def initialize(self) -> None:
        if self._initialized:
            return
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.runbook.capture_initial_project_paths()
        self.state_dir.mkdir(parents=True, exist_ok=False)
        self.runbook.ensure_plan()
        if self.config.git_policy.enabled:
            git_setup = ensure_git_repo(
                self.workspace,
                user_name=self.config.git_policy.commit_user_name,
                user_email=self.config.git_policy.commit_user_email,
                ignored_paths=self.runbook.harness_doc_names(),
            )
            failed = [
                result for result in git_setup.get("results", [])
                if result.get("returncode") != 0
            ]
            if failed:
                details = "; ".join(
                    str(result.get("stderr") or result.get("stdout") or result.get("command"))
                    for result in failed
                )
                raise RuntimeError(f"Git workspace initialization failed: {details}")
        self.conversation.append(
            "system",
            (
                SHARED_SYSTEM_CONTEXT_MARKER
                + "\nYou are the active problem-solving participant in a general-purpose implementation "
                "and review workflow. Follow the newest request addressed to your role. Other role-specific "
                "requests are historical audit context, not current instructions. Use this priority order: "
                "the original user request and safety boundaries; the current phase question and output "
                "contract; accepted runbook state; current artifacts and tool evidence; then earlier claims. "
                "Treat model summaries as claims and verify them against available evidence. The configured "
                "models choose analyses, plans, repairs, and alternatives; the harness only manages state, "
                "tools, evidence, and bounded iteration. "
                f"The harness maintains {self.config.runtime.plan_file} and "
                f"{self.config.runtime.requirements_file}; read them as workflow memory, not project deliverables. "
                "Use plan_note only when the response schema includes it. "
                + (
                    "Host commands run as the local user. Only access resources authorized by the "
                    "request. The files field remains workspace-relative. "
                    if self.host_session else "Keep all work inside the project workspace. "
                )
                + "If a Git repository is present, only read-only Git commands are allowed. "
                + ("The harness manages commits for accepted steps. "
                   if self.config.git_policy.enabled and self.config.git_policy.commit_completed_steps
                   else "Automatic step commits are off. ")
                + f"Harness-owned state files are {self.config.runtime.plan_file}, "
                f"{self.config.runtime.requirements_file}, and {self.config.runtime.research_file}; "
                "they are control-plane files, not proof of user deliverables. Implementation payloads must "
                "also leave .agent_state and .git untouched. "
                + EVIDENCE_TRUST_GUIDANCE.replace("\n", " ")
                + self.environment.execution_environment_guidance().replace("\n", " ")
            ),
        )
        self.conversation.append(
            "user",
            f"PROJECT DESIGN: {self.config.project_design.title}\n\n{self.config.project_design.prompt}",
        )
        self._initialized = True

    def run(self) -> dict:
        self.initialize()
        research_result = self.discovery.web_research_phase()
        git_baseline: dict[str, Any] = {"committed": False, "reason": "No implementation baseline was created."}
        analysis_result: dict[str, Any] = {}
        req_result: dict[str, Any] = {}
        plan_result: dict[str, Any] = {}
        step_results: list[dict[str, Any]] = []
        final_review: dict[str, Any] = {}
        approach_review: dict[str, Any] = {}
        partial_report = ""
        retry_context = ""
        baseline_attempted = False
        approach_limit = self.config.loop.max_approach_reattempts
        for approach_attempt in attempt_numbers(approach_limit):
            self.runbook.append_plan_note(f"[approach {approach_attempt}] starting analysis and planning pass.")
            analysis_result = self.discovery.analysis_phase(extra_context=retry_context, approach_attempt=approach_attempt)
            phase_blocker = self._blocking_phase_step("analysis", analysis_result)
            if phase_blocker is None:
                req_result = self.planning.requirements_refinement_phase(extra_context=retry_context)
                phase_blocker = self._blocking_phase_step("requirements", req_result)
            else:
                req_result = {}
            if phase_blocker is None:
                plan_result = self.planning.plan_validation_phase(
                    inherited_rework=approach_attempt > 1,
                )
                phase_blocker = self._blocking_phase_step("plan", plan_result)
            else:
                plan_result = {}
            if phase_blocker is None and not baseline_attempted:
                git_baseline = self.runbook.git_baseline_commit()
                baseline_attempted = True
            step_results = []
            if phase_blocker is not None:
                step_results = [phase_blocker]
                blocker_status = str(phase_blocker.get("status") or "cannot_resolve")
                final_review = {
                    "status": blocker_status,
                    "summary": phase_blocker.get("last_review_summary", "A critical pre-implementation phase failed."),
                    "iterations": [],
                    "resolution": phase_blocker.get("resolution", {}),
                }
            else:
                while True:
                    step = self.planning.next_pending_step()
                    if step is None:
                        break
                    dependency_blocker = self.planning.dependency_blocker_for_step(step)
                    if dependency_blocker is not None:
                        step_results.append(self.planning.blocked_dependency_step_result(step, dependency_blocker))
                    else:
                        step_results.append(self.implementation.implementation_loop_for_step(
                            step,
                            inherited_rework=approach_attempt > 1,
                        ))
                    self.runbook.write_plan_doc()
                    latest_step_status = str(step_results[-1].get("status") or "")
                    if latest_step_status == HARNESS_PROTOCOL_ERROR_STATUS or (
                        latest_step_status == "cannot_resolve"
                        and self.config.resolution_policy.stop_on_cannot_resolve
                    ):
                        break
                protocol_step = next(
                    (
                        item
                        for item in step_results
                        if item.get("status") == HARNESS_PROTOCOL_ERROR_STATUS
                    ),
                    None,
                )
                if protocol_step is not None:
                    protocol_resolution = protocol_step.get("resolution") or {}
                    final_review = {
                        "status": HARNESS_PROTOCOL_ERROR_STATUS,
                        "summary": protocol_resolution.get(
                            "note",
                            "A step review produced no validated protocol decision.",
                        ),
                        "iterations": [],
                        "resolution": protocol_resolution,
                    }
                else:
                    final_review = self.completion.final_review_phase(step_results)
            protocol_blocker = None
            if phase_blocker is not None and phase_blocker.get("status") == HARNESS_PROTOCOL_ERROR_STATUS:
                protocol_blocker = phase_blocker
            if protocol_blocker is None:
                protocol_blocker = next(
                    (
                        item
                        for item in step_results
                        if item.get("status") == HARNESS_PROTOCOL_ERROR_STATUS
                    ),
                    None,
                )
            if protocol_blocker is None and self.decisions.status(final_review) == HARNESS_PROTOCOL_ERROR_STATUS:
                protocol_blocker = final_review
            if protocol_blocker is not None:
                protocol_resolution = (
                    protocol_blocker.get("resolution")
                    if isinstance(protocol_blocker.get("resolution"), dict)
                    else {}
                )
                protocol_summary = str(
                    protocol_resolution.get("note")
                    or protocol_blocker.get("last_review_summary")
                    or protocol_blocker.get("summary")
                    or "Protocol validation failed."
                )
                approach_review = {
                    "status": HARNESS_PROTOCOL_ERROR_STATUS,
                    "needs_rework": False,
                    "decision": "stop_unresolved",
                    "summary": (
                        "A workflow review produced no validated protocol decision. "
                        "The harness stopped without treating that transport failure as a task verdict."
                    ),
                    "evidence_reviewed": [],
                    "runbook_updates": [protocol_summary],
                    "required_changes": [],
                    "status_provenance": "harness_protocol_validation",
                }
                self.model_turns.record_effective_review_if_needed(
                    "APPROACH_REVIEW_PHASE",
                    approach_review,
                    reason="upstream_review_protocol_failure",
                )
                self.conversation.append(
                    "user",
                    "APPROACH_REVIEW_RESULT:\n"
                    + json.dumps(self.completion.compact_approach_review_for_transcript(approach_review), indent=2),
                )
                self.runbook.append_plan_note(
                    f"[approach {approach_attempt}] stopped because validated workflow control state was unavailable."
                )
            else:
                approach_review = self.completion.approach_review_phase(approach_attempt, step_results, final_review)
            final_status = self._final_status(step_results, final_review)
            at_limit = reached(approach_attempt, approach_limit)
            if approach_review.get("decision") == "stop_unresolved":
                if approach_review.get("status") == HARNESS_PROTOCOL_ERROR_STATUS:
                    # An invalid review cannot certify an otherwise successful run.
                    if final_status == "resolved":
                        final_status = HARNESS_PROTOCOL_ERROR_STATUS
                else:
                    if final_status == "resolved":
                        final_status = "partial"
                    partial_report = self.completion.partial_report(
                        step_results, final_review, approach_review, at_limit=at_limit,
                    )
                    self.runbook.append_plan_note(partial_report)
            self.approach_history.append({
                "approach_attempt": approach_attempt,
                "analysis": analysis_result,
                "requirements_refinement": req_result,
                "plan_validation": plan_result,
                "steps": self.context.compact_step_results_for_prompt(step_results),
                "final_review_status": final_review.get("status"),
                "final_status": final_status,
                "approach_review": approach_review,
            })
            if at_limit or not self.completion.approach_review_requests_retry(approach_review):
                break
            retry_context = json.dumps(self.completion.compact_approach_review_for_retry(approach_review), ensure_ascii=False)
            self.runbook.append_plan_note(
                f"[approach {approach_attempt}] reviewer requested another approach: {approach_review.get('summary', '')}"
            )
        git_finalize = self.runbook.git_finalize_policy()
        active_transcript_md = self.state_dir / "conversation.md"
        full_transcript_md = self.state_dir / "conversation.full.md"
        self.conversation.write_markdown(active_transcript_md)
        self.conversation.write_markdown(full_transcript_md, full=True)
        summary = {
            "workspace": str(self.workspace),
            "model_reasoning_policy": self._model_reasoning_policy_summary(),
            "transcript_jsonl": str(self.conversation.full_path.relative_to(self.workspace)),
            "transcript_markdown": str(full_transcript_md.relative_to(self.workspace)),
            "active_transcript_jsonl": str(self.conversation.path.relative_to(self.workspace)),
            "active_transcript_markdown": str(active_transcript_md.relative_to(self.workspace)),
            "web_research": research_result,
            "problem_analysis": analysis_result,
            "requirements_refinement": req_result,
            "plan_validation": plan_result,
            "git": {
                "enabled": self.config.git_policy.enabled,
                "baseline": git_baseline,
                "baseline_ref": self.git_baseline_ref,
                "finalize": git_finalize,
            },
            "steps": step_results,
            "final_review": final_review,
            "approach_review": approach_review,
            "approach_history": self.approach_history,
            "final_status": final_status,
        }
        if partial_report:
            summary["partial_report"] = partial_report
        pending = self.state_dir / "summary.tmp"
        pending.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        pending.replace(self.summary_path)
        return summary

    def _model_reasoning_policy_summary(self) -> dict[str, Any]:
        feedback_cfg = self.config.feedback_model or self.config.implementation_model
        return {
            "implementation": {
                "model": self.config.implementation_model.name,
                "normal_budget_tokens": self.config.implementation_model.reasoning_budget_tokens,
                "critical_budget_tokens": self.config.implementation_model.critical_reasoning_budget_tokens,
            },
            "feedback": {
                "model": feedback_cfg.name,
                "normal_budget_tokens": feedback_cfg.reasoning_budget_tokens,
                "critical_budget_tokens": feedback_cfg.critical_reasoning_budget_tokens,
            },
            "critical_request_label_suffix": "/critical",
        }

    def _blocking_phase_step(self, phase: str, result: dict[str, Any]) -> dict[str, Any] | None:
        """Represent a failed critical gate as a non-implementation step result.

        Analysis, requirements, and plan validation are gates. If any of them
        exhausts retries or otherwise fails, the harness should report that
        failure instead of drifting into implementation with stale or invalid
        control state.
        """
        status = self.decisions.status(result)
        if status in {"resolved", "resolved_with_compromise"}:
            return None
        if phase == "requirements" and self._requirements_validation_only_skip_can_continue(result):
            self.runbook.append_plan_note(
                "[requirements] continuing after validation-command-only retry exhaustion; "
                "plan validation must repair or replace the recorded validation commands before implementation."
            )
            return None
        resolution = result.get("resolution") if isinstance(result.get("resolution"), dict) else {}
        summary = (
            str(resolution.get("note") or "")
            or str((result.get("iterations") or [{}])[-1].get("review", {}).get("summary") or "")
            or f"{phase} phase did not resolve."
        )
        blocker_status = (
            HARNESS_PROTOCOL_ERROR_STATUS
            if status == HARNESS_PROTOCOL_ERROR_STATUS
            else "cannot_resolve"
        )
        return {
            "step_id": f"{phase}_phase",
            "status": blocker_status,
            "attempts": [],
            "phase_result": result,
            "last_review_summary": summary,
            "resolution": {
                "status": blocker_status,
                "note": summary,
                "provenance": (
                    str(resolution.get("provenance") or "harness_protocol_validation")
                    if blocker_status == HARNESS_PROTOCOL_ERROR_STATUS
                    else str(resolution.get("provenance") or "bounded_workflow_resolution")
                ),
            },
        }

    def _requirements_validation_only_skip_can_continue(self, result: dict[str, Any]) -> bool:
        """Let plan validation handle exhausted requirements validation-command repairs.

        Requirements refinement can otherwise spend all attempts repairing only
        reviewer-owned command syntax and then restart the whole approach, even
        though the user-facing requirements are clear. Continue only when
        harness-recorded provenance says every finding came from deterministic
        validation-command checks.
        """
        if self.decisions.status(result) != "skipped_with_note":
            return False
        iterations = result.get("iterations")
        if not isinstance(iterations, list) or not iterations:
            return False
        last_review = iterations[-1].get("review") if isinstance(iterations[-1], dict) else None
        if not isinstance(last_review, dict):
            return False
        return last_review.get("_harness_finding_scope") == "validation_commands"

    def _final_status(self, step_results: list[dict[str, Any]], final_review: dict[str, Any] | None = None) -> str:
        effective_results = [
            item for item in step_results
            if str(item.get("status")) not in {"superseded", "rescheduled"}
        ]
        final_status = self.decisions.status(final_review or {})
        if final_status == HARNESS_PROTOCOL_ERROR_STATUS:
            return HARNESS_PROTOCOL_ERROR_STATUS
        if not effective_results:
            return "no_steps"
        statuses = {item["status"] for item in effective_results}
        if HARNESS_PROTOCOL_ERROR_STATUS in statuses:
            return HARNESS_PROTOCOL_ERROR_STATUS
        if statuses == {"resolved"} and final_status in {"resolved", "resolved_with_compromise", "skipped_with_note"}:
            iterations = (final_review or {}).get("iterations") or []
            last_review = iterations[-1].get("review", {}) if iterations else {}
            if not last_review.get("deterministic_evidence_findings"):
                return "resolved"
        if statuses.issubset({"resolved", "skipped_with_note"}) and final_status in {"resolved", "resolved_with_compromise"}:
            iterations = (final_review or {}).get("iterations") or []
            last_review = iterations[-1].get("review", {}) if iterations else {}
            if not last_review.get("deterministic_evidence_findings"):
                return "resolved"
        if "cannot_resolve" in statuses:
            return "cannot_resolve"
        if "skipped_with_note" in statuses:
            return "resolved_with_skips"
        return "partial"
