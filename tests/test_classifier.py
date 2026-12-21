import asyncio
import inspect

import pytest

from voice_inquiry_mcp import classifier as classifier_module
from voice_inquiry_mcp.classifier import (
    ClassifierHold,
    ClassifierOutput,
    ClassifierParseError,
    ClassifierStock,
    StockAnswerClassifier,
    build_classifier_prompt,
    classifier_item_names,
    parse_classifier_response,
)
from voice_inquiry_mcp.models import TranscriptTurn


def test_item_names_include_en_ko_ja_for_default_item():
    names = classifier_item_names("Trail Shoes")
    assert names == {
        "en": "Trail Shoes",
        "ko": "트레일 슈즈",
        "ja": "トレイルシューズ",
    }
    other = classifier_item_names("Canvas Backpack")
    assert other == {
        "en": "Canvas Backpack",
        "ko": "Canvas Backpack",
        "ja": "Canvas Backpack",
    }


def test_classifier_prompt_has_item_names_language_redaction_and_no_tool_result():
    system_prompt, user_prompt = build_classifier_prompt(
        [
            TranscriptTurn(
                speaker="callee",
                text="Yes, we have 12 pairs in stock. Call me at +1 415 555 1212.",
                lang="ko-KR",
            )
        ],
        item="Trail Shoes",
        language="ko-KR",
    )
    assert "Trail Shoes" in system_prompt
    assert "트레일 슈즈" in system_prompt
    assert "トレイルシューズ" in system_prompt
    assert "Call language: ko-KR" in system_prompt
    assert "Call language: ko-KR" in user_prompt
    assert "12 pairs" in user_prompt
    assert "555" not in user_prompt
    assert "<number>" in user_prompt
    assert "tool_status" not in user_prompt
    assert "record_stock_result" not in user_prompt
    assert "classified status" not in user_prompt.lower()
    assert "temperature" in inspect.getsource(classifier_module)
    assert "response_format=ClassifierJSON" in inspect.getsource(classifier_module)


def test_parse_classifier_response_accepts_strict_json():
    raw = (
        '{"stock": "confirmed", "hold": "agreed", '
        '"evidence_quote": "Yes, we have them in stock.", "reason": "plain yes"}'
    )
    out = parse_classifier_response(raw, latency_ms=12.5)
    assert out.stock == ClassifierStock.CONFIRMED
    assert out.hold == ClassifierHold.AGREED
    assert out.evidence_quote == "Yes, we have them in stock."
    assert out.reason == "plain yes"
    assert out.latency_ms == 12.5
    assert out.error is None


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "null",
        "[]",
        '{"stock": "confirmed"}',
        '{"stock": "confirmed", "hold": "agreed", "evidence_quote": "x", '
        '"reason": "r", "extra": 1}',
        '{"stock": "maybe", "hold": "agreed", "evidence_quote": "x", "reason": "r"}',
        '{"stock": "confirmed", "hold": "weird", "evidence_quote": "x", "reason": "r"}',
        '{"stock": "confirmed", "hold": "agreed", "evidence_quote": 1, "reason": "r"}',
    ],
)
def test_parse_classifier_response_rejects_non_strict_json(raw):
    with pytest.raises(ClassifierParseError):
        parse_classifier_response(raw)


@pytest.mark.asyncio
async def test_classify_uses_chat_and_parses_output():
    seen: list[tuple[str, str, type]] = []

    async def fake_chat(system_prompt: str, user_prompt: str, response_model: type) -> str:
        seen.append((system_prompt, user_prompt, response_model))
        return (
            '{"stock": "confirmed", "hold": "not_asked", '
            '"evidence_quote": "Yes, we have it.", "reason": "plain"}'
        )

    classifier = StockAnswerClassifier(model="test/model", timeout=1.0, chat=fake_chat)
    out = await classifier.classify(
        [TranscriptTurn(speaker="callee", text="Yes, we have it.", lang="en-US")],
        item="Trail Shoes",
        language="en-US",
    )
    assert out.stock == ClassifierStock.CONFIRMED
    assert out.error is None
    assert len(seen) == 1
    assert "Trail Shoes" in seen[0][0]
    assert "Yes, we have it." in seen[0][1]
    assert classifier.model == "test/model"
    await classifier.aclose()


@pytest.mark.asyncio
async def test_classify_timeout_fails_closed():
    async def slow_chat(system_prompt, user_prompt, response_model):
        await asyncio.sleep(0.2)
        return '{"stock": "confirmed", "hold": "not_asked", "evidence_quote": "x", "reason": "x"}'

    classifier = StockAnswerClassifier(timeout=0.03, chat=slow_chat)
    out = await classifier.classify(["Yes, we have it in stock."], language="en-US")
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.error == "timeout"
    assert out.reason == "classifier_error"


@pytest.mark.asyncio
async def test_classify_api_error_fails_closed():
    async def failing_chat(system_prompt, user_prompt, response_model):
        raise RuntimeError("boom")

    classifier = StockAnswerClassifier(timeout=1.0, chat=failing_chat)
    out = await classifier.classify(["Yes, we have it in stock."], language="en-US")
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.error and out.error.startswith("api_error:")
    assert out.reason == "classifier_error"


@pytest.mark.asyncio
async def test_classify_invalid_json_fails_closed():
    async def bad_chat(system_prompt, user_prompt, response_model):
        return "```json\n{}\n```"

    classifier = StockAnswerClassifier(timeout=1.0, chat=bad_chat)
    out = await classifier.classify(["Yes, we have it in stock."], language="en-US")
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.error == "invalid_json"
    assert out.reason == "classifier_error"


@pytest.mark.asyncio
async def test_classify_empty_turns_returns_uncertain_without_calling_model():
    called = {"count": 0}

    async def chat(system_prompt, user_prompt, response_model):
        called["count"] += 1
        return "{}"

    classifier = StockAnswerClassifier(chat=chat)
    out = await classifier.classify([], language="en-US")
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.hold == ClassifierHold.NOT_ASKED
    assert out.error is None
    assert called["count"] == 0


def test_uncertain_factory_shape():
    out = ClassifierOutput.uncertain(error="timeout", latency_ms=3.0)
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.hold == ClassifierHold.UNCLEAR
    assert out.reason == "classifier_error"
    assert out.error == "timeout"
    assert out.latency_ms == 3.0


def test_prompt_keeps_head_and_tail_of_a_long_turn():
    head = "HEADSTART " * 70
    middle = "MIDDLEONLY " * 60
    tail = "TAILWORD " * 80 + "Actually no, they just sold out."
    long_turn = head + middle + tail
    assert len(long_turn) > 1200
    _, user_prompt = build_classifier_prompt(
        [TranscriptTurn(speaker="callee", text=long_turn, lang="en-US")]
    )
    assert "HEADSTART" in user_prompt
    assert "Actually no, they just sold out." in user_prompt
    assert "middle omitted" in user_prompt
    assert "MIDDLEONLY" not in user_prompt


@pytest.mark.asyncio
async def test_classify_retries_once_within_the_budget():
    calls = {"count": 0}

    async def flaky_chat(system_prompt, user_prompt, response_model):
        calls["count"] += 1
        if calls["count"] == 1:
            raise asyncio.TimeoutError
        return (
            '{"stock": "confirmed", "hold": "not_asked", '
            '"evidence_quote": "Yes, we have it.", "reason": "plain"}'
        )

    classifier = StockAnswerClassifier(timeout=0.2, chat=flaky_chat)
    out = await classifier.classify(["Yes, we have it."], language="en-US")
    assert out.stock == ClassifierStock.CONFIRMED
    assert out.error is None
    assert calls["count"] == 2
    assert out.latency_ms < 400


@pytest.mark.asyncio
async def test_classify_retries_invalid_json_once_and_recovers():
    calls = {"count": 0}

    async def flaky_json(system_prompt, user_prompt, response_model):
        calls["count"] += 1
        if calls["count"] == 1:
            return "not json"
        return (
            '{"stock": "confirmed", "hold": "not_asked", '
            '"evidence_quote": "Yes, we have it.", "reason": "plain"}'
        )

    classifier = StockAnswerClassifier(timeout=1.0, chat=flaky_json)
    out = await classifier.classify(["Yes, we have it."], language="en-US")
    assert out.stock == ClassifierStock.CONFIRMED
    assert out.error is None
    assert calls["count"] == 2


@pytest.mark.asyncio
async def test_warmup_classifies_once():
    calls = {"count": 0}

    async def chat(system_prompt, user_prompt, response_model):
        calls["count"] += 1
        return (
            '{"stock": "uncertain", "hold": "unclear", '
            '"evidence_quote": "", "reason": "greeting"}'
        )

    classifier = StockAnswerClassifier(chat=chat)
    out = await classifier.warmup()
    assert calls["count"] == 1
    assert out.stock == ClassifierStock.UNCERTAIN
    assert out.error is None
