import pytest

from voice_inquiry_mcp.judge_line import (
    JUDGE_MAX_CALL_SECONDS,
    JudgeLanguageMenu,
    JudgeLineConfig,
    JudgeLineFlow,
    JudgeLineGuard,
    JudgeStage,
    LoopbackInquiryFlow,
    LoopbackStage,
    caller_from_sip_attributes,
    is_outbound_caller,
    route_inbound_call,
)
from voice_inquiry_mcp.models import EtiquetteState, InquiryStatus
from judge_fakes import recorded_classifier


def test_route_inbound_call_and_sip_caller_attribute():
    assert route_inbound_call("+1-555-0100", "+15550100") == "sandbox_ivr"
    assert route_inbound_call("+1 (555) 0199", "+15550100") == "judge"
    assert route_inbound_call("", "+15550100") == "judge"
    assert route_inbound_call("+15550199", "") == "judge"
    assert is_outbound_caller("+15550100", "+1 555-0100")

    attrs = {"sip.phoneNumber": "+1-555-0199", "sip.trunkPhoneNumber": "+15550100"}
    assert caller_from_sip_attributes(attrs) == "+1-555-0199"
    assert caller_from_sip_attributes({"sip.callerNumber": "+15550100"}) == "+15550100"
    assert caller_from_sip_attributes({}) == ""
    assert caller_from_sip_attributes(None) == ""


def test_config_defaults_to_dry_run_and_clamps_caps(monkeypatch: pytest.MonkeyPatch):
    for name in (
        "JUDGE_LINE_LIVE_MODE",
        "JUDGE_LINE_OUTBOUND_NUMBER",
        "JUDGE_LINE_NUMBER",
        "JUDGE_LINE_MAX_CALL_SECONDS",
        "JUDGE_LINE_PER_CALLER_DAILY_LIMIT",
        "JUDGE_LINE_GLOBAL_DAILY_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = JudgeLineConfig.from_env()
    assert cfg.live_mode is False
    assert cfg.max_call_seconds == JUDGE_MAX_CALL_SECONDS == 300
    assert cfg.per_caller_daily_limit == 3
    assert cfg.global_daily_limit == 40
    assert cfg.outbound_number == ""
    assert cfg.language_menu_timeout_sec == 3.0

    clamped = JudgeLineConfig(max_call_seconds=999, hold_hours=99)
    assert clamped.max_call_seconds == 300
    assert clamped.hold_hours == 24
    assert JudgeLineConfig(max_call_seconds=0).max_call_seconds == 300

    monkeypatch.setenv("JUDGE_LINE_LIVE_MODE", "true")
    monkeypatch.setenv("JUDGE_LINE_OUTBOUND_NUMBER", "+15550100")
    monkeypatch.setenv("JUDGE_LINE_ITEM", "Canvas Backpack")
    assert JudgeLineConfig.from_env().live_mode is True
    assert JudgeLineConfig.from_env().item == "Canvas Backpack"


def test_guard_daily_limits_and_day_rollover():
    now = [1_700_000_000.0]
    cfg = JudgeLineConfig(
        live_mode=True,
        per_caller_daily_limit=2,
        global_daily_limit=10,
    )
    guard = JudgeLineGuard(cfg, clock=lambda: now[0])

    first = guard.authorize_inbound("+15550101")
    assert first.allowed is True
    assert first.caller_today_count == 1
    assert first.call_deadline_sec == now[0] + 300
    assert first.outbound_allowed is False
    assert guard.authorize_inbound("+15550101").allowed is True
    blocked = guard.authorize_inbound("+15550101")
    assert blocked.allowed is False
    assert blocked.reason == "per_caller_daily_limit"
    assert blocked.outbound_allowed is False
    assert guard.remaining_for_caller("+15550101") == 0

    assert guard.authorize_inbound("+15550102").allowed is True
    assert guard.global_count() == 3
    now[0] += 86_400.0
    assert guard.counts_for_caller("+15550101") == 0
    assert guard.global_count() == 0
    assert guard.authorize_inbound("+15550101").allowed is True

    missing = guard.authorize_inbound("")
    assert missing.allowed is False
    assert missing.reason == "missing_caller_number"


def test_guard_global_daily_cap_and_five_minute_cap():
    now = [1_700_000_000.0]
    cfg = JudgeLineConfig(
        live_mode=True,
        per_caller_daily_limit=5,
        global_daily_limit=2,
        max_call_seconds=999,
    )
    guard = JudgeLineGuard(cfg, clock=lambda: now[0])
    assert guard.max_call_seconds == 300
    assert guard.authorize_inbound("+15550101").allowed is True
    assert guard.authorize_inbound("+15550102").allowed is True
    denied = guard.authorize_inbound("+15550103")
    assert denied.allowed is False
    assert denied.reason == "global_daily_limit"
    assert guard.remaining_global() == 0


def test_language_menu_digits_timeout_and_invalid():
    menu = JudgeLanguageMenu()
    assert menu.resolve("1").lang == "en-US"
    assert menu.resolve("2").lang == "ko-KR"
    assert menu.resolve("3").lang == "ja-JP"
    timeout = menu.resolve(None)
    assert timeout.lang == "en-US"
    assert timeout.timed_out is True
    assert timeout.selected is False
    invalid = menu.resolve("9")
    assert invalid.lang == "en-US"
    assert invalid.invalid is True
    assert invalid.selected is False


def test_judge_flow_confirmed_summary_farewell_and_courtesy_gate():
    cfg = JudgeLineConfig(
        live_mode=True,
        item="Trail Shoes",
        store_name="Demo Store",
        hold_hours=2,
    )
    flow = JudgeLineFlow(classifier=recorded_classifier, caller_number="+15550199", config=cfg, authorized=True)
    menu = flow.start()
    assert menu.kind == "language_menu"
    ask_item = flow.choose_language("1")
    assert ask_item.kind == "ask_item"
    assert "Trail Shoes" in ask_item.text

    ask_hold = flow.handle_callee_text(
        "Yes, we have it in stock and ready for pickup today."
    )
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert ask_hold.prompt is not None
    assert ask_hold.prompt.kind == "ask_hold"

    summary = flow.handle_callee_text("Yes, we can hold one for two hours.")
    assert summary.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.prompt is not None
    assert summary.prompt.kind == "summary"
    assert summary.prompt.text.count(".") == 1
    assert "Trail Shoes" in summary.prompt.text
    assert "in stock" in summary.prompt.text
    assert "two hours" in summary.prompt.text
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.call_result.evidence_quote == (
        "Yes, we have it in stock and ready for pickup today."
    )
    assert summary.call_result.dry_run is False
    assert summary.call_result.ivr_path == []

    farewell = flow.on_summary_playback_completed()
    assert farewell.kind == "farewell"
    assert "thank you" in farewell.text.lower()
    decision = flow.on_farewell_playback_completed()
    assert decision.allowed is True
    assert decision.state == EtiquetteState.READY_TO_HANGUP
    assert decision.wait_sec == 1.0
    assert flow.stage == JudgeStage.ENDED
    assert flow.call_result is not None
    assert flow.call_result.etiquette_verified is True
    assert flow.call_result.etiquette_state == EtiquetteState.READY_TO_HANGUP


def test_judge_flow_denied_skips_hold_and_defaults_to_dry_run():
    flow = JudgeLineFlow(classifier=recorded_classifier, caller_number="+15550199", authorized=True)
    flow.start()
    flow.choose_language("1")
    summary = flow.handle_callee_text("Sorry, that item is currently sold out.")
    assert summary.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.prompt is not None
    assert "does not have" in summary.prompt.text
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.DENIED
    assert summary.call_result.follow_up_needed is False
    assert summary.call_result.dry_run is True


def test_judge_flow_uncertain_after_honest_uncertainty():
    flow = JudgeLineFlow(classifier=recorded_classifier, caller_number="+15550199", authorized=True)
    flow.start()
    flow.choose_language("1")
    summary = flow.handle_callee_text("I'm not sure, let me check later and call back.")
    assert summary.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.UNCERTAIN
    assert summary.call_result.follow_up_needed is True
    assert summary.call_result.confidence <= 0.45
    assert summary.prompt is not None
    assert "uncertain" in summary.prompt.text.lower()


def test_judge_flow_hold_suppresses_speech_and_resumes_question():
    flow = JudgeLineFlow(classifier=recorded_classifier, caller_number="+15550199", authorized=True)
    flow.start()
    flow.choose_language("1")
    flow.handle_callee_text("Yes, we have it in stock and ready for pickup today.")
    hold = flow.handle_callee_text("Please hold the line. [hold music]")
    assert hold.suppress_speech is True
    assert hold.prompt is None
    assert hold.stage == JudgeStage.AWAIT_HOLD_ANSWER

    resumed = flow.handle_callee_text("Hello, how can I help you?")
    assert resumed.resumed is True
    assert resumed.suppress_speech is False
    assert resumed.prompt is not None
    assert resumed.prompt.kind == "ask_hold"
    assert resumed.prompt.text == flow.script.ask_hold

    summary = flow.handle_callee_text("Yes, we can hold it for two hours.")
    assert summary.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED


def test_judge_flow_greeting_reprompts_once_then_extracts():
    flow = JudgeLineFlow(classifier=recorded_classifier, caller_number="+15550199", authorized=True)
    flow.start()
    flow.choose_language("1")
    greeting = flow.handle_callee_text("Hello, this is Demo Store speaking.")
    assert greeting.reprompt is True
    assert greeting.prompt is not None
    assert greeting.prompt.kind == "ask_item"
    assert greeting.stage == JudgeStage.AWAIT_ITEM_ANSWER

    ask_hold = flow.handle_callee_text(
        "Yes, we have it in stock and ready for pickup today."
    )
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    final = flow.handle_callee_text("Yes, we can hold it for two hours.")
    assert final.call_result is not None
    assert final.call_result.status == InquiryStatus.CONFIRMED


@pytest.mark.parametrize(
    ("digit", "lang", "needle"),
    [
        ("1", "en-US", "in stock"),
        ("2", "ko-KR", "재고"),
        ("3", "ja-JP", "在庫"),
    ],
)
def test_judge_flow_selected_language_and_farewell(digit: str, lang: str, needle: str):
    flow = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    prompt = flow.choose_language(digit)
    assert flow.lang == lang
    assert prompt.lang == lang
    assert needle in prompt.text
    ask_hold = flow.handle_callee_text("Yes, we have it in stock.")
    assert ask_hold.prompt is not None
    flow.handle_callee_text("Yes, we can hold it.")
    farewell = flow.on_summary_playback_completed()
    assert farewell.lang == lang
    decision = flow.on_farewell_playback_completed()
    assert decision.allowed is True
    assert flow.call_result is not None
    assert flow.call_result.etiquette_verified is True


def test_judge_flow_blocked_call_uses_courtesy_gate_without_counting_extra():
    now = 1_700_000_000.0
    cfg = JudgeLineConfig(
        live_mode=True,
        per_caller_daily_limit=1,
        global_daily_limit=10,
    )
    guard = JudgeLineGuard(cfg, clock=lambda: now)
    first = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550101",
        config=cfg,
        guard=guard,
        clock=lambda: now,
    )
    assert first.start().kind == "language_menu"
    second = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550101",
        config=cfg,
        guard=guard,
        clock=lambda: now,
    )
    blocked = second.start()
    assert second.authorized is False
    assert second.stage == JudgeStage.BLOCKED
    assert blocked.kind == "blocked"
    assert "Thank you" in blocked.text
    assert second.call_result is None
    decision = second.on_blocked_playback_completed()
    assert decision.allowed is True
    assert second.stage == JudgeStage.ENDED
    assert guard.global_count() == 1


def test_judge_flow_remaining_time_and_expiry():
    now = [1_700_000_000.0]
    flow = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True, max_call_seconds=300),
        authorized=True,
        clock=lambda: now[0],
        start_time=now[0],
    )
    assert flow.remaining_seconds() == 300
    now[0] += 299.5
    assert flow.is_expired() is False
    now[0] += 0.5
    assert flow.is_expired() is True


def test_loopback_flow_navigates_ivr_hold_answers_and_hangs_up_after_gate():
    cfg = JudgeLineConfig(
        live_mode=True,
        item="Trail Shoes",
        store_name="Demo Store",
        hold_hours=2,
    )
    flow = LoopbackInquiryFlow(
        classifier=recorded_classifier,
        config=cfg,
        target_number="+15550100",
        clock=lambda: 1000.0,
        start_time=1000.0,
    )
    assert flow.start().stage == LoopbackStage.IVR_NAVIGATION

    first = flow.observe_callee_text(
        "Welcome to Demo Store. Press 1 for store inventory, or 2 for store hours."
    )
    assert first.dtmf_digit == "1"
    second = flow.observe_callee_text(
        "Press 2 to speak with product staff, or 0 for operator."
    )
    assert second.dtmf_digit == "2"
    assert [step.digit_sent for step in flow.ivr.path] == ["1", "2"]

    hold = flow.observe_callee_text(
        "Please hold while we connect you to an associate. [hold music]"
    )
    assert hold.stage == LoopbackStage.HOLD
    assert hold.suppress_speech is True

    resumed = flow.observe_callee_text(
        "Hello, this is Demo Store speaking. How can I help you today?"
    )
    assert resumed.stage == LoopbackStage.AWAIT_ANSWER
    assert resumed.resumed is True
    assert resumed.prompt is not None
    assert "in stock" in resumed.prompt.text
    assert "hold one" in resumed.prompt.text

    summary = flow.observe_callee_text(
        "Yes, we have it in stock and we can hold one for two hours."
    )
    assert summary.stage == LoopbackStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.call_result.ivr_path[0].digit_sent == "1"
    assert summary.call_result.ivr_path[1].digit_sent == "2"
    assert "can hold one for two hours" in summary.prompt.text

    farewell = flow.on_summary_playback_completed()
    assert farewell.kind == "farewell"
    decision = flow.on_farewell_playback_completed()
    assert decision.allowed is True
    assert decision.wait_sec == 1.0
    assert flow.stage == LoopbackStage.ENDED
    assert flow.call_result.etiquette_verified is True


def test_loopback_flow_does_not_claim_hold_without_hold_words():
    flow = LoopbackInquiryFlow(
        classifier=recorded_classifier,
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow.start()
    flow.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow.observe_callee_text("Please hold while we connect you. [hold music]")
    flow.observe_callee_text("Hello, this is Demo Store speaking.")
    summary = flow.observe_callee_text(
        "Yes, we have it in stock and ready for pickup today."
    )
    assert summary.prompt is not None
    assert "cannot hold one" in summary.prompt.text
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED


def test_loopback_flow_records_sip_failure_without_redial():
    flow = LoopbackInquiryFlow(
        classifier=recorded_classifier,
        config=JudgeLineConfig(live_mode=True),
        target_number="+15550100",
    )
    update = flow.record_sip_failure(480, "Temporarily Unavailable")
    assert update.stage == LoopbackStage.ENDED
    assert update.call_result is not None
    assert update.call_result.status == InquiryStatus.UNCERTAIN
    assert update.call_result.sip_status == 480
    assert update.call_result.sip_diagnostic is not None
    assert update.call_result.sip_diagnostic.action == "fallback"
    assert update.call_result.sip_diagnostic.retryable is False
    assert update.hangup is not None
    assert update.hangup.allowed is True


def test_guard_ledger_shared_across_guard_instances_and_rolls_day(tmp_path):
    path = tmp_path / "judge-guard.json"
    now = 1_700_000_000.0
    cfg = JudgeLineConfig(
        live_mode=True,
        per_caller_daily_limit=1,
        global_daily_limit=2,
    )
    first = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=path)
    second = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=path)
    assert first.initialize_ledger() is True

    assert first.authorize_inbound("+15550101").allowed is True
    ledger_text = path.read_text(encoding="utf-8")
    assert "15550101" not in ledger_text
    duplicate = second.authorize_inbound("+15550101")
    assert duplicate.allowed is False
    assert duplicate.reason == "per_caller_daily_limit"
    assert second.authorize_inbound("+15550102").allowed is True
    third = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=path)
    capped = third.authorize_inbound("+15550103")
    assert capped.allowed is False
    assert capped.reason == "global_daily_limit"
    assert third.global_count() == 2

    next_day = JudgeLineGuard(cfg, clock=lambda: now + 86_400.0, ledger_path=path)
    assert next_day.authorize_inbound("+15550101").allowed is True
    assert next_day.global_count() == 1


def test_guard_ledger_fails_closed_on_corrupt_missing_and_unwritable(tmp_path):
    now = 1_700_000_000.0
    cfg = JudgeLineConfig(live_mode=True, per_caller_daily_limit=2, global_daily_limit=4)

    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    corrupt = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=corrupt_path)
    corrupt_decision = corrupt.authorize_inbound("+15550101")
    assert corrupt_decision.allowed is False
    assert corrupt_decision.reason == "ledger_error"
    assert corrupt_path.read_text(encoding="utf-8") == "{not-json"
    assert corrupt.remaining_for_caller("+15550101") == 0
    assert corrupt.remaining_global() == 0

    missing_path = tmp_path / "missing.json"
    missing = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=missing_path)
    missing_decision = missing.authorize_inbound("+15550101")
    assert missing_decision.allowed is False
    assert missing_decision.reason == "ledger_error"
    assert missing_path.exists() is False
    assert missing.global_count() == 4
    assert missing.initialize_ledger() is True
    assert missing_path.exists() is True
    assert missing.authorize_inbound("+15550101").allowed is True

    unwritable = JudgeLineGuard(cfg, clock=lambda: now, ledger_path=tmp_path)
    unwritable_decision = unwritable.authorize_inbound("+15550101")
    assert unwritable_decision.allowed is False
    assert unwritable_decision.reason == "ledger_error"


def test_guard_normalizes_ten_digit_us_caller_keys_to_e164():
    now = 1_700_000_000.0
    cfg = JudgeLineConfig(live_mode=True, per_caller_daily_limit=1, global_daily_limit=5)
    guard = JudgeLineGuard(cfg, clock=lambda: now)
    assert guard.authorize_inbound("4155551212").allowed is True
    duplicate = guard.authorize_inbound("+14155551212")
    assert duplicate.allowed is False
    assert duplicate.reason == "per_caller_daily_limit"
    assert guard.counts_for_caller("4155551212") == 1
    assert guard.counts_for_caller("+1 (415) 555-1212") == 1


@pytest.mark.parametrize(
    ("digit", "hold_answer", "needle"),
    [
        ("2", "죄송하지만 보류는 안 됩니다.", "보류는 어렵습니다"),
        ("2", "보류 불가입니다.", "보류는 어렵습니다"),
        ("2", "보류해 드릴 수 없습니다.", "보류는 어렵습니다"),
        ("3", "お取り置きはいたしかねます。", "お取り置きは難しい"),
        ("3", "お取り置き不可です。", "お取り置きは難しい"),
    ],
)
def test_judge_flow_hold_negative_markers_ko_and_ja(digit, hold_answer, needle):
    flow = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True),
        authorized=True,
    )
    flow.start()
    flow.choose_language(digit)
    ask_hold = flow.handle_callee_text("Yes, we have it in stock and ready for pickup today.")
    assert ask_hold.prompt is not None
    summary = flow.handle_callee_text(hold_answer)
    assert summary.prompt is not None
    assert needle in summary.prompt.text
    assert summary.call_result is not None


def test_loopback_pre_dial_guard_allowlists_only_the_judge_number():
    from voice_inquiry_mcp.judge_voice import check_loopback_target

    cfg = JudgeLineConfig(live_mode=True, judge_number="+15550100")
    allowed = check_loopback_target(cfg, "+1-555-0100")
    assert allowed.allowed is True
    assert allowed.dry_run is False

    blocked = check_loopback_target(cfg, "+15550101")
    assert blocked.allowed is False
    assert blocked.rule_triggered == "allowlist_required"

    no_judge = check_loopback_target(
        JudgeLineConfig(live_mode=True, judge_number=""),
        "+15550100",
    )
    assert no_judge.allowed is False

    dry = check_loopback_target(cfg, "+15550100")
    dry_default = check_loopback_target(
        JudgeLineConfig(judge_number="+15550100"),
        "+15550100",
    )
    assert dry.allowed is True
    assert dry_default.dry_run is True

    assert JudgeLineConfig(silence_timeout_sec=1).silence_timeout_sec == 5
    assert JudgeLineConfig(silence_timeout_sec=999).silence_timeout_sec == 120
    assert JudgeLineConfig().silence_timeout_sec == 20


_REAL_CALL_TURN = (
    "I'm-- Oh, um, hi. Just, you know, calling on behalf of Bindlebutt as an AI assistant. "
    "I should mention this is strictly a test simulation, not a real store inquiry. "
    "But, um, for this test, yes, we have it in stock and ready for pickup today"
)


@pytest.mark.parametrize(
    "yes_answer",
    [
        "Yes",
        "Yes, we have it in stock and ready for pickup today.",
        _REAL_CALL_TURN,
    ],
)
def test_clear_yes_is_confirmed_and_flow_asks_hold(yes_answer: str):
    flow = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    ask_hold = flow.handle_callee_text(yes_answer)
    assert ask_hold.stage == JudgeStage.AWAIT_HOLD_ANSWER
    assert ask_hold.prompt is not None
    assert ask_hold.prompt.kind == "ask_hold"
    assert "hold one" in ask_hold.prompt.text
    assert ask_hold.call_result is None

    summary = flow.handle_callee_text("Yes, we can hold one for two hours.")
    assert summary.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED
    assert summary.prompt is not None
    assert "in stock" in summary.prompt.text
    assert "can hold one for two hours" in summary.prompt.text


@pytest.mark.parametrize(
    ("answer", "expected_status", "expect_hold"),
    [
        ("Sorry, that item is sold out.", InquiryStatus.DENIED, False),
        ("I think we have it in stock.", InquiryStatus.UNCERTAIN, False),
        ("Maybe next Tuesday we'll get a shipment.", InquiryStatus.UNCERTAIN, False),
    ],
)
def test_clear_no_and_hedge_skip_hold_step(
    answer: str,
    expected_status: InquiryStatus,
    expect_hold: bool,
):
    flow = JudgeLineFlow(
        classifier=recorded_classifier,
        caller_number="+15550199",
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        authorized=True,
    )
    flow.start()
    flow.choose_language("1")
    update = flow.handle_callee_text(answer)
    assert update.stage == JudgeStage.AWAIT_SUMMARY_PLAYBACK
    assert update.call_result is not None
    assert update.call_result.status == expected_status
    assert (update.prompt is not None and update.prompt.kind == "ask_hold") is expect_hold
    assert update.prompt is not None
    assert update.prompt.kind == "summary"
