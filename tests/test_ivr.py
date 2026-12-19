from voice_inquiry_mcp.ivr import IvrNavigator
from voice_inquiry_mcp.models import IvrMode


def test_auto_two_stage_navigation_and_audit_log():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d1 = nav.next_step(
        "Welcome. Press 1 for inventory, press 2 for store hours.",
        timestamp_ms=1000,
    )
    d2 = nav.next_step(
        "Press 9 for billing, press 2 for operator.",
        timestamp_ms=2500,
    )
    assert d1.digit == "1"
    assert d2.digit == "2"
    assert len(nav.path) == 2
    assert nav.path[0].timestamp_ms == 1000
    assert nav.path[1].digit_sent == "2"
    assert nav.path[0].reason


def test_preset_and_guided_modes():
    preset = IvrNavigator(mode=IvrMode.PRESET, preset_digits=["1", "3"])
    assert preset.next_step("Stage 1").digit == "1"
    assert preset.next_step("Stage 2").digit == "3"
    assert preset.next_step("Stage 3").digit is None

    guided = IvrNavigator(mode=IvrMode.GUIDED)
    assert guided.next_step("Stage 1").digit is None
    step = guided.next_step("Stage 1", guided_digit="4", guided_reason="Operator chose 4")
    assert step.digit == "4"
    assert step.step is not None


def test_retry_cap_max_two():
    nav = IvrNavigator(mode=IvrMode.AUTO, max_retries=2)
    nav.next_step("Invalid input. Please try again.")
    nav.next_step("Invalid input. Please try again.")
    third = nav.next_step("Invalid input. Please try again.")
    assert third.digit is None
    assert third.escalated is True


def test_press_to_phrasing_matches_product_staff_over_operator_fallback():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step(
        "Press 2 to speak with product staff, or 0 for operator.",
        timestamp_ms=3000,
    )
    assert d.digit == "2"
    assert "product staff" in d.reason.lower()


def test_unpunctuated_english_multi_option_prompt_does_not_capture_second_clause():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("Press 2 to hear hours or 1 to speak with staff")
    assert d.digit == "1"
    assert "speak with staff" in d.reason.lower()
    assert "1 to speak" not in d.reason.lower()

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("Press 2 for store hours or press 1 for inventory")
    assert d2.digit == "1"
    assert "inventory" in d2.reason.lower()


def test_unpunctuated_korean_multi_option_prompts():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("1번 재고 확인 2번 영업시간 안내")
    assert d.digit == "1"
    assert "재고 확인" in d.reason

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("영업시간 안내는 2번 또는 재고 확인은 1번")
    assert d2.digit == "1"

    nav3 = IvrNavigator(mode=IvrMode.AUTO)
    d3 = nav3.next_step("영업시간 안내는 2번 상담원 연결은 0번")
    assert d3.digit == "0"


def test_unpunctuated_japanese_multi_option_prompts():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("1番 在庫確認 2番 営業時間")
    assert d.digit == "1"
    assert "在庫確認" in d.reason

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("営業時間は2番 在庫確認は1番")
    assert d2.digit == "1"

    nav3 = IvrNavigator(mode=IvrMode.AUTO)
    d3 = nav3.next_step("営業時間は2番 担当者は0番")
    assert d3.digit == "0"


def test_digit_first_greeting_prefix_is_ignored_for_ko_and_ja():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("안녕하세요 1번 재고 확인 2번 영업시간 안내")
    assert d.digit == "1"
    assert "재고 확인" in d.reason

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("안녕하세요 1번 영업시간 안내 2번 재고 확인")
    assert d2.digit == "2"
    assert "재고 확인" in d2.reason

    nav3 = IvrNavigator(mode=IvrMode.AUTO)
    d3 = nav3.next_step("こんにちは 1番 在庫確認 2番 営業時間")
    assert d3.digit == "1"
    assert "在庫確認" in d3.reason

    nav4 = IvrNavigator(mode=IvrMode.AUTO)
    d4 = nav4.next_step("こんにちは 1番 営業時間 2番 在庫確認")
    assert d4.digit == "2"
    assert "在庫確認" in d4.reason


def test_adversarial_ivr_prompts_parse_under_time_budget():
    import time

    prompts = [
        "a" * 5000 + " " * 2000 + "번",
        "a" * 5000 + " " * 2000 + "番",
        " " * 5000 + "1번 재고",
        " " * 5000 + "1番 在庫",
        "a" * 10000,
    ]
    for prompt in prompts:
        started = time.perf_counter()
        IvrNavigator(mode=IvrMode.AUTO).next_step(prompt)
        elapsed = time.perf_counter() - started
        assert elapsed < 0.05


def test_multi_digit_menu_numbers_do_not_yield_single_digit():
    for prompt in ("10번", "10番", "재고 확인은 10번", "在庫確認は10番"):
        nav = IvrNavigator(mode=IvrMode.AUTO)
        assert nav.next_step(prompt).digit is None


def test_unpunctuated_english_cross_clause_prompts():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("Press 2 to hear hours 1 to speak with staff")
    assert d.digit == "1"
    assert "speak with staff" in d.reason.lower()

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("Press 2 to hear hours and 1 to speak with staff")
    assert d2.digit == "1"
    assert "speak with staff" in d2.reason.lower()

    nav3 = IvrNavigator(mode=IvrMode.AUTO)
    d3 = nav3.next_step("For store hours press 2 for returns press 9")
    assert d3.digit == "2"
    assert "store hours" in d3.reason.lower()
    assert "returns" not in d3.reason.lower()


def test_fullwidth_punctuation_splits_clauses():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("Press 2 to hear hours！1 to speak with staff")
    assert d.digit == "1"

    nav2 = IvrNavigator(mode=IvrMode.AUTO)
    d2 = nav2.next_step("영업시간 안내는 2번；재고 확인은 1번")
    assert d2.digit == "1"

    nav3 = IvrNavigator(mode=IvrMode.AUTO)
    d3 = nav3.next_step("在庫確認は1番。担当者は2番")
    assert d3.digit == "1"


def test_r2_korean_pressing_verb_label_first_inventory_first():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("재고 문의는 1번 영업시간 안내는 2번을 눌러주세요")
    assert d.digit == "1"
    assert "재고" in d.reason


def test_r2_korean_pressing_verb_label_first_inventory_second():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("영업시간 안내는 2번 재고 확인은 1번을 눌러주세요")
    assert d.digit == "1"
    assert "재고 확인" in d.reason


def test_r2_japanese_pressing_verb_label_first_inventory_first():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("在庫確認は1番 営業時間は2番を押してください")
    assert d.digit == "1"
    assert "在庫確認" in d.reason


def test_r2_japanese_pressing_verb_label_first_inventory_second():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("営業時間は2番 在庫確認は1番を押してください")
    assert d.digit == "1"
    assert "在庫確認" in d.reason


def test_r2_english_and_inside_single_option():
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step("Press 1 for sales and inventory, press 2 for hours")
    assert d.digit == "1"
    assert "inventory" in d.reason.lower()


def test_r2_english_and_inside_label_keeps_both_options():
    from voice_inquiry_mcp.ivr import _extract_options

    prompt = "For hours and returns press 2, for inventory press 1"
    options = _extract_options(prompt)
    assert ("2", "hours and returns") in options
    assert ("1", "inventory") in options
    nav = IvrNavigator(mode=IvrMode.AUTO)
    d = nav.next_step(prompt)
    assert d.digit == "1"
    assert "inventory" in d.reason.lower()
