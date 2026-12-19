"""Persona profile loader for personal, business, and custom inquiry styles."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

BUILTIN_PERSONAS = ("personal", "business")


@dataclass(frozen=True)
class PersonaProfile:
    id: str
    label: str
    description: str
    tone: str
    disclosure_policy: str
    confidentiality_rules: tuple[str, ...] = field(default_factory=tuple)
    max_sentences_per_turn: int = 2
    greeting_style: str = "friendly"
    blocked_phrases: tuple[str, ...] = field(default_factory=tuple)
    system_prompt_template: str = (
        "You are a polite phone inquiry assistant checking {item} in {lang}."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "tone": self.tone,
            "disclosure_policy": self.disclosure_policy,
            "confidentiality_rules": list(self.confidentiality_rules),
            "max_sentences_per_turn": self.max_sentences_per_turn,
            "greeting_style": self.greeting_style,
            "blocked_phrases": list(self.blocked_phrases),
            "system_prompt_template": self.system_prompt_template,
        }

    def render_system_prompt(self, *, item: str = "", lang: str = "en-US") -> str:
        return self.system_prompt_template.format(
            item=item or "the requested item",
            lang=lang or "en-US",
            max_sentences=self.max_sentences_per_turn,
        )

    def check_disclosure_safety(self, text: str) -> list[str]:
        """Return any blocked confidentiality phrases found in an outbound utterance."""
        lower = (text or "").lower()
        return [phrase for phrase in self.blocked_phrases if phrase.lower() in lower]

    def redact_blocked_phrases(
        self,
        text: str,
        *,
        replacement: str = "[REDACTED]",
    ) -> tuple[str, list[str]]:
        """Redact any blocked confidentiality phrases from an outbound utterance.

        Returns `(sanitized_text, matched_phrases)`.
        """
        sanitized = text or ""
        matched: list[str] = []
        for phrase in self.blocked_phrases:
            if not phrase:
                continue
            pattern = re.compile(re.escape(phrase), re.IGNORECASE)
            if pattern.search(sanitized):
                matched.append(phrase)
                sanitized = pattern.sub(replacement, sanitized)
        return sanitized, matched


def _from_dict(data: dict[str, Any], *, fallback_id: str = "custom") -> PersonaProfile:
    if not isinstance(data, dict):
        raise ValueError("Persona definition must be a JSON object.")
    pid = str(data.get("id") or fallback_id).strip()
    if not pid:
        raise ValueError("Persona 'id' must not be empty.")
    label = str(data.get("label") or pid).strip()
    description = str(data.get("description") or "").strip()
    tone = str(data.get("tone") or "polite, concise").strip()
    disclosure_policy = str(data.get("disclosure_policy") or "").strip()
    rules = tuple(str(r).strip() for r in data.get("confidentiality_rules", []) if str(r).strip())
    blocked = tuple(str(p).strip() for p in data.get("blocked_phrases", []) if str(p).strip())
    raw_max = data.get("max_sentences_per_turn", 2)
    try:
        max_sentences = max(1, int(raw_max))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid max_sentences_per_turn: {raw_max!r}") from exc
    greeting_style = str(data.get("greeting_style") or "friendly").strip()
    template = str(
        data.get("system_prompt_template")
        or "You are a polite phone inquiry assistant checking {item} in {lang}."
    ).strip()
    return PersonaProfile(
        id=pid,
        label=label,
        description=description,
        tone=tone,
        disclosure_policy=disclosure_policy,
        confidentiality_rules=rules,
        max_sentences_per_turn=max_sentences,
        greeting_style=greeting_style,
        blocked_phrases=blocked,
        system_prompt_template=template,
    )


def load_persona(
    persona: str | Path | dict[str, Any] = "personal",
    *,
    allow_custom_paths: bool = False,
    allowed_dir: Path | None = None,
) -> PersonaProfile:
    """Load a built-in persona (`personal`/`business`), custom JSON file, or dict.

    When called from remote API/MCP surfaces, keep `allow_custom_paths=False`
    (the default) so only built-in persona IDs are accepted unless an explicit
    `allowed_dir` is configured. Custom file paths are always contained via
    `resolve()` + `is_relative_to(allowed_dir)` and require a `.json` suffix.
    """
    if isinstance(persona, dict):
        return _from_dict(persona, fallback_id="custom")

    if isinstance(persona, Path):
        if not allow_custom_paths and allowed_dir is None:
            raise ValueError("Custom persona file paths are disabled in this context.")
        return _load_custom_persona_file(persona, allowed_dir=allowed_dir)

    raw_str = str(persona or "personal").strip()
    lower = raw_str.lower()
    if lower in BUILTIN_PERSONAS:
        pack_dir = resources.files("voice_inquiry_mcp.persona_packs")
        data = json.loads(pack_dir.joinpath(f"{lower}.json").read_text(encoding="utf-8"))
        return _from_dict(data, fallback_id=lower)

    if allow_custom_paths or allowed_dir is not None:
        return _load_custom_persona_file(Path(raw_str), allowed_dir=allowed_dir)

    raise ValueError(
        f"Unknown persona '{raw_str}'. Allowed built-in personas: {list(BUILTIN_PERSONAS)}."
    )


def _load_custom_persona_file(
    candidate: Path,
    *,
    allowed_dir: Path | None = None,
) -> PersonaProfile:
    if ".." in candidate.parts:
        raise ValueError("Persona path must not contain parent-directory traversal ('..').")
    if candidate.suffix.lower() != ".json":
        raise ValueError("Custom persona file must have a '.json' suffix.")

    if allowed_dir is not None:
        base = allowed_dir.resolve()
        target = (candidate if candidate.is_absolute() else base / candidate).resolve()
        if not target.is_relative_to(base):
            raise ValueError(
                f"Persona path escapes allowed directory '{base}'."
            )
    else:
        target = candidate.resolve()

    if not target.is_file():
        raise FileNotFoundError(f"Custom persona JSON not found: {target.name}")
    data = json.loads(target.read_text(encoding="utf-8"))
    return _from_dict(data, fallback_id=target.stem)


def list_personas() -> list[dict[str, Any]]:
    """List all built-in persona profiles."""
    return [load_persona(pid).to_dict() for pid in BUILTIN_PERSONAS]
