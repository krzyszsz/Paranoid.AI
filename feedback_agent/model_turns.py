from __future__ import annotations

import json
from http.client import HTTPException
from typing import Any

from . import skills
from .bounds import clamp_text, estimate_tokens
from .compaction import COMPACTED_MEMORY_TURN_PREFIXES, input_threshold, maybe_compact
from .component import WorkflowComponent
from .llm import TEMPLATE_MARGIN, task_images
from .prompts import FEEDBACK_SYSTEM_PROMPT
from .protocol import (
    HARNESS_EFFECTIVE_REVIEW_MARKER,
    HARNESS_PROTOCOL_ERROR_STATUS,
    VALIDATED_FEEDBACK_DECISION_MARKER,
    WORKFLOW_REVIEW_PHASES,
)
from .transcript_text import _strip_visible_reasoning_for_transcript


class ModelTurns(WorkflowComponent):
    """Model requests, reasoning budgets and accepted decision receipts."""

    selected_skills: tuple[str, ...] = ()
    selection_attempted = False

    def _messages(self, prompt, *, reviewing):
        messages = self.agent.conversation.messages(
            recipient="reviewer" if reviewing else "implementation", system_as_user=reviewing
        )
        if reviewing:
            messages.insert(0, {"role": "system", "content": FEEDBACK_SYSTEM_PROMPT})
        messages.append({"role": "user", "content": prompt})
        return messages

    @staticmethod
    def _input_bound(messages):
        return sum(len(m["content"].encode()) + 32 for m in messages)

    def _fits(self, client, model, messages, reservation):
        byte_bound = self._input_bound(messages)
        if byte_bound + reservation < model.context_window and not task_images.get():
            return True
        if model.count_input_tokens:
            try:
                return client.input_count(messages) + reservation < model.context_window
            except ValueError:
                # This extra probe is only for advice. The mandatory request
                # still goes through the normal tokenizer and context checks.
                return False
        # External endpoints have no tokenizer contract. Never spend uncertain
        # headroom on advice at the expense of the request or its response.
        return False

    def _audit_skills(self, text):
        self.agent.conversation.append_full_audit(skills.AUDIT_MARKER + text)

    @staticmethod
    def _note_limit(model):
        return min(5200, model.context_window // 6)

    def select_skills(self):
        """Ask once in isolation. No selector dialogue enters the active history."""
        if self.selection_attempted:
            return ()
        self.selection_attempted = True
        cfg, client = self.agent.config, self.agent.impl_client
        model = cfg.implementation_model
        choose = getattr(client, "chat_for_skills", None)
        if not callable(choose):
            return ()
        available = skills.SKILLS if cfg.skills is None else cfg.skills
        if not any(len(skills.reference((k,)).encode()) <= self._note_limit(model) for k in available):
            return ()
        messages = skills.selection_messages(cfg.project_design.prompt, cfg.skills)
        tokens = min(model.max_tokens, 640)
        budget = min(512, model.reasoning_budget_tokens or 0, tokens // 5 * 4)
        if tokens < 128 or not self._fits(client, model, messages, tokens + TEMPLATE_MARGIN):
            self._audit_skills("insufficient room for selector")
            return ()
        self._audit_skills("selector: " + messages[0]["content"])
        try:
            raw = choose(messages, max_tokens=tokens, reasoning_budget_tokens=budget)
            self._audit_skills("reply: " + json.dumps(raw, ensure_ascii=False))
            finish = str(getattr(client, "last_response_finish_reason", "")).casefold()
            if not isinstance(raw, str) or finish in {"length", "max_tokens"}:
                raise ValueError
            keys = skills.select(_strip_visible_reasoning_for_transcript(raw), cfg.skills)
        except (ValueError, TypeError, RecursionError, OSError, HTTPException, RuntimeError) as exc:
            self._audit_skills(f"selection ignored ({type(exc).__name__})")
            return ()
        self._audit_skills("selected: " + json.dumps(keys))
        return keys

    def _with_notes(self, client, model, messages, response_tokens, keys):
        # Render a separate user block beside the original prompt (or the
        # pinned memory after compaction). Never edit the authoritative turn.
        anchor = next((
            i for i, m in enumerate(messages[:-1])
            if m["role"] == "user" or (
                m["role"] == "system" and m["content"].startswith(COMPACTED_MEMORY_TURN_PREFIXES)
            )
        ), None)
        # Try the pair once before paying for any individual token counts.
        candidates = [keys]
        if len(keys) == 2:
            candidates.extend((key,) for key in keys)
        for candidate in candidates:
            text = skills.reference(candidate)
            if anchor is None or len(text.encode()) > self._note_limit(model):
                continue
            attempt = messages.copy()
            attempt.insert(anchor + 1, {"role": "user", "content": text})
            if self._fits(client, model, attempt, response_tokens + TEMPLATE_MARGIN):
                break
        else:
            candidate, attempt = (), messages
        for key in keys:
            if key not in candidate:
                self._audit_skills("insufficient room for " + key)
        return attempt, candidate

    def activate_skills(self, keys, prompt, response_tokens):
        model = self.agent.config.implementation_model
        _, included = self._with_notes(
            self.agent.impl_client, model, self._messages(prompt, reviewing=False), response_tokens, keys,
        )
        if included:
            self.selected_skills = included
            self._audit_skills(skills.reference(included))
        return bool(included)

    def _make_room(self, client, model, prompt, response_tokens, *, reviewing=False):
        history = self.agent.conversation
        cfg = self.agent.config.context_compaction
        if not cfg.enabled:
            return
        # A large first request (or image) can fill the window by itself.
        # Summarizing only pinned input would add overhead without saving space.
        if not cfg.initial_request_max_tokens and not any(
            t.role != "system" and not (t.role == "user" and t.content.startswith("PROJECT DESIGN:"))
            for t in history.turns
        ):
            return
        reservation = min(response_tokens, model.max_tokens) + TEMPLATE_MARGIN
        pending = estimate_tokens(prompt)
        if reviewing:
            pending += estimate_tokens(FEEDBACK_SYSTEM_PROMPT)
        messages = self._messages(prompt, reviewing=reviewing)
        # Count before appending so compaction cannot evict the pending request.
        threshold = input_threshold(model.context_window, reservation, cfg.threshold_ratio)
        if model.count_input_tokens:
            if not cfg.max_uncompacted_tokens and not task_images.get() and self._input_bound(messages) < threshold:
                return
            measured = client.input_count(messages)
        else:
            # A reviewer and solver see different subsets of the audit log.
            measured = sum(estimate_tokens(m["content"]) + 4 for m in messages)
        if measured < threshold and not cfg.max_uncompacted_tokens:
            return
        force = measured + reservation >= model.context_window
        maybe_compact(
            history, self.agent.config, client, context_window=model.context_window,
            incoming_tokens=pending + reservation, response_tokens=reservation,
            measured_input_tokens=measured, pinned_context=self.agent.runbook.workflow_memory_snapshot(),
            force=force,
        )

    def _prepare(
        self, client, model, prompt, response_tokens, *, reviewing=False, use_skill=False,
    ):
        # Compact only for required content. Rehydrate optional notes from
        # task state, not model summaries, after each compaction.
        self._make_room(client, model, prompt, response_tokens, reviewing=reviewing)
        messages = self._messages(prompt, reviewing=reviewing)
        if use_skill and self.selected_skills and not reviewing:
            messages, _ = self._with_notes(client, model, messages, response_tokens, self.selected_skills)
        return messages

    def implementation_chat(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        critical_reasoning: bool = False,
        reasoning_budget_cap_tokens: int | None = None,
        use_skill: bool = False,
    ) -> str:
        """Append a request, call the implementation model, then persist its reply.

        Keeping the request itself in the transcript matters. Without it, later
        turns see model answers but not the exact task/review that caused them,
        which makes long local-model sessions drift quickly.
        """
        content = "IMPLEMENTATION_AGENT_REQUEST:\n" + prompt
        expected_response_tokens = max_tokens or self.agent.config.implementation_model.max_tokens
        messages = self._prepare(
            self.agent.impl_client, self.agent.config.implementation_model, prompt,
            expected_response_tokens, use_skill=use_skill,
        )
        self.agent.conversation.append("user", content)
        raw = self.client_chat(
            self.agent.impl_client,
            messages,
            request_label=self.reasoning_request_label(prompt, critical_reasoning),
            max_tokens=max_tokens,
            reasoning_budget_tokens=self.capped_reasoning_budget(
                self.agent.config.implementation_model,
                critical_reasoning=critical_reasoning,
                cap_tokens=reasoning_budget_cap_tokens,
            ),
        )
        self.agent.conversation.append(
            "assistant",
            "IMPLEMENTATION_AGENT_RESPONSE:\n" + _strip_visible_reasoning_for_transcript(raw),
            full_content="IMPLEMENTATION_AGENT_RESPONSE:\n" + raw,
        )
        return raw

    def feedback_chat(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        progress_review_timeout_seconds: int | None = None,
        critical_reasoning: bool = False,
        reasoning_budget_cap_tokens: int | None = None,
    ) -> str:
        """Run the feedback model against the same durable transcript.

        Feedback replies are stored as user-visible transcript blocks so the
        implementation model treats them as external critique on the next turn.
        The feedback model receives the active durable history, including its
        own previous reviews and compacted memory, which gives it continuity
        across loops without requiring an unbounded prompt.
        """
        feedback_cfg = self.agent.config.feedback_model or self.agent.config.implementation_model
        if progress_review_timeout_seconds is not None:
            response_tokens = min(feedback_cfg.max_tokens, 1536)
        else:
            response_tokens = self.feedback_response_tokens(
                feedback_cfg,
                critical_reasoning=critical_reasoning,
                reasoning_budget_cap_tokens=reasoning_budget_cap_tokens,
            )
        content = "FEEDBACK_AGENT_REQUEST:\n" + prompt
        messages = self._prepare(
            self.agent.feedback_client, feedback_cfg, prompt, response_tokens, reviewing=True,
        )
        self.agent.conversation.append("user", content)
        progress_chat = getattr(self.agent.feedback_client, "chat_for_progress_review", None)
        if progress_review_timeout_seconds is not None and callable(progress_chat):
            raw = progress_chat(
                messages,
                request_label=self.reasoning_request_label(prompt, False),
                request_timeout_seconds=progress_review_timeout_seconds,
                max_tokens=response_tokens,
                temperature=temperature,
            )
        else:
            raw = self.client_chat(
                self.agent.feedback_client,
                messages,
                request_label=self.reasoning_request_label(prompt, critical_reasoning),
                max_tokens=response_tokens,
                temperature=temperature,
                reasoning_budget_tokens=self.capped_reasoning_budget(
                    feedback_cfg,
                    critical_reasoning=critical_reasoning,
                    cap_tokens=reasoning_budget_cap_tokens,
                ),
            )
        self.agent.conversation.append(
            "user",
            "FEEDBACK_AGENT_RESPONSE:\n" + _strip_visible_reasoning_for_transcript(raw),
            full_content="FEEDBACK_AGENT_RESPONSE:\n" + raw,
        )
        return raw

    def feedback_chat_with_compact_context(
        self,
        prompt: str,
        *,
        context_note: str,
        temperature: float | None = None,
        critical_reasoning: bool = False,
    ) -> str:
        """Run an evidence-heavy review through the shared compacted transcript."""
        phase_line, separator, body = prompt.partition("\n")
        if not separator or phase_line.strip() not in WORKFLOW_REVIEW_PHASES:
            raise ValueError("Evidence-heavy feedback prompt must start with an exact workflow review phase token.")
        return self.feedback_chat(
            phase_line.strip()
            + "\nREVIEW_CONTEXT_NOTE:\n"
            + context_note
            + "\n\n"
            + body,
            temperature=temperature,
            critical_reasoning=critical_reasoning,
        )

    @staticmethod
    def model_phase_label(prompt: str) -> str:
        first_line = next((line.strip() for line in prompt.splitlines() if line.strip()), "model-request")
        return clamp_text(first_line, 120, marker="phase label truncated").replace("\n", " ")

    @classmethod
    def reasoning_request_label(cls, prompt: str, critical_reasoning: bool) -> str:
        label = cls.model_phase_label(prompt)
        return f"{label}/critical" if critical_reasoning else label

    @staticmethod
    def reasoning_budget_for(model_cfg: Any, *, critical_reasoning: bool) -> int | None:
        if critical_reasoning and model_cfg.critical_reasoning_budget_tokens is not None:
            return model_cfg.critical_reasoning_budget_tokens
        return model_cfg.reasoning_budget_tokens

    @classmethod
    def capped_reasoning_budget(
        cls,
        model_cfg: Any,
        *,
        critical_reasoning: bool,
        cap_tokens: int | None,
    ) -> int | None:
        budget = cls.reasoning_budget_for(model_cfg, critical_reasoning=critical_reasoning)
        if budget is None or cap_tokens is None:
            return budget
        return min(max(0, int(budget)), max(0, int(cap_tokens)))

    @staticmethod
    def critical_reasoning_for_iteration(iteration: int, *, inherited_rework: bool = False) -> bool:
        """Use the larger allowance only after prior work failed or was superseded."""
        return inherited_rework or iteration > 1

    @staticmethod
    def client_chat(
        client: Any,
        messages: list[dict[str, str]],
        *,
        request_label: str,
        max_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_budget_tokens: int | None = None,
    ) -> str:
        budgeted_chat = getattr(client, "chat_labeled_with_reasoning_budget", None)
        if callable(budgeted_chat):
            return budgeted_chat(
                messages,
                request_label=request_label,
                reasoning_budget_tokens=reasoning_budget_tokens,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        labeled_chat = getattr(client, "chat_labeled", None)
        if callable(labeled_chat):
            return labeled_chat(
                messages,
                request_label=request_label,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        return client.chat(messages, max_tokens=max_tokens, temperature=temperature)

    def record_effective_review_if_needed(
        self,
        phase: str,
        review: dict[str, Any],
        *,
        reason: str | None = None,
    ) -> None:
        """Persist an explicit harness override for later compacted context."""
        if not reason:
            return
        payload = {
            "phase": phase,
            "harness_effective_review": True,
            "reason": reason,
            "status": review.get("status"),
            "needs_rework": bool(review.get("needs_rework")),
            "summary": self.agent.context.prompt_excerpt(str(review.get("summary") or ""), 1200),
            "required_changes": self.agent.context.clip_list_for_transcript(review.get("required_changes", [])),
        }
        if review.get("decision") is not None:
            payload["decision"] = review.get("decision")
        if review.get("deterministic_evidence_findings"):
            payload["deterministic_evidence_findings"] = self.agent.context.clip_nested_for_transcript(
                review.get("deterministic_evidence_findings", []),
                string_limit=800,
                list_limit=5,
            )
        if review.get("resolution"):
            payload["resolution"] = self.agent.context.clip_nested_for_transcript(
                review.get("resolution"),
                string_limit=800,
                list_limit=3,
            )
        if review.get("review_protocol_error") is True:
            payload["review_protocol_error"] = True
        if review.get("status_provenance"):
            payload["status_provenance"] = review.get("status_provenance")
        self.agent.conversation.append("user", HARNESS_EFFECTIVE_REVIEW_MARKER + "\n" + json.dumps(payload, indent=2))

    def record_validated_feedback_decision(self, phase: str, payload: dict[str, Any]) -> None:
        """Record schema validation without treating raw model text as trusted state."""
        if (
            phase not in WORKFLOW_REVIEW_PHASES
            or self.agent.decisions.status(payload) == HARNESS_PROTOCOL_ERROR_STATUS
        ):
            return
        receipt = {
            "phase": phase,
            "status": payload.get("status"),
            "decision": payload.get("decision"),
            "needs_rework": payload.get("needs_rework"),
            "summary": self.agent.context.prompt_excerpt(str(payload.get("summary") or ""), 1200),
        }
        for key in (
            "required_changes",
            "verification_evidence",
            "evidence_reviewed",
            "runbook_updates",
            "evidence",
            "risks",
        ):
            if key in payload:
                receipt[key] = self.agent.context.clip_list_for_transcript(payload.get(key))
        self.agent.conversation.append(
            "user",
            VALIDATED_FEEDBACK_DECISION_MARKER + "\n" + json.dumps(receipt, indent=2),
        )

    def feedback_response_tokens(
        self,
        feedback_cfg,
        *,
        critical_reasoning: bool = False,
        reasoning_budget_cap_tokens: int | None = None,
    ) -> int:
        """Keep reviewer JSON bounded even when implementation output can be large.

        The implementation model may need a high ceiling for generated files,
        but feedback turns should normally be structured review JSON, not generated project content. Without a separate
        cap, a local model can spend many minutes filling the full implementation
        ceiling after it has already said enough for review.
        """
        configured = self.agent.config.runtime.feedback_response_max_tokens
        if configured <= 0:
            return feedback_cfg.max_tokens
        return self.tokens_with_reasoning_room(
            feedback_cfg,
            configured,
            minimum=512,
            critical_reasoning=critical_reasoning,
            reasoning_budget_cap_tokens=reasoning_budget_cap_tokens,
        )

    def structured_control_tokens(self, ceiling: int = 4096, *, critical_reasoning: bool = False) -> int:
        """Bound non-file-generation JSON phases.

        Analysis, requirements, and plan-refinement turns are orchestration
        control messages. They should be detailed enough to guide later work,
        but they should not inherit the large implementation payload ceiling
        reserved for generated files. Reasoning models still need enough room
        to emit the required JSON after their thinking budget.
        """
        return self.tokens_with_reasoning_room(
            self.agent.config.implementation_model,
            ceiling,
            minimum=1024,
            critical_reasoning=critical_reasoning,
        )

    def implementation_payload_tokens(self, *, critical_reasoning: bool = False) -> int:
        """File deliveries need substantially more room than control messages."""
        return self.agent.config.implementation_model.max_tokens

    def tokens_with_reasoning_room(
        self,
        model_cfg: Any,
        answer_tokens: int,
        *,
        minimum: int,
        critical_reasoning: bool = False,
        reasoning_budget_cap_tokens: int | None = None,
    ) -> int:
        """Reserve output room for a reasoning budget plus final structured JSON.

        Several local reasoning models count visible or server-side reasoning
        against the same response token ceiling used for the final JSON object.
        If the harness caps a structured turn at exactly the reasoning budget,
        the model can exhaust the whole response with `<think>` text and never
        emit parseable JSON. The cap still honors the model's configured maximum.
        """
        answer_budget = max(minimum, int(answer_tokens))
        selected_budget = self.capped_reasoning_budget(
            model_cfg,
            critical_reasoning=critical_reasoning,
            cap_tokens=reasoning_budget_cap_tokens,
        )
        reasoning_budget = max(0, int(selected_budget or 0))
        target = answer_budget + reasoning_budget if reasoning_budget else answer_budget
        return min(int(model_cfg.max_tokens), max(minimum, target))
