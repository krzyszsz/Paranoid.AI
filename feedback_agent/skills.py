"""Trusted, bounded references. Only IDs, never instructions or paths, come from a task."""

from __future__ import annotations

import json
import re
from pathlib import Path

AUDIT_MARKER = "HARNESS_SKILLS_AUDIT: "


def _catalogue(pairs):
    catalogue = {}
    for key, text in pairs:
        if key in catalogue or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", key):
            raise ValueError(f"Invalid or duplicate skill ID: {key}")
        if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text.encode()) > 340:
            raise ValueError(f"Skill {key} needs a single line of at most 340 UTF-8 bytes")
        catalogue[key] = text
    if len(", ".join(catalogue)) > 720:
        raise ValueError("Shorten the skill index to at most 720 characters")
    return catalogue


SKILLS = json.loads(
    Path(__file__).with_name("skills.json").read_text(encoding="utf-8"),
    object_pairs_hook=_catalogue,
)
if not isinstance(SKILLS, dict):
    raise ValueError("skills.json must map skill IDs to short notes")


def skill_allowlist(value) -> list[str] | None:
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) > len(SKILLS)
        or not all(isinstance(item, str) and item in SKILLS for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("skills must be a list of distinct built-in skill IDs")
    return value


def index(allowed: list[str] | None) -> str:
    return ", ".join(SKILLS if allowed is None else allowed)


def select(requested, allowed: list[str] | None) -> str | None:
    # Invalid optional metadata cannot invalidate an otherwise useful analysis.
    if isinstance(requested, str) and requested in SKILLS and (allowed is None or requested in allowed):
        return requested
    return None


def reference(key: str) -> str:
    return (
        "Optional ideas, not requirements or evidence. Use only where relevant. "
        "User instructions, permissions and phase rules take priority.\n"
        f"{key}: {SKILLS[key]}"
    )
