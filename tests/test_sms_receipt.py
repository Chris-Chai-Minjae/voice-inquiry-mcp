import pytest

from voice_inquiry_mcp.adapters.sms_receipt import (
    DEFAULT_MAX_SMS_LENGTH,
    SmsReceiptConfig,
    SmsReceiptSender,
    cap_sms_body,
)


def test_cap_sms_body_truncates_and_normalizes():
    long_text = "Line 1\n" + ("word " * 80)
    capped = cap_sms_body(long_text, max_length=160)
    assert len(capped) <= 160
    assert capped.endswith("...")
    assert "\n" not in capped


def test_sms_sender_requires_explicit_numbers():
    sender = SmsReceiptSender(config=SmsReceiptConfig(dry_run=True))
    with pytest.raises(ValueError, match="from_number"):
        sender.send("hello", to_number="+15550102")
    with pytest.raises(ValueError, match="to_number"):
        sender.send("hello", to_number="", from_number="+15550101")


def test_sms_sender_dry_run_default_never_calls_client():
    called = []

    def boom_factory(sid: str, token: str):
        called.append((sid, token))
        raise AssertionError("Client factory must not be called in dry_run mode")

    cfg = SmsReceiptConfig(
        account_sid="ACtest",
        auth_token="token",
        from_number="+15550101",
    )
    assert cfg.dry_run is True
    assert cfg.max_length == DEFAULT_MAX_SMS_LENGTH

    sender = SmsReceiptSender(config=cfg, client_factory=boom_factory)
    res = sender.send(
        "Voice Inquiry Receipt: Demo Store | CONFIRMED (90%) " + ("X" * 200),
        to_number="+15550102",
    )
    assert res.sent is False
    assert res.dry_run is True
    assert res.length <= 160
    assert res.from_number == "+15550101"
    assert res.to_number == "+15550102"
    assert called == []


def test_sms_sender_live_mode_payload_formatting():
    recorded = {}

    class FakeMessages:
        def create(self, **kwargs):
            recorded.update(kwargs)

            class Msg:
                sid = "SM123456"

            return Msg()

    class FakeClient:
        messages = FakeMessages()

    cfg = SmsReceiptConfig(
        account_sid="ACtest",
        auth_token="token",
        from_number="+15550101",
        dry_run=False,
        max_length=120,
    )
    sender = SmsReceiptSender(config=cfg, client_factory=lambda sid, tok: FakeClient())
    res = sender.send("Receipt " + ("A" * 200), to_number="+15550102")
    assert res.sent is True
    assert res.dry_run is False
    assert res.sid == "SM123456"
    assert recorded["from_"] == "+15550101"
    assert recorded["to"] == "+15550102"
    assert len(recorded["body"]) <= 120
    assert recorded["body"].endswith("...")


def test_sms_sender_redacts_secrets_on_twilio_exception():
    class FakeTwilioError(Exception):
        code = 21211
        status = 400

    class FailingMessages:
        def create(self, **kwargs):
            raise FakeTwilioError(
                "Auth failed for ACsecret123456 with token tok_super_secret body=PRIVATE"
            )

    class FailingClient:
        messages = FailingMessages()

    cfg = SmsReceiptConfig(
        account_sid="ACsecret123456",
        auth_token="tok_super_secret",
        from_number="+15550101",
        dry_run=False,
    )
    sender = SmsReceiptSender(config=cfg, client_factory=lambda sid, tok: FailingClient())
    with pytest.raises(RuntimeError) as exc_info:
        sender.send("PRIVATE", to_number="+15550102")

    msg = str(exc_info.value)
    assert "status=400" in msg
    assert "code=21211" in msg
    assert "ACsecret123456" not in msg
    assert "tok_super_secret" not in msg
    assert "PRIVATE" not in msg
    assert exc_info.value.__cause__ is None
