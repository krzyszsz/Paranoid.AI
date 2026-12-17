from __future__ import annotations

import re
from pathlib import Path


def _strip_visible_reasoning_for_transcript(text: str) -> str:
    """Keep durable chat memory focused on final structured content.

    Some local models emit visible `<think>` blocks even when asked for strict
    JSON. The current phase still receives and parses the raw response, but
    later phases should not inherit hidden-work scratch pads or speculative
    reasoning as durable context.
    """
    stripped = re.sub(
        r"^\s*(?:<think\b[^>]*>.*?</think>\s*)+",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()
    if stripped != text.strip():
        if stripped:
            return stripped
        return "[visible reasoning omitted from durable chat memory]"
    return text


def _normalize_workspace_path_text(path: object) -> str:
    """Normalize relative workspace paths without corrupting dotfiles."""
    normalized = Path(str(path)).as_posix()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized
