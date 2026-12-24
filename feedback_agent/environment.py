from __future__ import annotations

from typing import Any

from .component import WorkflowComponent


class Environment(WorkflowComponent):
    """Describe the configured tool environment and quality policy."""

    def execution_environment_payload(self) -> dict[str, Any]:
        """Compact machine-readable environment facts for planning/review prompts."""
        web_interaction = self.agent.config.mcp_tools.terminal and self.agent.config.mcp_tools.web_interaction
        payload = {
            "agent_runs_in_docker": self.agent.config.runtime.docker_isolation,
            "workspace_cwd": str(self.agent.workspace),
            "project_paths_are_relative_to_workspace_cwd": True,
            "terminal_tools": self.agent.config.mcp_tools.terminal,
            "web_research": self.agent.config.mcp_tools.web_scraping and self.agent.config.web_research.enabled,
            "web_interaction": web_interaction,
        }
        return payload

    def execution_environment_guidance(self) -> str:
        """Human-readable environment constraints injected before planning starts."""
        location = "an isolated Docker workspace" if self.agent.config.runtime.docker_isolation else "the configured workspace"
        terminal_fact = (
            "Terminal command execution is enabled."
            if self.agent.config.mcp_tools.terminal
            else "Terminal command execution is disabled; use explicit non-command evidence methods."
        )
        research_fact = (
            "Bounded web research is enabled."
            if self.agent.config.mcp_tools.web_scraping and self.agent.config.web_research.enabled
            else "Web research is disabled."
        )
        web_interaction = self.agent.config.mcp_tools.terminal and self.agent.config.mcp_tools.web_interaction
        browser_fact = (
            "Browser interaction is enabled."
            if web_interaction
            else (
                "Browser interaction is unavailable because terminal execution is disabled."
                if self.agent.config.mcp_tools.web_interaction
                else "Browser interaction is disabled."
            )
        )
        return (
            "EXECUTION_ENVIRONMENT:\n"
            f"Work runs in {location}. The command cwd and base for relative project paths is {self.agent.workspace}. "
            "Use relative paths for project files, persistent_paths, and ordinary validation commands; do not guess "
            "a container parent directory. Use only tools evidenced by the workspace or these configured capabilities. "
            "Check availability first. Install dependencies only if missing, necessary and permitted. "
            "Keep setup separate from validation. "
            f"{terminal_fact} {research_fact} {browser_fact}"
        )

    def default_quality_policy_payload(self) -> dict[str, Any]:
        return {
            "enabled": self.agent.config.quality_policy.assume_code_quality_when_unspecified,
            "semantic_scope_owner": "implementation and feedback models using the original request",
            "policy": self.default_quality_instruction(),
        }

    def default_quality_instruction(self) -> str:
        if not self.agent.config.quality_policy.assume_code_quality_when_unspecified:
            return (
                "Follow the original request without adding default quality deliverables. Still identify the least "
                "evidence needed to verify requested behavior and state any unavoidable limitation."
            )
        return (
            "Use proportional engineering quality. Infer scope from the original request and current workspace, not "
            "from fixed task categories. Add tests, documentation, research, setup, or structure only when requested "
            "or when they are necessary to implement or verify the requested result. Keep small tasks small, preserve "
            "explicit output constraints, and state assumptions instead of inventing deliverables."
        )

    def has_completed_research(self) -> bool:
        return self.agent.web_research_result.get("status") in {"completed", "partial"} and bool(self.research_source_urls())

    def research_source_urls(self) -> list[str]:
        urls: list[str] = []
        for item in self.agent.web_research_result.get("targets", []):
            url = str(item.get("url") or "")
            if item.get("status") == "ok" and url:
                urls.append(url)
        return urls

    def git_diff_findings(
        self,
        step: dict[str, Any],
        _implementation: dict[str, Any],
        feedback_tool_evidence: dict[str, Any],
    ) -> list[str]:
        """Require either a reviewable diff or fresh independent evidence."""
        if not (self.agent.config.git_policy.enabled and self.agent.config.git_policy.require_step_diff):
            return []
        git = feedback_tool_evidence.get("git") or {}
        changed_paths = git.get("meaningful_changed_paths") or []
        if changed_paths:
            return []
        if git.get("status_truncated"):
            # The bounded status snapshot cannot prove that no project path
            # changed when entries were omitted. Let the reviewer use the diff
            # and other evidence instead of asserting a false clean tree.
            return []
        if (
            feedback_tool_evidence.get("validation_results")
            or feedback_tool_evidence.get("accepted_validation_results")
            or feedback_tool_evidence.get("reviewer_validation_results")
        ):
            # Reviewer-owned validation already supplies the authoritative
            # outcome for an unchanged artifact. A failed check is reported by
            # _command_result_findings; also demanding a file edit can turn a
            # stale validator or work completed by an earlier step into churn.
            return []
        if not step.get("validation_commands") and str(step.get("validation_method") or "").strip():
            # Evidence-only work may legitimately leave an already-correct
            # workspace unchanged. The reviewer owns the semantic judgment of
            # the explicit non-command method; the harness must not manufacture
            # a file edit merely to create a diff.
            return []
        step_id = step.get("id", "step")
        requirement = "; ".join(step.get("acceptance_criteria", [])[:2]) or step.get("title", "the planned work")
        return [
            (
                f"Git working tree has no implementation changes for {step_id}. "
                f"Please implement the plan requirement before review can accept it: {requirement}"
            )
        ]

    def review_mode(self, attempt: int) -> str:
        strict = self.agent.config.review_policy.hard_pushback_iterations
        if strict is None or attempt <= strict:
            return "hard_pushback"
        return "compromise"
