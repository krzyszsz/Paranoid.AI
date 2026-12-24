from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from .protocol import (
    PHASE_DECISION_VALUES,
    PHASE_STATUS_VALUES,
    REVIEW_STATUSES,
    WORKFLOW_REVIEW_PHASES,
)


class ResponseContracts:
    """Pure validation of phase payloads, independent of model and workspace."""

    @staticmethod
    def normalize_phase_protocol(payload: dict[str, Any], *, phase: str) -> dict[str, Any]:
        """Normalize model protocol fields without interpreting task semantics.

        Local models sometimes provide every per-command safety decision but
        omit the aggregate tool-verification status. That status is a mechanical
        projection of the command decisions, so deriving it avoids an expensive
        repair turn without inventing evidence or changing the review outcome.
        Harness-only state and provenance fields are removed here so model text
        cannot manufacture trusted control state.
        """
        if not isinstance(payload, dict):
            return payload
        normalized = {
            key: value
            for key, value in payload.items()
            if not str(key).startswith("_harness_")
            and key not in {"protocol_error", "review_protocol_error", "status_provenance"}
        }
        if phase in WORKFLOW_REVIEW_PHASES:
            # `needs_rework` is a mechanical projection of status and is not
            # model-owned control state. Accept legacy emitters without letting
            # the redundant field weaken the exact current response schema.
            normalized.pop("needs_rework", None)
        if phase == "PLAN_VALIDATION_LIFECYCLE_PHASE":
            # This phase is decision-based and has no model-owned status field.
            normalized.pop("status", None)
            return normalized
        if phase == "APPROACH_REVIEW_PHASE":
            decision = str(normalized.get("decision") or "").strip()
            status_by_decision = {
                "keep_result": "resolved",
                "retry_with_new_approach": "try_another_approach",
                "stop_unresolved": "cannot_resolve",
            }
            if decision in status_by_decision:
                normalized["status"] = status_by_decision[decision]
            return normalized
        if phase == "TOOL_PROGRESS_REVIEW_PHASE":
            decision = str(normalized.get("decision") or "").strip()
            if decision in PHASE_DECISION_VALUES[phase]:
                normalized["status"] = decision
            return normalized
        if phase != "TOOL_CALL_VERIFICATION_PHASE":
            return normalized
        commands = normalized.get("commands")
        if not isinstance(commands, list) or not commands:
            return normalized
        decisions: list[str] = []
        for item in commands:
            if not isinstance(item, dict):
                continue
            decision = str(item.get("decision") or "").strip()
            decisions.append(decision)
        if len(decisions) == len(commands) and all(
            decision in {"approved", "blocked"} for decision in decisions
        ):
            normalized["status"] = "blocked" if "blocked" in decisions else "approved"
        return normalized

    @staticmethod
    def phase_contract_issue(payload: dict[str, Any], phase: str) -> str:
        if not isinstance(payload, dict):
            return "top-level JSON value is not an object"
        if phase == "RESEARCH_DECISION_PHASE":
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {"decision": str, "rationale": str, "queries": list, "urls": list},
            )
            if issue:
                return issue
            issue = ResponseContracts.enum_contract_issue(payload, "decision", {"research", "skip"})
            if issue:
                return issue
            if not payload["rationale"].strip():
                return "rationale is empty"
            if not all(isinstance(item, str) for item in payload["queries"]):
                return "queries must contain only strings"
            if not all(isinstance(item, str) for item in payload["urls"]):
                return "urls must contain only strings"
            return ""
        if phase == "PROBLEM_ANALYSIS_REASSESSMENT":
            fields = {"possible_solution_paths": list, "recommended_path": dict}
            issue = ResponseContracts.missing_or_mistyped_contract_field(payload, fields)
            if issue:
                return issue
            paths = payload["possible_solution_paths"]
            ids = [path.get("id") for path in paths if isinstance(path, dict)]
            if (
                len(ids) != len(paths) or len(ids) < 2
                or not all(isinstance(item, str) and item.strip() for item in ids)
                or len(set(ids)) != len(ids) or payload["recommended_path"].get("path_id") not in ids
            ):
                return "compare at least two distinct paths and recommend one of their IDs by path_id"
            for path in paths:
                if not isinstance(path.get("description"), str) or not path["description"].strip():
                    return "give each path a description"
                if not isinstance(path.get("risks"), list):
                    return "give each path a list of risks"
            return ResponseContracts.unexpected_contract_fields(payload, fields)
        if phase == "PROBLEM_ANALYSIS_PHASE":
            required = {
                "problem_restatement": str,
                "domain_and_constraints": list,
                "initial_source_check": dict,
                "possible_solution_paths": list,
                "recommended_path": dict,
            }
            issue = ResponseContracts.missing_or_mistyped_contract_field(payload, required)
            if issue:
                return issue
            if not payload["problem_restatement"].strip():
                return "problem_restatement is empty"
            if not all(isinstance(item, str) for item in payload["domain_and_constraints"]):
                return "domain_and_constraints must contain only strings"
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload["initial_source_check"],
                {"sources_checked": list, "source_gaps": list, "freshness_risks": list},
            )
            if issue:
                return f"initial_source_check.{issue}"
            for field in ("sources_checked", "source_gaps", "freshness_risks"):
                if not all(isinstance(item, str) for item in payload["initial_source_check"][field]):
                    return f"initial_source_check.{field} must contain only strings"
            if "remaining_unknowns" in payload and not isinstance(payload["remaining_unknowns"], list):
                return "remaining_unknowns is not list"
            if not all(isinstance(item, str) for item in payload.get("remaining_unknowns", [])):
                return "remaining_unknowns must contain only strings"
            return ""
        if phase == "REQUIREMENTS_REFINEMENT_PHASE":
            required = {
                "project_summary": str,
                "refined_requirements": list,
                "final_state": dict,
                "assumptions": list,
                "open_questions": list,
                "planning_confirmation": dict,
                "plan": list,
            }
            issue = ResponseContracts.missing_or_mistyped_contract_field(payload, required)
            if issue:
                return issue
            issue = ResponseContracts.unexpected_contract_fields(
                payload["final_state"],
                {
                    "required_project_paths",
                    "unrequested_new_paths_policy",
                    "path_policy_basis",
                    "other_constraints",
                },
            )
            if issue:
                return f"final_state {issue}"
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload["final_state"],
                {
                    "required_project_paths": list,
                    "unrequested_new_paths_policy": str,
                    "path_policy_basis": str,
                    "other_constraints": list,
                },
            )
            if issue:
                return f"final_state.{issue}"
            for field in ("required_project_paths", "other_constraints"):
                if not all(
                    isinstance(item, str) and item.strip()
                    for item in payload["final_state"][field]
                ):
                    return f"final_state.{field} must contain only non-empty strings"
            for path in payload["final_state"]["required_project_paths"]:
                parsed = Path(path)
                if parsed.is_absolute() or ".." in parsed.parts:
                    return "final_state.required_project_paths must contain safe relative workspace paths"
            policy = payload["final_state"]["unrequested_new_paths_policy"].strip()
            if policy not in {"allow", "restrict"}:
                return "final_state.unrequested_new_paths_policy must be exactly 'allow' or 'restrict'"
            if not payload["final_state"]["path_policy_basis"].strip():
                return "final_state.path_policy_basis must be non-empty"
            return ResponseContracts.planning_payload_contract_issue(payload)
        if phase == "PLAN_REFINEMENT_PHASE":
            required = {"plan": list, "planning_confirmation": dict}
            issue = ResponseContracts.missing_or_mistyped_contract_field(payload, required)
            if issue:
                return issue
            return ResponseContracts.planning_payload_contract_issue(payload)
        if phase in {"IMPLEMENT_PLAN_STEP_PHASE", "FINAL_PROJECT_CORRECTION_PHASE"}:
            return ResponseContracts.implementation_payload_contract_issue(payload)
        if phase == "TOOL_CALL_VERIFICATION_PHASE":
            issue = ResponseContracts.unexpected_contract_fields(
                payload,
                {"status", "summary", "commands"},
            )
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {"commands": list},
            )
            if issue:
                return issue
            if "summary" in payload and not isinstance(payload["summary"], str):
                return "summary is not str"
            if not payload["commands"]:
                return "commands is empty"
            issue = ResponseContracts.tool_command_decision_contract_issue(payload)
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(payload, {"status": str})
            if issue:
                return issue
            return ResponseContracts.enum_contract_issue(payload, "status", PHASE_STATUS_VALUES[phase])
        if phase == "TOOL_PROGRESS_REVIEW_PHASE":
            issue = ResponseContracts.unexpected_contract_fields(
                payload,
                {"status", "decision", "summary", "evidence", "risks", "next_check_seconds"},
            )
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {
                    "status": str,
                    "decision": str,
                    "summary": str,
                    "evidence": list,
                    "risks": list,
                    "next_check_seconds": int,
                },
            )
            if issue:
                return issue
            if isinstance(payload["next_check_seconds"], bool):
                return "next_check_seconds is not int"
            issue = ResponseContracts.enum_contract_issue(payload, "status", PHASE_STATUS_VALUES[phase])
            if issue:
                return issue
            issue = ResponseContracts.enum_contract_issue(payload, "decision", PHASE_DECISION_VALUES[phase])
            if issue:
                return issue
            if not payload["summary"].strip():
                return "summary is empty"
            return ""
        if phase == "PLAN_VALIDATION_LIFECYCLE_PHASE":
            issue = ResponseContracts.unexpected_contract_fields(
                payload,
                {"decision", "summary", "required_changes"},
            )
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {"decision": str, "summary": str, "required_changes": list},
            )
            if issue:
                return issue
            issue = ResponseContracts.enum_contract_issue(payload, "decision", PHASE_DECISION_VALUES[phase])
            if issue:
                return issue
            if not payload["summary"].strip():
                return "summary is empty"
            if not all(isinstance(item, str) and item.strip() for item in payload["required_changes"]):
                return "required_changes must contain only non-empty strings"
            if payload["decision"] == "valid" and payload["required_changes"]:
                return "required_changes must be empty when decision is valid"
            if payload["decision"] == "needs_plan_change" and not payload["required_changes"]:
                return "required_changes is empty when decision needs_plan_change"
            return ""
        if phase == "APPROACH_REVIEW_PHASE":
            issue = ResponseContracts.unexpected_contract_fields(
                payload,
                {
                    "status",
                    "summary",
                    "decision",
                    "recommended_next_approach",
                    "evidence_reviewed",
                    "runbook_updates",
                    "required_changes",
                    "verification_evidence",
                },
            )
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {"status": str, "summary": str, "decision": str},
            )
            if issue:
                return issue
            issue = ResponseContracts.enum_contract_issue(payload, "status", PHASE_STATUS_VALUES[phase])
            if issue:
                return issue
            issue = ResponseContracts.enum_contract_issue(payload, "decision", PHASE_DECISION_VALUES[phase])
            if issue:
                return issue
            if not payload["summary"].strip():
                return "summary is empty"
            if payload["decision"] == "retry_with_new_approach" and not str(
                payload.get("recommended_next_approach") or ""
            ).strip():
                return "recommended_next_approach is required when retrying"
            return ResponseContracts.approach_review_evidence_contract_issue(payload)
        if phase in WORKFLOW_REVIEW_PHASES:
            issue = ResponseContracts.unexpected_contract_fields(
                payload,
                {
                    "status",
                    "summary",
                    "required_changes",
                    "cross_check_questions",
                    "quality_questions",
                    "verification_evidence",
                    "evidence_reviewed",
                    "runbook_updates",
                    "validation_commands",
                    "compromise_note",
                },
            )
            if issue:
                return issue
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                payload,
                {"status": str, "summary": str, "required_changes": list},
            )
            if issue:
                return issue
            allowed_statuses = PHASE_STATUS_VALUES.get(phase, REVIEW_STATUSES)
            issue = ResponseContracts.enum_contract_issue(payload, "status", allowed_statuses)
            if issue:
                return issue
            for field in (
                "cross_check_questions",
                "quality_questions",
                "verification_evidence",
                "evidence_reviewed",
                "runbook_updates",
            ):
                if field in payload and not isinstance(payload[field], list):
                    return f"{field} is not list"
            if not payload["summary"].strip():
                return "summary is empty"
            status = str(payload.get("status") or "").strip()
            accepting = {"resolved", "skipped_with_note", "resolved_with_compromise"}
            if phase in {"STEP_REVIEW_PHASE", "FINAL_PROJECT_REVIEW_PHASE"}:
                validation_commands = payload.get("validation_commands", [])
                if not isinstance(validation_commands, list):
                    return "validation_commands is not list"
                command_issue = ResponseContracts.command_list_contract_issue(validation_commands)
                if command_issue:
                    return f"validation_commands {command_issue}"
                if validation_commands and status in accepting:
                    return "validation_commands must be empty for an accepting review"
            if status in accepting and payload["required_changes"]:
                return "required_changes must be empty for an accepting review"
            if status not in accepting and not payload["required_changes"]:
                return "required_changes is empty for a non-accepting review"
            return ""
        return ""

    @staticmethod
    def missing_or_mistyped_contract_field(payload: dict[str, Any], required: dict[str, type]) -> str:
        for key, expected_type in required.items():
            if key not in payload:
                return f"missing {key}"
            if not isinstance(payload[key], expected_type):
                return f"{key} is not {expected_type.__name__}"
        return ""

    @staticmethod
    def unexpected_contract_fields(payload: dict[str, Any], allowed: Collection[str]) -> str:
        unexpected = sorted(str(key) for key in payload if key not in allowed)
        if not unexpected:
            return ""
        rendered = ", ".join(unexpected[:8])
        if len(unexpected) > 8:
            rendered += f", and {len(unexpected) - 8} more"
        return f"unexpected top-level fields ({rendered}); return only the requested response fields"

    @staticmethod
    def enum_contract_issue(payload: dict[str, Any], key: str, allowed: Collection[str]) -> str:
        value = str(payload.get(key) or "").strip()
        if value not in allowed:
            return f"{key} must be one of {sorted(allowed)}, got {value!r}"
        return ""

    @staticmethod
    def planning_payload_contract_issue(payload: dict[str, Any]) -> str:
        confirmation = payload.get("planning_confirmation")
        if not isinstance(confirmation, dict):
            return "planning_confirmation is not object"
        for key in ("is_feasible", "is_clear", "is_verifiable"):
            if not isinstance(confirmation.get(key), bool):
                return f"planning_confirmation.{key} is not bool"
        if not isinstance(confirmation.get("verification_strategy"), str):
            return "planning_confirmation.verification_strategy is not str"
        if "remaining_risks" in confirmation and not isinstance(confirmation["remaining_risks"], list):
            return "planning_confirmation.remaining_risks is not list"
        plan = payload.get("plan")
        if not isinstance(plan, list) or not plan:
            return "plan is missing or empty"
        for index, step in enumerate(plan):
            if not isinstance(step, dict):
                return f"plan[{index}] is not object"
            issue = ResponseContracts.missing_or_mistyped_contract_field(
                step,
                {
                    "id": str,
                    "title": str,
                    "description": str,
                    "depends_on": list,
                    "persistent_paths": list,
                    "acceptance_criteria": list,
                },
            )
            if issue:
                return f"plan[{index}].{issue}"
            if not step["id"].strip() or not step["title"].strip():
                return f"plan[{index}] has an empty id or title"
            if not all(isinstance(item, str) for item in step["depends_on"]):
                return f"plan[{index}].depends_on must contain only strings"
            if not all(isinstance(item, str) and item.strip() for item in step["persistent_paths"]):
                return f"plan[{index}].persistent_paths must contain only non-empty strings"
            for path in step["persistent_paths"]:
                parsed = Path(path)
                if parsed.is_absolute() or ".." in parsed.parts:
                    return f"plan[{index}].persistent_paths must contain safe relative workspace paths"
            if not step["acceptance_criteria"] or not all(
                isinstance(item, str) and item.strip() for item in step["acceptance_criteria"]
            ):
                return f"plan[{index}].acceptance_criteria must contain non-empty strings"
            validation_method = step.get("validation_method", "")
            if not isinstance(validation_method, str):
                return f"plan[{index}].validation_method is not str"
            validation_commands = step.get("validation_commands", [])
            if not isinstance(validation_commands, list):
                return f"plan[{index}].validation_commands is not list"
        return ""

    @staticmethod
    def implementation_payload_contract_issue(payload: dict[str, Any]) -> str:
        issue = ResponseContracts.missing_or_mistyped_contract_field(
            payload,
            {
                "plan_note": str,
                "files": list,
                "commands": list,
                "resolution_request": str,
            },
        )
        if issue:
            return issue
        resolution = payload["resolution_request"].strip()
        if resolution not in {"none", "needs_requirements_change", "needs_plan_change", "cannot_resolve"}:
            return f"resolution_request has unsupported value {resolution!r}"
        if "test_evidence" in payload:
            if not isinstance(payload["test_evidence"], list):
                return "test_evidence is not list"
            if not all(isinstance(item, str) for item in payload["test_evidence"]):
                return "test_evidence must contain only strings"
        for index, item in enumerate(payload["files"]):
            if not isinstance(item, dict):
                return f"files[{index}] is not object"
            if not isinstance(item.get("path"), str) or not item["path"].strip():
                return f"files[{index}].path is missing or not str"
            if not isinstance(item.get("content"), str):
                return f"files[{index}].content is missing or not str"
        command_issue = ResponseContracts.command_list_contract_issue(payload["commands"])
        if command_issue:
            return f"commands {command_issue}"
        return ""

    @staticmethod
    def command_list_contract_issue(commands: list[Any]) -> str:
        for index, command in enumerate(commands):
            if isinstance(command, list):
                if not command or not all(isinstance(part, str) and part for part in command):
                    return (
                        f"contains invalid argv at index {index}; each command must start with a non-empty "
                        "program string, and the command list itself should be [] when no command is needed"
                    )
                continue
            if not isinstance(command, dict):
                return f"contains a non-list, non-object item at index {index}"
            if not isinstance(command.get("cmd"), list) or not command["cmd"]:
                return f"contains an object without non-empty list-valued cmd at index {index}"
            if not all(isinstance(part, str) and part for part in command["cmd"]):
                return f"contains invalid cmd argv at index {index}"
            for field in ("timeout_seconds", "expected_returncode"):
                if field in command and (isinstance(command[field], bool) or not isinstance(command[field], int)):
                    return f"contains non-integer {field} at index {index}"
            for field in ("validation", "final_state"):
                if field in command and not isinstance(command[field], bool):
                    return f"contains non-boolean {field} at index {index}"
        return ""

    @staticmethod
    def tool_command_decision_contract_issue(payload: dict[str, Any]) -> str:
        for item in payload.get("commands", []):
            if not isinstance(item, dict):
                return "commands contains a non-object item"
            if "index" not in item:
                return "command decision is missing index"
            if isinstance(item["index"], bool) or not isinstance(item["index"], int):
                return "command decision index must be an integer"
            decision = str(item.get("decision") or "").strip()
            if decision not in {"approved", "blocked"}:
                return f"command decision must be approved or blocked, got {decision!r}"
            if (
                "reuse_as_validation" in item
                and not isinstance(item.get("reuse_as_validation"), bool)
            ):
                return "command decision reuse_as_validation must be boolean when supplied"
            if str(item.get("risk_level") or "").strip() not in {"low", "medium", "high"}:
                return "command decision risk_level must be low, medium, or high"
            if not isinstance(item.get("reason"), str) or not item["reason"].strip():
                return "command decision reason is missing or empty"
        return ""

    @staticmethod
    def approach_review_evidence_contract_issue(payload: dict[str, Any]) -> str:
        evidence = payload.get("evidence_reviewed")
        if not isinstance(evidence, list) or not evidence:
            return "evidence_reviewed must list available_evidence IDs"
        for item in evidence:
            if not isinstance(item, str) or not item.strip():
                return "evidence_reviewed entries must be IDs copied from available_evidence, not prose evidence"
        return ""
