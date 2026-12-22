import pytest

from voice_inquiry_mcp.judge_line import (
    JUDGE_MAX_CALL_SECONDS,
    JudgeLanguageMenu,
    JudgeLineConfig,
    JudgeLineGuard,
    LoopbackInquiryFlow,
    LoopbackStage,
    caller_from_sip_attributes,
    is_outbound_caller,
    route_inbound_call,
)
from voice_inquiry_mcp.models import EtiquetteState, InquiryStatus
from judge_fakes import tool_answer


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


def test_loopback_flow_navigates_ivr_hold_answers_and_hangs_up_after_gate():
    cfg = JudgeLineConfig(
        live_mode=True,
        item="Trail Shoes",
        store_name="Demo Store",
        hold_hours=2,
    )
    flow = LoopbackInquiryFlow(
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

    answer = "Yes, we have it in stock and we can hold one for two hours."
    summary = flow.observe_callee_text(
        answer,
        tool_result=tool_answer(
            "confirmed", "agreed", evidence_quote=answer
        ),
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
        config=JudgeLineConfig(live_mode=True, item="Trail Shoes"),
        target_number="+15550100",
    )
    flow.start()
    flow.observe_callee_text("Welcome to Demo Store. Press 1 for store inventory.")
    flow.observe_callee_text("Press 2 to speak with product staff, or 0 for operator.")
    flow.observe_callee_text("Please hold while we connect you. [hold music]")
    flow.observe_callee_text("Hello, this is Demo Store speaking.")
    answer = "Yes, we have it in stock and ready for pickup today."
    summary = flow.observe_callee_text(
        answer,
        tool_result=tool_answer("confirmed", "not_asked", evidence_quote=answer),
    )
    assert summary.prompt is not None
    assert "in stock" in summary.prompt.text
    assert "cannot hold" not in summary.prompt.text
    assert "can hold" not in summary.prompt.text
    assert summary.call_result is not None
    assert summary.call_result.status == InquiryStatus.CONFIRMED


def test_loopback_flow_records_sip_failure_without_redial():
    flow = LoopbackInquiryFlow(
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
