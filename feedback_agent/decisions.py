from __future__ import annotations

from typing import Any

from .component import WorkflowComponent
from .protocol import (
    HARNESS_PROTOCOL_ERROR_STATUS,
    REVIEW_STATUSES,
)


class Decisions(WorkflowComponent):
    """Normalize review outcomes and apply configured resolution policies."""

    def status(self, review: dict[str, Any]) -> str:
        status = str(review.get("status") or "").strip()
        if status == HARNESS_PROTOCOL_ERROR_STATUS:
            return HARNESS_PROTOCOL_ERROR_STATUS
        if review.get("review_protocol_error") is True and status not in {
            "resolved",
            "resolved_with_compromise",
            "skipped_with_note",
        }:
            return HARNESS_PROTOCOL_ERROR_STATUS
        if status in REVIEW_STATUSES:
            return status
        return "needs_rework"

    def normalize_review(self, review: dict[str, Any]) -> dict[str, Any]:
        review = {
            key: value
            for key, value in review.items()
            if not str(key).startswith("_harness_")
        }
        status = self.status(review)
        review["status"] = status
        review["needs_rework"] = status not in {
            "resolved",
            "skipped_with_note",
            "resolved_with_compromise",
            HARNESS_PROTOCOL_ERROR_STATUS,
        }
        review.setdefault("summary", "no summary")
        for key in (
            "required_changes",
            "cross_check_questions",
            "verification_evidence",
            "evidence_reviewed",
            "runbook_updates",
            "validation_commands",
        ):
            review[key] = self.agent.implementation.as_list_field(review.get(key))
        return review

    def fallback_resolution(self, scope: str, review: dict[str, Any]) -> dict[str, str]:
        """Choose a bounded outcome when retries stop making progress."""
        summary = review.get("summary", "No final review summary.") if review else "No review was produced."
        if scope == "analysis" or scope == "plan" or scope == "final review" or scope.startswith("step "):
            status = "cannot_resolve"
            note = f"Bounded retries exhausted for {scope}; cannot resolve. Last review: {summary}"
        elif self.agent.config.resolution_policy.allow_skip_with_note:
            status = "skipped_with_note"
            note = f"Bounded retries exhausted for {scope}; skipped with note. Last review: {summary}"
        else:
            status = "cannot_resolve"
            note = f"Bounded retries exhausted for {scope}; cannot resolve. Last review: {summary}"
        return {"status": status, "note": note}

    @staticmethod
    def protocol_error_resolution(scope: str, review: dict[str, Any]) -> dict[str, str]:
        """Record missing machine control state without judging task feasibility."""
        summary = str(review.get("summary") or "No parseable reviewer decision was available.")
        return {
            "status": HARNESS_PROTOCOL_ERROR_STATUS,
            "note": f"Protocol validation failed for {scope}; no task verdict was accepted. {summary}",
            "provenance": "harness_protocol_validation",
        }
