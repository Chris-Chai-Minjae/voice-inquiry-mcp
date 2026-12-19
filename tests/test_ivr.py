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
