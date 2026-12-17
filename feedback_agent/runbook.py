from __future__ import annotations

from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .git_tools import commit_all, git_evidence, reset_to_ref
from .transcript_text import (
    _normalize_workspace_path_text,
)
from .workspace import (
    append_plan_note,
    ensure_plan,
    write_files,
    write_plan_doc,
    write_requirements_doc,
)


class Runbook(WorkflowComponent):
    """Persist project state and prepare continuity notes."""

    def research_path(self) -> Any:
        return self.agent.workspace / self.agent.config.runtime.research_file

    def harness_doc_names(self) -> set[str]:
        return {
            self.agent.config.runtime.plan_file,
            self.agent.config.runtime.requirements_file,
            self.agent.config.runtime.research_file,
        }

    def harness_state_file_guidance(self) -> str:
        docs = ", ".join(sorted(self.harness_doc_names()))
        return (
            "HARNESS_STATE_FILES:\n"
            f"The harness owns these root-level workflow/state files: {docs}. "
            "They are readable context, but they are not project deliverables and implementation agents must not "
            "create, overwrite, or validate them as proof of project work. If the request explicitly names one as "
            "a project deliverable, preserve that conflict for requirements or plan resolution instead of silently "
            "renaming or writing harness state. Otherwise choose a different project path with the requested role "
            "and content. The .agent_state and "
            ".git directories are also harness/repository control state and are not writable project targets."
        )

    def split_model_writable_files(self, files: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        """Keep implementation turns from overwriting harness-owned state.

        PLAN/REQUIREMENTS/RESEARCH files are the workflow control plane. The
        model may read them and the harness updates them, but implementation
        payloads should not replace them with project-local guesses. Blocking
        here is safer than hoping every local model obeys the prompt forever.
        """
        blocked = {_normalize_workspace_path_text(name) for name in self.harness_doc_names()}
        allowed: list[dict[str, Any]] = []
        skipped: list[str] = []
        for item in files:
            if not isinstance(item, dict):
                skipped.append(f"<invalid file item: expected object, got {type(item).__name__}>")
                continue
            rel = _normalize_workspace_path_text(item.get("path", ""))
            root = rel.split("/", 1)[0]
            if rel in blocked or root in {".agent_state", ".git"}:
                skipped.append(rel)
                continue
            allowed.append(item)
        return allowed, skipped

    def filter_files_for_final_state(
        self,
        files: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Enforce an accepted model-defined final path boundary.

        The harness does not infer this boundary from task wording. It applies
        only when the reviewed requirements explicitly disallow unrequested new
        paths and name the requested paths. Temporary work can still run under
        a command that removes it before returning.
        """
        final_state = self.agent.requirements.get("final_state")
        if not isinstance(final_state, dict) or final_state.get("allow_unrequested_new_paths") is not False:
            return files, []
        required = [
            _normalize_workspace_path_text(item)
            for item in final_state.get("required_project_paths", [])
            if isinstance(item, str) and item.strip()
        ]
        allowed: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for item in files:
            path = _normalize_workspace_path_text(item.get("path", ""))
            if self.path_matches_final_state(path, required):
                allowed.append(item)
                continue
            failures.append({
                "path": path or "<missing path>",
                "error": (
                    "accepted final-state policy disallows this unrequested persistent path; "
                    "use a requested path or temporary work that is removed before completion"
                ),
            })
        return allowed, failures

    def filter_files_for_plan_step(
        self,
        files: list[dict[str, Any]],
        step: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Apply the model-declared persistent write boundary for the plan."""
        if "persistent_paths" not in step:
            return files, []
        declared: list[str] = []
        for plan_step in self.agent.plan_steps:
            if not isinstance(plan_step, dict):
                continue
            declared.extend(
                _normalize_workspace_path_text(item)
                for item in plan_step.get("persistent_paths", [])
                if isinstance(item, str) and item.strip()
            )
        allowed: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for item in files:
            path = _normalize_workspace_path_text(item.get("path", ""))
            if self.path_matches_final_state(path, declared):
                allowed.append(item)
                continue
            failures.append({
                "path": path or "<missing path>",
                "error": (
                    "the accepted plan does not declare this persistent path in any step; revise the plan or use "
                    "temporary work that is removed before review"
                ),
            })
        return allowed, failures

    @staticmethod
    def path_matches_final_state(path: str, required_paths: list[str]) -> bool:
        for required in required_paths:
            if required.endswith("/"):
                if path.startswith(required):
                    return True
            elif path == required:
                return True
        return False

    def capture_initial_project_paths(self, *, limit: int = 200_000) -> None:
        """Remember pre-workflow files for reviewed new-path constraints."""
        paths: set[str] = set()
        self.agent.initial_project_paths_truncated = False
        harness_docs = self.harness_doc_names()
        for candidate in self.agent.workspace.rglob("*"):
            try:
                relative = candidate.relative_to(self.agent.workspace)
            except ValueError:
                continue
            if any(part in {".git", ".agent_state"} for part in relative.parts):
                continue
            normalized = relative.as_posix()
            if normalized in harness_docs or not candidate.is_file():
                continue
            paths.add(normalized)
            if len(paths) >= limit:
                self.agent.initial_project_paths_truncated = True
                break
        self.agent.initial_project_paths = paths

    def write_model_files(self, files: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, str]]]:
        """Apply independent model file entries and retain failures as repair evidence."""
        written: list[str] = []
        failures: list[dict[str, str]] = []
        for item in files:
            path = str(item.get("path", "<missing path>")) if isinstance(item, dict) else "<invalid item>"
            try:
                written.extend(write_files(self.agent.workspace, [item], approve_action=self.agent.approve_action))
            except (KeyError, OSError, TypeError, ValueError) as exc:
                failures.append({"path": path, "error": str(exc)})
        return written, failures

    def git_evidence(self) -> dict[str, Any]:
        return git_evidence(
            self.agent.workspace,
            max_diff_chars=self.agent.config.context_compaction.git_diff_max_chars,
            ignored_paths=self.harness_doc_names(),
        )

    def ensure_plan(self) -> None:
        ensure_plan(self.agent.workspace, self.agent.config.runtime.plan_file)

    def append_plan_note(self, note: str) -> None:
        normalized = note.strip()
        if not normalized:
            return
        self.agent.plan_notes.append(normalized)
        append_plan_note(self.agent.workspace, normalized, self.agent.config.runtime.plan_file)

    def write_plan_doc(self) -> None:
        write_plan_doc(
            self.agent.workspace,
            self.agent.requirements,
            self.agent.plan_steps,
            self.agent.plan_notes,
            self.agent.config.runtime.plan_file,
        )

    def write_requirements_doc(self, review: dict[str, Any] | None = None) -> None:
        write_requirements_doc(
            self.agent.workspace,
            self.agent.requirements,
            review,
            self.agent.config.runtime.requirements_file,
        )

    def workflow_state_for_prompt(self, current_step: dict[str, Any] | None = None) -> str:
        """Return the small state bundle every later turn should remember.

        The chat transcript is the main memory, but long runs compact older
        turns. These workspace-owned state files are the durable control plane,
        so implementation and feedback turns get a concise current snapshot
        instead of relying on the summarizer to remember every plan detail.
        """
        status_lines = []
        for step in self.agent.plan_steps:
            marker = "current" if current_step and step.get("id") == current_step.get("id") else "step"
            status_lines.append(
                f"- {marker} {step.get('id')}: {step.get('status', 'pending')} | {step.get('title', '')}"
            )
        if not status_lines:
            status_lines.append("- no validated plan steps yet")
        note_tail = self.agent.plan_notes[-8:]
        active_findings = self.agent.active_repair_findings[-8:] if self.agent.active_repair_findings else ["none"]
        requirements_rejected = self.requirements_draft_is_unaccepted()
        requirements_review_lines = self.latest_requirements_review_lines()
        requirements_label = (
            "Unaccepted requirements draft:"
            if requirements_rejected
            else "Requirements summary:"
        )
        requirements_context = (
            "[unaccepted draft omitted from pinned context because the latest requirements review rejected it; "
            "use the required changes above and the original request as authoritative repair context]"
            if requirements_rejected
            else self.agent.context.requirements_summary_for_prompt()
        )
        parts = [
            "Original request (authoritative for this workflow invocation):",
            self.agent.context.original_request_for_prompt(8000),
            f"Plan file: {self.agent.config.runtime.plan_file}",
            f"Requirements file: {self.agent.config.runtime.requirements_file}",
            f"Research file: {self.agent.config.runtime.research_file}",
            "Step status:",
            *status_lines,
            "Recent plan notes:",
            *(f"- {note}" for note in note_tail),
            "Active repair findings:",
            *(f"- {finding}" for finding in active_findings),
            "Latest requirements review:",
            *requirements_review_lines,
            requirements_label,
            requirements_context,
            "Problem analysis summary:",
            self.agent.context.analysis_summary_for_prompt(),
            "Approach history:",
            self.agent.context.approach_history_summary_for_prompt(),
            f"Web research status: {self.agent.web_research_result.get('status', 'not_run')}",
        ]
        return "\n".join(parts)

    def requirements_draft_is_unaccepted(self) -> bool:
        status = str(self.agent.last_requirements_review.get("status", "")).strip()
        if not status:
            return False
        return status != "resolved"

    def latest_requirements_review_lines(self) -> list[str]:
        if not self.agent.last_requirements_review:
            return ["- none"]
        status = str(self.agent.last_requirements_review.get("status", "unknown"))
        summary = str(self.agent.last_requirements_review.get("summary", "") or "no summary")
        lines = [
            f"- status: {status}",
            f"- summary: {clamp_text(summary, 500, marker='requirements review summary truncated')}",
        ]
        changes = self.agent.last_requirements_review.get("required_changes", [])
        if changes:
            lines.append("- required changes:")
            lines.extend(f"  - {item}" for item in self.agent.context.clip_list_for_transcript(changes))
        if self.requirements_draft_is_unaccepted():
            lines.append("- current PLAN/REQUIREMENTS files are unaccepted draft evidence, not approved scope.")
        return lines

    def workflow_memory_snapshot(self) -> str:
        """Pinned memory appended to compaction output.

        Compaction already pins the original request and latest protocol control
        state in separate deterministic sections. This snapshot therefore uses
        component budgets instead of clipping the full phase prompt through an
        arbitrary middle boundary. Full notes remain in the runbook files.
        """
        step_lines = [
            f"- {step.get('id')}: {step.get('status', 'pending')} | "
            f"{self.agent.context.prompt_excerpt(str(step.get('title', '')), 240)}"
            for step in self.agent.plan_steps
        ] or ["- no validated plan steps yet"]

        findings = self.bounded_memory_bullets(
            self.agent.active_repair_findings,
            count=5,
            item_chars=700,
        ) or ["- none"]
        notes = self.bounded_memory_bullets(
            self.agent.plan_notes,
            count=4,
            item_chars=650,
        ) or ["- none"]

        requirements_status = str(self.agent.last_requirements_review.get("status") or "not_reviewed")
        requirements_review = self.agent.context.prompt_excerpt(
            str(self.agent.last_requirements_review.get("summary") or "No requirements review summary."),
            700,
        )
        required_changes = self.bounded_memory_bullets(
            self.agent.last_requirements_review.get("required_changes", []),
            count=4,
            item_chars=500,
        ) or ["- none"]
        requirements_payload = self.agent.context.requirements_summary_payload(include_planning_context=False)
        requirements_lines = [
            "Project summary: "
            + self.agent.context.prompt_excerpt(str(requirements_payload.get("summary") or "not available"), 600),
            "Key requirements:",
            *(
                self.bounded_memory_bullets(
                    requirements_payload.get("key_requirements", []),
                    count=6,
                    item_chars=360,
                )
                or ["- none accepted yet"]
            ),
        ]
        final_state = requirements_payload.get("final_state")
        if isinstance(final_state, dict):
            required_paths = final_state.get("required_project_paths", [])
            if isinstance(required_paths, list):
                requirements_lines.append(
                    "Required final paths: "
                    + self.agent.context.prompt_excerpt(
                        ", ".join(str(path) for path in required_paths[:12]) or "none listed",
                        900,
                    )
                )
            requirements_lines.append(
                "Unrequested paths allowed: "
                + str(final_state.get("allow_unrequested_new_paths", "not decided"))
            )
            requirements_lines.extend(
                ["Other final-state constraints:"]
                + (
                    self.bounded_memory_bullets(
                        final_state.get("other_constraints", []),
                        count=4,
                        item_chars=360,
                    )
                    or ["- none"]
                )
            )

        recommended_path = (
            self.agent.problem_analysis.get("recommended_path", {})
            if isinstance(self.agent.problem_analysis, dict)
            else {}
        )
        if not isinstance(recommended_path, dict):
            recommended_path = {}
        remaining_unknowns = (
            self.agent.problem_analysis.get("remaining_unknowns", [])
            if isinstance(self.agent.problem_analysis, dict)
            else []
        )
        analysis_lines = [
            "Recommended path: "
            + self.agent.context.prompt_excerpt(
                " | ".join(
                    part
                    for part in (
                        str(recommended_path.get("path_id") or ""),
                        str(recommended_path.get("rationale") or ""),
                    )
                    if part
                )
                or "not selected",
                900,
            ),
            "Fallback trigger: "
            + self.agent.context.prompt_excerpt(str(recommended_path.get("fallback_trigger") or "none recorded"), 600),
            "Remaining unknowns:",
            *(
                self.bounded_memory_bullets(remaining_unknowns, count=4, item_chars=360)
                or ["- none recorded"]
            ),
        ]
        approach_tail = self.agent.approach_history[-2:] if self.agent.approach_history else []
        approach_lines = [
            "- attempt "
            + str(item.get("approach_attempt", "?"))
            + ": final_status="
            + str(item.get("final_status", "unknown"))
            + "; decision="
            + str(
                (item.get("approach_review") or {}).get("decision")
                or (item.get("approach_review") or {}).get("status")
                or "unknown"
            )
            + "; "
            + self.agent.context.prompt_excerpt(
                str((item.get("approach_review") or {}).get("summary") or "no summary"),
                600,
            )
            for item in approach_tail
            if isinstance(item, dict)
        ]

        parts = [
            "Compaction boundary: the original request and newest validated control state are pinned separately.",
            f"Full runbook detail remains in {self.agent.config.runtime.plan_file}, "
            f"{self.agent.config.runtime.requirements_file}, and {self.agent.config.runtime.research_file}.",
            "HIGH-PIVOTAL CURRENT STATE:",
            "Step status:",
            *step_lines,
            "Unresolved repair findings:",
            *findings,
            f"Latest requirements review: status={requirements_status}",
            requirements_review,
            "Required requirements changes:",
            *required_changes,
            "MEDIUM-CONTRIBUTORY MEMORY:",
            "Recent runbook outcomes:",
            *notes,
            "Requirements summary:",
            *requirements_lines,
            "Current analysis direction:",
            *analysis_lines,
            "Recent approach outcomes:",
            *(approach_lines or ["- no completed approach attempts yet"]),
            f"Web research status: {self.agent.web_research_result.get('status', 'not_run')}",
        ]
        return "\n".join(parts)

    def bounded_memory_bullets(
        self,
        values: Any,
        *,
        count: int,
        item_chars: int,
    ) -> list[str]:
        """Keep the newest bounded runbook items without cutting across fields."""
        if not isinstance(values, list):
            return []
        selected = [str(value).strip() for value in values if str(value).strip()][-count:]
        return [f"- {self.agent.context.prompt_excerpt(value, item_chars)}" for value in selected]

    def git_baseline_commit(self) -> dict[str, Any]:
        if not self.agent.config.git_policy.enabled:
            return {"enabled": False}
        result = commit_all(
            self.agent.workspace,
            "harness baseline: pre-implementation project state",
            allow_empty=True,
            ignored_paths=self.harness_doc_names(),
        )
        self.agent.git_baseline_ref = str(result.get("head_after") or "")
        return result

    def git_commit_completed_step(self, step: dict[str, Any]) -> dict[str, Any]:
        if not (self.agent.config.git_policy.enabled and self.agent.config.git_policy.commit_completed_steps):
            return {"enabled": self.agent.config.git_policy.enabled, "committed": False, "reason": "disabled"}
        step_id = str(step.get("id") or "step")
        title = str(step.get("title") or "completed plan step")
        return commit_all(
            self.agent.workspace,
            f"{step_id}: {title}",
            ignored_paths=self.harness_doc_names(),
        )

    def git_commit_final_review(self) -> dict[str, Any]:
        if not (self.agent.config.git_policy.enabled and self.agent.config.git_policy.commit_completed_steps):
            return {"enabled": self.agent.config.git_policy.enabled, "committed": False, "reason": "disabled"}
        return commit_all(
            self.agent.workspace,
            "final review: accepted project state",
            allow_empty=True,
            ignored_paths=self.harness_doc_names(),
        )

    def git_finalize_policy(self) -> dict[str, Any]:
        if not self.agent.config.git_policy.enabled:
            return {"enabled": False}
        if not self.agent.config.git_policy.leave_final_changes_uncommitted:
            return {
                "enabled": True,
                "left_uncommitted": False,
                "git": self.git_evidence(),
            }
        reset = reset_to_ref(
            self.agent.workspace,
            self.agent.git_baseline_ref,
            mode=self.agent.config.git_policy.final_reset_mode,
        )
        return {
            "enabled": True,
            "left_uncommitted": True,
            "reset": reset,
            "git": self.git_evidence(),
        }
