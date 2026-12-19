import json
import threading
import urllib.error
import urllib.request

import pytest

from voice_inquiry_mcp.adapters.twilio_livekit import TwilioLiveKitAdapter, TwilioLiveKitConfig
from voice_inquiry_mcp.models import InquiryStatus, WhisperStatus
from voice_inquiry_mcp.sandbox import format_demo_report, run_sandbox_call
from voice_inquiry_mcp.server import VoiceInquiryMcpServer, create_http_server


@pytest.mark.parametrize("lang", ["en-US", "ko-KR", "ja-JP"])
def test_sandbox_e2e_all_verified_languages(lang: str):
    res = run_sandbox_call(
        target_number="+1-555-0100",
        item="Demo Jacket",
        lang=lang,
        outcome="confirmed",
        whisper_instruction="PRIVATE_NOTE_DO_NOT_LEAK",
        dry_run=True,
    )
    assert res.status == InquiryStatus.CONFIRMED
    assert res.etiquette_verified is True
    assert len(res.ivr_path) == 2
    assert any(e["type"] == "hold_started" for e in res.hold_events)
    assert any(e["type"] == "human_resumed" for e in res.hold_events)
    assert len(res.whisper_queue) == 1
    assert res.whisper_queue[0].status == WhisperStatus.CONSUMED
    assert all(
        "PRIVATE_NOTE_DO_NOT_LEAK" not in t.text
        for t in res.transcript
        if t.speaker == "agent"
    )
    assert "VERIFIED" in res.sms_receipt
    report = format_demo_report(res)
    assert "SMS Proof Receipt" in report


def test_mcp_server_tools_and_jsonrpc():
    srv = VoiceInquiryMcpServer()
    listed = srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert tool_names == {
        "call_and_inquire",
        "send_dtmf",
        "whisper_to_call",
        "check_inventory_fallback",
        "get_call_result",
        "get_transcript",
        "list_policies",
        "cancel_call",
    }

    call_resp = srv.call_tool(
        "call_and_inquire",
        {"target_number": "+1-555-0100", "item": "Trail Shoes", "mock_outcome": "confirmed"},
    )
    cid = call_resp["call_id"]
    assert call_resp["status"] == "confirmed"
    assert srv.call_tool("send_dtmf", {"call_id": cid, "digit": "0"})["step"]["digit_sent"] == "0"
    assert srv.call_tool("whisper_to_call", {"call_id": cid, "instruction": "Check blue color"})["whisper"]["status"] == "queued"
    assert srv.call_tool("get_call_result", {"call_id": cid})["call_id"] == cid
    assert len(srv.call_tool("get_transcript", {"call_id": cid})["transcript"]) > 0
    assert len(srv.call_tool("list_policies")["etiquette_packs"]) == 4
    assert srv.call_tool("cancel_call", {"call_id": cid})["cancelled"] is True


def test_streamable_http_bearer_auth():
    httpd = create_http_server(host="127.0.0.1", port=0, bearer_token="secret-test-token")
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
        req_unauth = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req_unauth, timeout=5)
        assert exc.value.code == 401

        req_auth = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer secret-test-token",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_auth, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["result"] == {}
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_twilio_livekit_adapter_dry_run_and_emergency_guard():
    adapter = TwilioLiveKitAdapter(config=TwilioLiveKitConfig(dry_run=True))
    blocked = adapter.place_call("911", room_name="r1")
    assert blocked["placed"] is False
    assert blocked["rule_triggered"] == "emergency_number"

    dry = adapter.place_call("+1-555-0100", room_name="r2")
    assert dry["placed"] is False
    assert dry["dry_run"] is True
