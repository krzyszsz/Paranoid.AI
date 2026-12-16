"""Per-run workflow collaborators share one agent, not independent transcripts."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .agent import FeedbackLoopAgent


class WorkflowComponent:
    def __init__(self, agent: FeedbackLoopAgent) -> None:
        self.agent = agent
