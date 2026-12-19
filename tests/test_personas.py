import json
from pathlib import Path

import pytest

from voice_inquiry_mcp.personas import list_personas, load_persona
from voice_inquiry_mcp.sandbox import run_sandbox_call
from voice_inquiry_mcp.server import VoiceInquiryMcpServer


def test_builtin_personas_load_and_list():
    personas = list_personas()
    ids = {p["id"] for p in personas}
    assert {"personal", "business"}.issubset(ids)

    personal = load_persona("personal")
    assert personal.id == "personal"
    assert "friendly" in personal.tone.lower() or "warm" in personal.tone.lower()
    assert "Trail Shoes" in personal.render_system_prompt(item="Trail Shoes", lang="en-US")
    assert personal.check_disclosure_safety("Please take my credit card number") == ["credit card"]

    business = load_persona("business")
    assert business.id == "business"
    assert business.greeting_style == "formal"
    assert "internal budget" in business.check_disclosure_safety(
        "Our internal budget is flexible."
    )


def test_custom_persona_json_and_validation(tmp_path: Path):
    custom_path = tmp_path / "concierge.json"
    custom_path.write_text(
        json.dumps(
            {
                "id": "concierge",
                "label": "Travel Concierge",
                "tone": "calm, attentive",
                "blocked_phrases": ["passport"],
                "max_sentences_per_turn": 3,
                "system_prompt_template": "Check {item} in {lang} (max {max_sentences}).",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_persona(custom_path, allowed_dir=tmp_path)
    assert loaded.id == "concierge"
    assert loaded.max_sentences_per_turn == 3
    assert loaded.check_disclosure_safety("Here is the passport.") == ["passport"]

    inline = load_persona({"id": "inline_test", "label": "Inline"})
    assert inline.id == "inline_test"

    with pytest.raises(ValueError, match="Unknown persona"):
        load_persona("nonexistent_persona_name")

    with pytest.raises(ValueError, match="disabled"):
        load_persona(custom_path)

    with pytest.raises(FileNotFoundError):
        load_persona(tmp_path / "missing.json", allowed_dir=tmp_path)


def test_persona_path_traversal_and_symlink_escape_rejected(tmp_path: Path):
    allowed = tmp_path / "personas"
    allowed.mkdir()
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps({"id": "secret"}), encoding="utf-8")

    # Traversal and arbitrary paths blocked by default and with allowed_dir.
    with pytest.raises(ValueError, match="Unknown persona"):
        load_persona("../../etc/passwd")
    with pytest.raises(ValueError, match="Unknown persona"):
        load_persona(str(outside))
    with pytest.raises(ValueError, match="traversal"):
        load_persona("../secret.json", allowed_dir=allowed)
    with pytest.raises(ValueError, match="traversal"):
        load_persona("../../etc/passwd", allowed_dir=allowed)
    with pytest.raises(ValueError, match="\\.json"):
        load_persona("notes.txt", allowed_dir=allowed)
    with pytest.raises(ValueError, match="escapes allowed directory"):
        load_persona(str(outside), allowed_dir=allowed)

    # Symlink escaping allowed_dir must be rejected.
    escape_link = allowed / "escape.json"
    escape_link.symlink_to(outside)
    with pytest.raises(ValueError, match="escapes allowed directory"):
        load_persona("escape.json", allowed_dir=allowed)

    # MCP server tool surface rejects traversal, absolute paths, and unknown IDs.
    server = VoiceInquiryMcpServer()
    for bad_persona in ("../../etc/passwd", str(outside), "unknown_id"):
        with pytest.raises(ValueError, match="Unknown persona"):
            server.call_tool(
                "call_and_inquire",
                {
                    "target_number": "+1-555-0100",
                    "item": "Test Item",
                    "persona": bad_persona,
                    "dry_run": True,
                },
            )


def test_persona_switching_wired_in_sandbox_and_mcp():
    res_personal = run_sandbox_call(
        target_number="+1-555-0100",
        item="Coffee Beans",
        persona="personal",
        dry_run=True,
    )
    assert res_personal.persona == "personal"

    server = VoiceInquiryMcpServer()
    out = server.call_tool(
        "call_and_inquire",
        {
            "target_number": "+1-555-0100",
            "item": "Printer Toner",
            "persona": "business",
            "dry_run": True,
        },
    )
    assert out["persona"] == "business"
    policies = server.call_tool("list_policies", {})
    assert any(p["id"] == "business" for p in policies["persona_packs"])


def test_business_persona_confidentiality_redaction_in_sandbox():
    business = load_persona("business")
    sanitized, matched = business.redact_blocked_phrases(
        "Our INTERNAL BUDGET is flexible and this is under NDA."
    )
    assert "internal budget" in [m.lower() for m in matched]
    assert "nda" in [m.lower() for m in matched]
    assert "internal budget" not in sanitized.lower()
    assert "nda" not in sanitized.lower()
    assert "[REDACTED]" in sanitized

    result = run_sandbox_call(
        target_number="+1-555-0100",
        item="server rack (internal budget approved)",
        persona="business",
        dry_run=True,
    )
    assert result.persona == "business"
    agent_turns = [t.text for t in result.transcript if t.speaker == "agent"]
    assert all("internal budget" not in text.lower() for text in agent_turns)
    assert any("[REDACTED]" in text for text in agent_turns)
    assert any("[CONFIDENTIALITY]" in t.text for t in result.transcript if t.speaker == "system")
