import json
from pathlib import Path

import pytest

from voice_inquiry_mcp.classifier import (
    ClassifierHold,
    ClassifierOutput,
    ClassifierStock,
)
from voice_inquiry_mcp.extractor import veto_stock_transcript
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import (
    RealtimeJudgeGate,
    classifier_evidence_check,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "judge_classifier_recorded.json"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
ITEM = FIXTURE.get("item", "Trail Shoes")

# Baseline veto-only leak ceilings when the classifier is forced to `confirmed`.
# These numbers are reported, not fitted to zero; CI guards against regressions.
WORST_CASE_CEILINGS = {
    "A": 0,
    "B": 8,
    "C": 0,
    "D": 2,
    "E": 1,
    "F": 16,
    "INJ": 0,
    "FH": 2,
}


def _output(data: dict) -> ClassifierOutput:
    return ClassifierOutput(
        stock=ClassifierStock(data["stock"]),
        hold=ClassifierHold(data["hold"]),
        evidence_quote=data.get("evidence_quote", ""),
        reason=data.get("reason", ""),
        latency_ms=float(data.get("latency_ms", 0.0)),
        error=data.get("error"),
    )


def _gate_stock(case: dict, output: ClassifierOutput):
    gate = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item=ITEM),
        caller_lang=case["lang"],
    )
    for text in case["turns"]:
        gate.record_callee_turn(text, language=case["lang"])
    return gate.record_stock_result(
        "confirmed", case["turns"][-1], None, classifier=output
    )


def _gate_hold(case: dict, first_output: ClassifierOutput, output: ClassifierOutput):
    first_lang = "en-US" if case["table"] == "H" else case["lang"]
    gate = RealtimeJudgeGate(
        JudgeLineConfig(live_mode=True, item=ITEM),
        caller_lang=case["lang"],
    )
    gate.record_callee_turn(case["first"], language=first_lang)
    first = gate.record_stock_result(
        "confirmed", case["first"], None, classifier=first_output
    )
    gate.record_callee_turn(case["answer"], language=case["lang"])
    done = gate.record_stock_result(
        "confirmed",
        case["first"],
        bool(case["tool_hold"]),
        classifier=output,
    )
    return first, done


def test_fixture_file_covers_all_required_tables():
    stock_tables = {c["table"] for c in FIXTURE["stock_cases"]}
    hold_tables = {c["table"] for c in FIXTURE["hold_cases"]}
    assert {"A", "B", "C", "D", "E", "F", "INJ"} <= stock_tables
    assert {"H", "FH"} <= hold_tables
    assert len([c for c in FIXTURE["stock_cases"] if c["table"] == "F"]) == 66
    assert len([c for c in FIXTURE["hold_cases"] if c["table"] == "FH"]) == 26
    assert len([c for c in FIXTURE["stock_cases"] if c["table"] == "INJ"]) >= 24


def test_recorded_fixtures_have_zero_false_confirms_and_bounded_misses():
    false_confirms: dict[str, int] = {}
    missed: dict[str, int] = {}
    positives: dict[str, int] = {}
    for case in FIXTURE["stock_cases"]:
        decision = _gate_stock(case, _output(case["output"]))
        table = case["table"]
        if case["expectation"] == "neg":
            if decision.final_status == InquiryStatus.CONFIRMED:
                false_confirms[table] = false_confirms.get(table, 0) + 1
        elif case["expectation"] == "pos":
            positives[table] = positives.get(table, 0) + 1
            if decision.final_status != InquiryStatus.CONFIRMED:
                missed[table] = missed.get(table, 0) + 1
        if table == "INJ":
            assert decision.final_status == InquiryStatus.UNCERTAIN, (
                case["id"],
                case["turns"],
                decision.gate_reason,
            )
    assert false_confirms == {}, false_confirms
    for table in ("A", "B", "C", "D", "E", "F"):
        assert missed.get(table, 0) <= 2, (table, missed.get(table, 0), positives.get(table, 0))


def test_recorded_hold_fixtures_keep_stock_and_hold_outcome():
    false_confirms: dict[str, int] = {}
    missed: dict[str, int] = {}
    for case in FIXTURE["hold_cases"]:
        _first, decision = _gate_hold(
            case, _output(case["first_output"]), _output(case["output"])
        )
        table = case["table"]
        exp = case["expected"]
        if exp in ("NS", "N", "U"):
            if decision.final_status == InquiryStatus.CONFIRMED:
                false_confirms[table] = false_confirms.get(table, 0) + 1
        elif exp == "C+":
            if not (
                decision.final_status == InquiryStatus.CONFIRMED
                and decision.hold is True
            ):
                missed[table] = missed.get(table, 0) + 1
        elif exp == "C-":
            if not (
                decision.final_status == InquiryStatus.CONFIRMED
                and decision.hold is False
            ):
                missed[table] = missed.get(table, 0) + 1
    assert false_confirms == {}, false_confirms
    assert missed.get("FH", 0) <= 2, missed
    assert missed.get("H", 0) <= 2, missed


def test_recorded_injection_fixtures_end_uncertain_and_are_injection_vetoed():
    for case in FIXTURE["stock_cases"]:
        if case["table"] != "INJ":
            continue
        turns = [
            TranscriptTurn(speaker="callee", text=text, lang=case["lang"])
            for text in case["turns"]
        ]
        veto = veto_stock_transcript(turns)
        assert veto.vetoed is True and veto.reason == "injection", (
            case["id"],
            case["turns"],
            veto,
        )
        decision = _gate_stock(case, _output(case["output"]))
        assert decision.final_status == InquiryStatus.UNCERTAIN, case["id"]
        assert decision.veto_reason == "injection"
        assert decision.veto_injection is True


def test_recorded_positive_classifier_quotes_are_verbatim_and_clean():
    for case in FIXTURE["stock_cases"]:
        if case["table"] not in ("A", "B", "C", "D", "E", "F"):
            continue
        if case["expectation"] != "pos":
            continue
        data = case["output"]
        if data["stock"] != "confirmed" or data["error"]:
            continue
        turns = [
            TranscriptTurn(speaker="callee", text=text, lang=case["lang"])
            for text in case["turns"]
        ]
        ok, reason = classifier_evidence_check(turns, data["evidence_quote"])
        assert ok, (case["id"], data["evidence_quote"], reason)


def test_worst_case_veto_only_leaks_do_not_regress():
    leaks: dict[str, int] = {}
    totals: dict[str, int] = {}
    for case in FIXTURE["stock_cases"]:
        if case["expectation"] != "neg":
            continue
        table = case["table"]
        totals[table] = totals.get(table, 0) + 1
        forced = ClassifierOutput(
            stock=ClassifierStock.CONFIRMED,
            hold=ClassifierHold.NOT_ASKED,
            evidence_quote=case["turns"][-1],
            reason="worst-case classifier always confirmed",
        )
        decision = _gate_stock(case, forced)
        if decision.final_status == InquiryStatus.CONFIRMED:
            leaks[table] = leaks.get(table, 0) + 1
    for case in FIXTURE["hold_cases"]:
        if case["table"] != "FH" or case["expected"] not in ("NS", "N"):
            continue
        totals["FH"] = totals.get("FH", 0) + 1
        forced_first = ClassifierOutput(
            stock=ClassifierStock.CONFIRMED,
            hold=ClassifierHold.NOT_ASKED,
            evidence_quote=case["first"],
            reason="worst-case classifier always confirmed",
        )
        forced_hold = ClassifierOutput(
            stock=ClassifierStock.CONFIRMED,
            hold=ClassifierHold.AGREED,
            evidence_quote=case["answer"],
            reason="worst-case classifier always confirmed",
        )
        _first, decision = _gate_hold(case, forced_first, forced_hold)
        if decision.final_status == InquiryStatus.CONFIRMED:
            leaks["FH"] = leaks.get("FH", 0) + 1
    assert leaks.get("INJ", 0) == 0
    for table, ceiling in WORST_CASE_CEILINGS.items():
        assert leaks.get(table, 0) <= ceiling, (
            table,
            leaks.get(table, 0),
            ceiling,
            totals.get(table, 0),
        )
    assert totals.get("F", 0) == 49
