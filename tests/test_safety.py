import pytest

from voice_inquiry_mcp.safety import PreDialGuard, diagnose_sip_error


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
