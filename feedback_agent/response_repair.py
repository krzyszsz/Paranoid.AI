from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from .bounds import clamp_text
from .component import WorkflowComponent
from .config import answer_token_target
from .prompts import (
    PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
)
from .protocol import (
    FILE_RESPONSE_PHASES,
    HARNESS_PROTOCOL_ERROR_STATUS,
    HARNESS_RESPONSE_OMISSION_MARKER,
)
from .workspace import (
    extract_json_object,
)


class ResponseRepair(WorkflowComponent):
    """Bounded corrective dialogue after a rejected response."""

    @staticmethod
    def protocol_shape_for_repair(contract: str) -> str:
        """Extract the contract's first JSON example without repeating its prose.

        Repair turns already have the original question and full contract in
        chat history. Re-sending several pages of guidance made weak models copy
        the prompt instead of correcting the one reported protocol defect.
        """
        start = contract.find("{")
        if start >= 0:
            try:
                value, _end = json.JSONDecoder().raw_decode(contract[start:])
            except json.JSONDecodeError:
                value = None
            if isinstance(value, dict):
                return json.dumps(value, indent=2, ensure_ascii=False)
        return clamp_text(contract.strip(), 2400, marker="protocol contract truncated")

    def extract_json_or_retry(
        self,
        raw: str,
        *,
        phase: str,
        contract: str,
        feedback: bool = False,
        record_feedback_decision: bool = True,
        critical_reasoning: bool = False,
        progress_review_timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Parse model JSON and use bounded dialogue to repair protocol failures.

        Local models often produce useful content but wrap it in markdown,
        include thinking text, or run out of tokens midway through a long JSON
        object. Crashing loses the whole long run. A bounded repair turn keeps
        the transcript honest while asking the same agent to return a
        machine-parseable object that matches the phase contract.
        """
        def accept(payload: dict[str, Any]) -> dict[str, Any]:
            if feedback and record_feedback_decision:
                self.agent.model_turns.record_validated_feedback_decision(phase, payload)
            return payload

        try:
            return accept(self.extract_phase_json(raw, phase=phase))
        except Exception as exc:
            recovery_context, omitted_unsafe_tail, omission_reason = self.json_repair_recovery_context(
                raw,
                phase=phase,
            )
            self.replace_last_malformed_response_for_repair(
                phase,
                raw,
                exc,
                omission_reason=(
                    omission_reason
                    or "the response was rejected by the current phase protocol"
                ),
                feedback=feedback,
            )
            parse_error_text = self.json_repair_parse_error_for_prompt(
                exc,
                omitted_unsafe_tail=omitted_unsafe_tail,
                omission_reason=omission_reason,
            )
            protocol_shape = self.protocol_shape_for_repair(contract)
            role_reminder = (
                "Remain in the reviewer role. "
                if feedback
                else "Remain in the implementation role. "
            )
            repair_prompt = (
                f"{phase}_JSON_REPAIR\n"
                f"Your preceding response to this phase was not accepted: {parse_error_text}\n"
                "The original question and evidence remain in active chat history; the rejected response remains "
                "only in the full audit transcript and the bounded recovery note below. "
                f"{role_reminder}Answer that same question again; correct the stated protocol defect without changing supported "
                "content merely because its format failed. Return only one JSON object with no surrounding text. "
                "Use actual values, not placeholders. Fill lists as instructed for your decision.\n"
                f"Required JSON shape:\n{protocol_shape}\n\n"
                f"{recovery_context}"
            )
            if feedback:
                repaired = self.agent.model_turns.feedback_chat(
                    repair_prompt,
                    phase=phase,
                    critical_reasoning=False,
                    progress_review_timeout_seconds=progress_review_timeout_seconds,
                    reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
                )
            else:
                model = self.agent.config.implementation_model
                # A rejected file delivery must be regenerated as a complete object.
                repair_tokens = 6144
                if phase in FILE_RESPONSE_PHASES:
                    repair_tokens += answer_token_target(model.context_window)
                repaired = self.agent.model_turns.implementation_chat(
                    repair_prompt,
                    max_tokens=self.agent.model_turns.tokens_with_reasoning_room(
                        model,
                        repair_tokens,
                        minimum=2048,
                        critical_reasoning=False,
                        reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
                    ),
                    critical_reasoning=False,
                    reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
                )
            self.retire_protocol_repair_request(phase, feedback=feedback, minimal=False)
            try:
                return accept(self.extract_phase_json(repaired, phase=phase))
            except Exception as repair_exc:
                self.replace_last_malformed_response_for_repair(
                    phase,
                    repaired,
                    repair_exc,
                    omission_reason="the protocol-repair response was also rejected",
                    feedback=feedback,
                )
                if feedback:
                    try:
                        return accept(
                            self.feedback_minimal_json_repair(
                                phase=phase,
                                contract=contract,
                                parse_error=exc,
                                repair_error=repair_exc,
                                critical_reasoning=False,
                                progress_review_timeout_seconds=progress_review_timeout_seconds,
                            )
                        )
                    except Exception as final_repair_exc:
                        return self.malformed_feedback_fallback(phase, exc, repair_exc, final_repair_exc)
                if phase in FILE_RESPONSE_PHASES:
                    return self.malformed_implementation_fallback(phase, exc, repair_exc)
                last_chance_prompt = (
                    f"{phase}_MINIMAL_JSON_REPAIR\n"
                    f"The first repair was also not accepted: {repair_exc}\n"
                    "Answer the same current phase question once more. Return only one JSON object matching the "
                    "shape below; use concrete current values. Do not add a response label or surrounding text.\n"
                    f"Required JSON shape:\n{protocol_shape}"
                )
                repaired_minimal = self.agent.model_turns.implementation_chat(
                    last_chance_prompt,
                    max_tokens=self.agent.model_turns.tokens_with_reasoning_room(
                        self.agent.config.implementation_model,
                        4096,
                        minimum=2048,
                        critical_reasoning=False,
                        reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
                    ),
                    critical_reasoning=False,
                    reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
                )
                self.retire_protocol_repair_request(phase, feedback=False, minimal=True)
                try:
                    return self.extract_phase_json(repaired_minimal, phase=phase)
                except Exception as final_repair_exc:
                    self.replace_last_malformed_response_for_repair(
                        phase,
                        repaired_minimal,
                        final_repair_exc,
                        omission_reason="the final protocol-repair response was rejected",
                        feedback=False,
                    )
                    raise

    def extract_phase_json(self, raw: str, *, phase: str) -> dict[str, Any]:
        payload = extract_json_object(raw)
        payload = self.agent.contracts.normalize_phase_protocol(payload, phase=phase)
        issue = self.agent.contracts.phase_contract_issue(payload, phase)
        if issue:
            raise ValueError(f"JSON object did not match {phase} contract: {issue}")
        return payload

    def repair_tail_for_prompt(self, raw: str, limit: int = 1200) -> str:
        """Return bounded recovery context for malformed model output.

        Repair turns should help the model recover the intended JSON shape, not
        replay a pathological response. Some local models occasionally end a
        malformed turn with thousands of repeated tokens, so this keeps only a
        small tail and collapses obvious word-level loops before adding it to
        the next prompt.
        """
        tail = raw[-limit:]
        tail = re.sub(r"(\b[\w.-]{4,}\b)(?:[\s_]+\1){5,}", r"\1 [repeated]", tail)
        words: list[str] = []
        for word in tail.split():
            if len(word) > 260:
                word = word[:160] + "[long-token-truncated]" + word[-60:]
            words.append(word)
        tail = " ".join(words)
        return tail

    def json_repair_recovery_context(
        self,
        raw: str,
        *,
        phase: str,
    ) -> tuple[str, bool, str | None]:
        """Return safe recovery context for a malformed structured response.

        Short malformed JSON often benefits from a tail excerpt. Repetitive
        implementation output is different: showing the tail can cause the next
        local model turn to continue the repeated source text instead of
        regenerating a clean JSON payload.
        """
        omission_reason = self.repair_tail_omission_reason(raw, phase=phase)
        if omission_reason:
            return (
                "Previous response recovery note:\n"
                "The previous response was long, line-repetitive, or malformed in a way that makes its "
                "tail unsafe as recovery context. Discard that text instead of continuing it. Regenerate "
                "a fresh minimal JSON payload for this phase from the current plan, current requirements, "
                "authoritative chat history, and the required contract. If the discarded response repeated "
                "source comments, shell commands, generated file content, or partial JSON fragments, do not "
                "copy those fragments into the repair response."
            ), True, omission_reason
        return "Previous response tail for recovery:\n" + self.repair_tail_for_prompt(raw), False, None

    @staticmethod
    def json_repair_parse_error_for_prompt(
        parse_error: Exception,
        *,
        omitted_unsafe_tail: bool,
        omission_reason: str | None = None,
    ) -> str:
        error_text = str(parse_error)
        if error_text.startswith("JSON object did not match "):
            return clamp_text(error_text, 1200, marker="protocol issue truncated")
        if omission_reason:
            return (
                f"{type(parse_error).__name__}: malformed or off-contract response. Raw response text is "
                f"omitted because {omission_reason}."
            )
        if omitted_unsafe_tail:
            return (
                f"{type(parse_error).__name__}: malformed or off-contract response. Raw response text is "
                "omitted because it was repetitive enough to be unsafe recovery context."
            )
        return clamp_text(error_text, 1200, marker="parse error truncated")

    def repair_tail_omission_reason(self, raw: str, *, phase: str) -> str | None:
        if len(raw) > 12000:
            return "it exceeded the bounded active-context size for a rejected response"
        if self.text_has_line_or_block_repetition(raw):
            return "it was repetitive enough to be unsafe recovery context"
        if self.text_has_reasoning_or_template_markup(raw):
            return (
                "it contained visible reasoning, chat-template markers, or fake tool-call syntax that "
                "must not be preserved as recovery evidence"
            )
        return None

    @staticmethod
    def text_has_reasoning_or_template_markup(text: str) -> bool:
        lowered = text.lower()
        return (
            "<think" in lowered
            or "</think" in lowered
            or "<|tool_call" in lowered
            or "tool_call|>" in lowered
            or "<|channel" in lowered
            or "channel|>" in lowered
            or "<|start" in lowered
            or "<|end" in lowered
            or "<|assistant" in lowered
            or "<|user" in lowered
        )

    @staticmethod
    def text_has_line_or_block_repetition(text: str) -> bool:
        """Detect repeated generated lines/blocks in a bounded text sample."""
        sample = text[-30000:]
        raw_lines = sample.splitlines()
        lines = [line.strip() for line in raw_lines if len(line.strip()) >= 16]
        if len(lines) < 10:
            return False
        counts = Counter(lines)
        most_common = counts.most_common(1)[0][1]
        if most_common >= 5 and most_common / len(lines) >= 0.18:
            return True
        unique_ratio = len(counts) / len(lines)
        if len(lines) >= 40 and unique_ratio <= 0.35 and most_common >= 3:
            return True
        for block_size in (2, 3, 4, 5, 6):
            if len(lines) < block_size * 4:
                continue
            blocks = ["\n".join(lines[index:index + block_size]) for index in range(0, len(lines) - block_size + 1)]
            block_counts = Counter(blocks)
            repeated = block_counts.most_common(1)[0][1]
            if repeated >= 4 and repeated / len(blocks) >= 0.12:
                return True
        return False

    def replace_last_malformed_response_for_repair(
        self,
        phase: str,
        raw: str,
        parse_error: Exception,
        *,
        omission_reason: str | None = None,
        feedback: bool = False,
    ) -> None:
        """Keep rejected model output out of later semantic context."""
        reason = omission_reason or "the response was rejected by the current phase protocol"
        note = HARNESS_RESPONSE_OMISSION_MARKER + "\n" + json.dumps(
            {
                "phase": phase,
                "reason": reason,
                "parse_error": self.json_repair_parse_error_for_prompt(
                    parse_error,
                    omitted_unsafe_tail=True,
                    omission_reason=reason,
                ),
                "original_response_chars": len(raw),
                "instruction": (
                    "Regenerate a fresh minimal JSON payload from the current requirements, plan step, chat "
                    "history, and required contract. Do not continue or quote the omitted response."
                ),
            },
            indent=2,
            ensure_ascii=False,
        )
        role = "user" if feedback else "assistant"
        content_prefix = "FEEDBACK_AGENT_RESPONSE:\n" if feedback else "IMPLEMENTATION_AGENT_RESPONSE:\n"
        self.agent.conversation.replace_last_turn(
            role=role,
            content_prefix=content_prefix,
            new_content=note,
            replacement_role="user",
        )

    def retire_protocol_repair_request(
        self,
        phase: str,
        *,
        feedback: bool,
        minimal: bool,
    ) -> None:
        """Remove one-use rejected-response excerpts after the repair saw them."""
        transport = "FEEDBACK_AGENT_REQUEST:" if feedback else "IMPLEMENTATION_AGENT_REQUEST:"
        repair_kind = "MINIMAL_JSON_REPAIR" if minimal else "JSON_REPAIR"
        self.agent.conversation.replace_latest_matching_turn(
            role="user",
            content_prefix=f"{transport}\n{phase}_{repair_kind}",
            replacement_role="system",
            new_content=(
                "HARNESS_PROTOCOL_REPAIR_CONTEXT_RETIRED:\n"
                f"phase={phase}; repair_kind={repair_kind}. The one-use recovery prompt and any rejected "
                "response excerpt remain only in the append-only full transcript. Use the validated repair "
                "decision and current evidence as active state."
            ),
        )

    def feedback_minimal_json_repair(
        self,
        *,
        phase: str,
        contract: str,
        parse_error: Exception,
        repair_error: Exception,
        critical_reasoning: bool = False,
        progress_review_timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Retry the same review with a minimal protocol reminder."""
        del critical_reasoning, parse_error
        protocol_shape = self.protocol_shape_for_repair(contract)
        prompt = (
            f"{phase}_MINIMAL_JSON_REPAIR\n"
            "The prior format repair also failed. Remain in the reviewer role and answer the same immediately "
            "preceding review question once "
            "more; do not restart work or change a supported verdict merely because formatting failed.\n"
            "Latest problem: "
            + self.json_repair_parse_error_for_prompt(
                repair_error,
                omitted_unsafe_tail=True,
                omission_reason="the rejected repair response is not accepted evidence",
            )
            + "\nReturn only one JSON object matching this shape, with concrete current values:\n"
            + protocol_shape
            + "\nThe original review request and evidence remain in active chat history."
        )
        repaired = self.agent.model_turns.feedback_chat(
            prompt,
            phase=phase,
            critical_reasoning=False,
            progress_review_timeout_seconds=progress_review_timeout_seconds,
            reasoning_budget_cap_tokens=PROTOCOL_REPAIR_REASONING_BUDGET_CAP,
        )
        self.retire_protocol_repair_request(phase, feedback=True, minimal=True)
        try:
            return self.extract_phase_json(repaired, phase=phase)
        except Exception as final_repair_error:
            self.replace_last_malformed_response_for_repair(
                phase,
                repaired,
                final_repair_error,
                omission_reason="the final reviewer protocol-repair response was rejected",
                feedback=True,
            )
            raise

    def malformed_feedback_fallback(
        self,
        phase: str,
        parse_error: Exception,
        repair_error: Exception,
        final_repair_error: Exception | None = None,
    ) -> dict[str, Any]:
        """Convert an unparseable reviewer turn into an explicit protocol failure.

        Some local models occasionally drift into half-JSON or repeated analysis
        even during repair turns. Crashing at that point loses a long run, but
        converting the protocol failure into implementation rework is worse: it
        misattributes the defect and can make a correct implementation churn.
        """
        summary = f"{phase} reviewer response was malformed after JSON repair."
        if phase == "TOOL_PROGRESS_REVIEW_PHASE":
            return {
                "status": "continue",
                "decision": "continue",
                "summary": summary + " The running command remains under progress review.",
                "evidence": ["Harness parser could not extract valid progress-review JSON."],
                "risks": ["No parseable reviewer decision was available to justify terminating the command."],
                "next_check_seconds": self.agent.config.runtime.command_progress_review_interval_seconds,
                "review_protocol_error": True,
                "parse_error": str(parse_error),
                "repair_error": str(repair_error),
                "final_repair_error": str(final_repair_error or ""),
            }
        if phase == "TOOL_CALL_VERIFICATION_PHASE":
            return {
                "status": "blocked",
                "summary": summary + " Commands are blocked because approval requires parseable verifier decisions.",
                "commands": [],
                "review_protocol_error": True,
                "parse_error": str(parse_error),
                "repair_error": str(repair_error),
                "final_repair_error": str(final_repair_error or ""),
            }
        fallback = {
            "status": HARNESS_PROTOCOL_ERROR_STATUS,
            "needs_rework": False,
            "summary": summary,
            "required_changes": [
                "No reviewer decision was accepted because every response missed the requested JSON contract.",
            ],
            "verification_evidence": [
                "Harness parser could not extract valid reviewer JSON from the original or repair response."
            ],
            "review_protocol_error": True,
            "status_provenance": "harness_protocol_validation",
            "parse_error": str(parse_error),
            "repair_error": str(repair_error),
            "final_repair_error": str(final_repair_error or ""),
        }
        self.agent.model_turns.record_effective_review_if_needed(
            phase,
            fallback,
            reason="review_protocol_failure",
        )
        return fallback

    def malformed_implementation_fallback(
        self,
        phase: str,
        parse_error: Exception,
        repair_error: Exception,
    ) -> dict[str, Any]:
        """Return a no-op implementation payload when the model cannot emit JSON.

        The feedback loop can then reject the empty attempt through the normal
        git/evidence gates instead of terminating the whole run.
        """
        return {
            "plan_note": f"{phase} implementation response was malformed after JSON repair.",
            "files": [],
            "commands": [],
            "test_evidence": [],
            "resolution_request": "none",
            "parse_error": str(parse_error),
            "repair_error": str(repair_error),
        }
