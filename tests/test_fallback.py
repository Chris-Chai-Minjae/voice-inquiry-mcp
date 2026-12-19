from voice_inquiry_mcp.fallback import check_inventory_fallback
from voice_inquiry_mcp.models import InquiryStatus, StoreTarget


def test_fallback_skips_denied_and_sip480_until_confirmed():
    targets = [
        StoreTarget(name="Store A", phone_number="+1-555-0101", mock_outcome="denied"),
        StoreTarget(name="Store B", phone_number="+1-555-0102", mock_outcome="sip_480"),
        StoreTarget(name="Store C", phone_number="+1-555-0103", mock_outcome="confirmed"),
        StoreTarget(name="Store D", phone_number="+1-555-0104", mock_outcome="confirmed"),
    ]
    comp = check_inventory_fallback(targets, item="Widget Pro", dry_run=True)
    assert comp.overall_status == InquiryStatus.CONFIRMED
    assert comp.winner == "Store C"
    assert len(comp.attempts) == 3  # stopped after Store C confirmed
    assert comp.attempts[0].status == InquiryStatus.DENIED
    assert comp.attempts[1].sip_status == 480
    assert "Store C" in comp.sms_receipt


def test_fallback_never_treats_uncertain_as_confirmed():
    targets = [
        StoreTarget(name="Store A", phone_number="+1-555-0111", mock_outcome="uncertain"),
        StoreTarget(name="Store B", phone_number="+1-555-0112", mock_outcome="denied"),
    ]
    comp = check_inventory_fallback(targets, item="Limited Coat", dry_run=True)
    assert comp.overall_status == InquiryStatus.UNCERTAIN
    assert comp.winner is None
    assert len(comp.attempts) == 2
