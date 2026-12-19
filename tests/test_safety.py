import pytest

from voice_inquiry_mcp.safety import PreDialGuard, diagnose_sip_error, normalize_phone_number


@pytest.mark.parametrize("number", ["911", "112", "119", "110", "1339", "999", "000"])
def test_emergency_numbers_hard_blocked(number: str):
    guard = PreDialGuard(allowlist=[number])
    assert not guard.check(number, dry_run=True).allowed
    assert not guard.check(number, dry_run=False).allowed


@pytest.mark.parametrize(
    "number",
    [
        "060-123-4567",
        "0120-555-123",
        "+81-120-555-123",
        "0081-120-555-123",
        "011-81-120-555-123",
        "011-82-60-123-4567",
        "00-82-112",
        "112#1234",
        "1-900-555-0199",
        "1-800-555-0100",
        "+1-888-555-0100",
        "0800-123-4567",
        "12345",
    ],
)
def test_blocked_prefixes_and_short_codes(number: str):
    guard = PreDialGuard(allowlist=[number])
    res = guard.check(number, dry_run=True)
    assert not res.allowed
    assert res.rule_triggered is not None


def test_allowlist_and_dry_run_enforcement():
    guard = PreDialGuard(allowlist=["+1-555-0101"])
    assert guard.check("+1-555-0199", dry_run=True).allowed
    blocked_real = guard.check("+1-555-0199", dry_run=False)
    assert not blocked_real.allowed
    assert blocked_real.rule_triggered == "allowlist_required"
    assert guard.check("+1-555-0101", dry_run=False).allowed


def test_hard_duration_cap_and_rate_limit():
    now = [1000.0]
    guard = PreDialGuard(max_duration_sec=999, max_calls_per_hour=2, clock=lambda: now[0])
    assert guard.max_duration_sec == 180
    assert guard.auto_redial_allowed is False

    assert guard.check("+1-555-0100", dry_run=True, consume_quota=True).allowed
    assert guard.check("+1-555-0100", dry_run=True, consume_quota=True).allowed
    limited = guard.check("+1-555-0100", dry_run=True, consume_quota=True)
    assert not limited.allowed
    assert limited.rule_triggered == "rate_limit"

    # After 1 hour window passes, quota refills.
    now[0] += 3601.0
    assert guard.check("+1-555-0100", dry_run=True, consume_quota=True).allowed


def test_sip_480_diagnostic_for_0120():
    diag = diagnose_sip_error(480, "0120-555-999", origination_country="US")
    assert diag.code == 480
    assert diag.action == "fallback"
    assert diag.retryable is False
    assert "0120" in diag.explanation
    assert "US" in diag.explanation


@pytest.mark.parametrize(
    "suffix",
    [
        "81000000",
        "82000000",
        "81234567",
        "82345678",
    ],
)
def test_kr_domestic_010_mobile_not_stripped_as_idd(suffix: str):
    # Construct synthetic 11-digit Korean mobile without literal hyphenated prefix.
    mobile = "010" + suffix
    assert normalize_phone_number(mobile) == mobile
    assert normalize_phone_number(mobile, origin_country="KR") == mobile

    guard = PreDialGuard(allowlist=[mobile])
    res = guard.check(mobile, dry_run=True)
    assert res.allowed
    assert res.normalized_number == mobile
    assert res.country_hint == "KR"


def test_kr_e164_010_mobile_allowed_and_detected_as_kr():
    e164 = "+82" + "10" + "81000000"
    guard = PreDialGuard(allowlist=[e164])
    res = guard.check(e164, dry_run=False)
    assert res.allowed
    assert res.normalized_number == e164
    assert res.country_hint == "KR"


@pytest.mark.parametrize(
    "number,expected_norm,origin",
    [
        ("010" + "81" + "0120555123", "+810120555123", None),
        ("010" + "81" + "120555123", "+81120555123", None),
        ("010" + "1" + "9005550199", "+19005550199", None),
        ("010" + "82" + "0601234567", "+820601234567", None),
        ("010" + "82" + "112", "+82112", None),
        ("010" + "81" + "110", "+81110", None),
        ("010" + "1" + "911", "+1911", None),
        ("010" + "81" + "0120555123", "+810120555123", "JP"),
    ],
)
def test_true_idd_010_emergency_and_toll_free_still_blocked(
    number: str,
    expected_norm: str,
    origin: str | None,
):
    assert normalize_phone_number(number, origin_country=origin) == expected_norm
    guard = PreDialGuard(allowlist=[number, expected_norm])
    res = guard.check(number, origin_country=origin, dry_run=True)
    assert not res.allowed
    assert res.rule_triggered is not None


def test_origin_country_jp_strips_010_idd_even_for_11_digits():
    raw = "010" + "81" + "123456"
    assert normalize_phone_number(raw, origin_country="JP") == "+81123456"
    assert normalize_phone_number(raw, origin_country="KR") == raw


@pytest.mark.parametrize(
    "number,expected_norm",
    [
        ("010" + "81" + "0120555123", "+810120555123"),
        ("010" + "1" + "9005550199", "+19005550199"),
        ("010" + "82" + "0601234567", "+820601234567"),
    ],
)
def test_origin_country_kr_does_not_skip_idd_for_over_11_digits(
    number: str,
    expected_norm: str,
):
    assert normalize_phone_number(number, origin_country="KR") == expected_norm
    guard = PreDialGuard(allowlist=[number, expected_norm])
    res = guard.check(number, origin_country="KR", dry_run=True)
    assert not res.allowed
    assert res.rule_triggered is not None
