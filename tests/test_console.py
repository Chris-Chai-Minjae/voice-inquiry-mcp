import http.client
import json
import threading
from pathlib import Path

import pytest

from voice_inquiry_mcp.console import (
    MAX_CONSOLE_BODY_BYTES,
    create_console_server,
    escape_html,
)


def _start_server(**kwargs):
    httpd = create_console_server(host="127.0.0.1", port=0, **kwargs)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


def _request(port: int, method: str, path: str, body: dict | bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    payload = None
    if isinstance(body, dict):
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        payload = body
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, dict(resp.getheaders()), raw


def test_console_static_assets_and_security_headers():
    httpd, port = _start_server()
    try:
        status, headers, raw = _request(port, "GET", "/")
        assert status == 200
        assert "voice-inquiry-mcp" in raw.decode("utf-8")
        assert headers.get("X-Content-Type-Options") == "nosniff"
        assert "default-src 'self'" in headers.get("Content-Security-Policy", "")

        status, _, css = _request(port, "GET", "/static/styles.css")
        assert status == 200
        assert b"--accent" in css

        status, _, js = _request(port, "GET", "/static/app.js")
        assert status == 200
        js_text = js.decode("utf-8")
        assert "innerHTML" not in js_text
        assert "outerHTML" not in js_text
        assert "document.write" not in js_text

        status, _, health = _request(port, "GET", "/health")
        assert status == 200
        assert json.loads(health)["dry_run_default"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_call_lifecycle_whisper_dtmf_and_cancel():
    httpd, port = _start_server()
    try:
        status, _, raw = _request(
            port,
            "POST",
            "/api/calls/start",
            {
                "item": "Trail Shoes <script>alert(1)</script>",
                "caller_lang": "en-US",
                "callee_lang": "ko-KR",
                "scenario": "confirmed",
            },
        )
        assert status == 201
        call = json.loads(raw)
        call_id = call["call_id"]
        assert call["dry_run"] is True
        assert call["status"] == "confirmed"
        assert call["etiquette_verified"] is True
        assert call["phase"] == "DONE"
        assert len(call["ivr_path"]) == 2
        assert "alert(1)" in escape_html(call["item"]) and "<script>" not in escape_html(call["item"])

        # Fetch state
        status, _, raw = _request(port, "GET", f"/api/calls/{call_id}")
        assert status == 200
        assert json.loads(raw)["call_id"] == call_id

        # Whisper
        status, _, raw = _request(
            port,
            "POST",
            f"/api/calls/{call_id}/whisper",
            {"instruction": "Ask if pickup is open until 8pm"},
        )
        assert status == 200
        w_data = json.loads(raw)
        assert w_data["whisper"]["status"] == "queued"
        assert len(w_data["call"]["whisper_queue"]) == 1

        # DTMF
        status, _, raw = _request(
            port,
            "POST",
            f"/api/calls/{call_id}/dtmf",
            {"digit": "#"},
        )
        assert status == 200
        assert json.loads(raw)["step"]["digit_sent"] == "#"

        # Cancel
        status, _, raw = _request(port, "POST", f"/api/calls/{call_id}/cancel", {})
        assert status == 200
        assert json.loads(raw)["cancelled"] is True
        assert json.loads(raw)["call"]["cancelled"] is True

        # sip_480 scenario
        status, _, raw = _request(
            port,
            "POST",
            "/api/calls/start",
            {"item": "Widget", "scenario": "sip_480"},
        )
        assert status == 201
        assert json.loads(raw)["sip_status"] == 480
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_input_bounds_and_non_loopback_auth():
    with pytest.raises(ValueError, match="non-loopback"):
        create_console_server(host="0.0.0.0", port=0)

    httpd, port = _start_server(bearer_token="secret-token-123")
    try:
        # Unauthenticated API rejected
        status, _, _ = _request(port, "GET", "/api/calls")
        assert status == 401

        # Wrong token rejected
        status, _, _ = _request(
            port, "GET", "/api/calls", headers={"Authorization": "Bearer wrong"}
        )
        assert status == 401

        # Valid token succeeds
        auth_headers = {"Authorization": "Bearer secret-token-123"}
        status, _, _ = _request(port, "GET", "/api/calls", headers=auth_headers)
        assert status == 200

        # Oversized body rejected with 413
        oversized = b"{" + (b"a" * (MAX_CONSOLE_BODY_BYTES + 10)) + b"}"
        status, _, _ = _request(
            port,
            "POST",
            "/api/calls/start",
            body=oversized,
            headers={**auth_headers, "Content-Type": "application/json"},
        )
        assert status == 413

        # Invalid scenario rejected with 400
        status, _, _ = _request(
            port,
            "POST",
            "/api/calls/start",
            {"item": "Shoes", "scenario": "invalid"},
            headers=auth_headers,
        )
        assert status == 400

        # Invalid JSON rejected with 400
        status, _, _ = _request(
            port,
            "POST",
            "/api/calls/start",
            body=b"{not-json",
            headers={**auth_headers, "Content-Type": "application/json"},
        )
        assert status == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_static_js_exists_and_uses_safe_dom_apis():
    app_js = Path(__file__).resolve().parents[1] / "src" / "voice_inquiry_mcp" / "static" / "app.js"
    content = app_js.read_text(encoding="utf-8")
    assert "textContent" in content
    assert "innerHTML" not in content


def test_console_personas_receipt_url_and_inbound_sms_webhook():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode
    from voice_inquiry_mcp.console import verify_twilio_signature

    httpd, port = _start_server(twilio_auth_token="test-twilio-token")
    try:
        # Personas endpoint
        status, _, raw = _request(port, "GET", "/api/personas")
        assert status == 200
        assert {p["id"] for p in json.loads(raw)["personas"]} >= {"personal", "business"}

        # Reject path traversal, absolute paths, and unknown persona IDs via API
        for bad_persona in ("../../etc/passwd", "/etc/passwd", "unknown_persona"):
            status, _, _ = _request(
                port,
                "POST",
                "/api/calls/start",
                {"item": "USB-C Dock", "persona": bad_persona, "scenario": "confirmed"},
            )
            assert status == 400

        # Start call with business persona and check web receipt endpoint
        status, _, raw = _request(
            port,
            "POST",
            "/api/calls/start",
            {
                "item": "USB-C Dock",
                "persona": "business",
                "scenario": "confirmed",
            },
        )
        assert status == 201
        call = json.loads(raw)
        assert call["persona"] == "business"
        assert call["receipt_url"].endswith("/receipt")

        status, _, raw = _request(port, "GET", call["receipt_url"])
        assert status == 200
        receipt = json.loads(raw)
        assert receipt["status"] == "confirmed"
        assert receipt["persona"] == "business"
        assert "10DLC" in receipt["sms_note"]

        # Inbound SMS webhook rejects missing/invalid signature
        params = {
            "From": "+15550101",
            "To": "+15550100",
            "Body": "Is item still in stock?",
            "MessageSid": "SM_TEST_001",
        }
        form_bytes = urlencode(params).encode("utf-8")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": "invalid",
            },
        )
        assert status == 403

        # Compute valid Twilio HMAC-SHA1 signature and confirm TwiML response
        url = f"http://127.0.0.1:{port}/webhooks/twilio/sms"
        sig_payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        sig = base64.b64encode(
            hmac.new(b"test-twilio-token", sig_payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")
        assert verify_twilio_signature(url, params, sig, "test-twilio-token") is True

        status, headers, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": f"127.0.0.1:{port}",
                "X-Twilio-Signature": sig,
            },
        )
        assert status == 200
        assert "application/xml" in headers.get("Content-Type", "")
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_fails_closed_without_auth_token():
    from urllib.parse import urlencode

    params = {"From": "+15550101", "To": "+15550100", "Body": "Hello"}
    form_bytes = urlencode(params).encode("utf-8")

    # Default server without twilio_auth_token MUST reject with 503.
    httpd, port = _start_server()
    try:
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert status == 503
    finally:
        httpd.shutdown()
        httpd.server_close()

    # Explicit dev/test override allows unsigned webhook.
    httpd2, port2 = _start_server(allow_unsigned_webhooks=True)
    try:
        status, headers, raw = _request(
            port2,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert status == 200
        assert "application/xml" in headers.get("Content-Type", "")
        assert b"<Response><Message>" in raw
    finally:
        httpd2.shutdown()
        httpd2.server_close()


def test_console_webhook_public_url_ignores_spoofed_host():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    public_url = "https://proxy.example.com/webhooks/twilio/sms"
    token = "proxy-secret-token"
    params = {"From": "+15550101", "To": "+15550100", "Body": "Ping", "MessageSid": "SM_PROXY_1"}
    form_bytes = urlencode(params).encode("utf-8")

    # Signature computed against explicit public_url (NOT spoofed Host header).
    payload = public_url + "".join(f"{k}{params[k]}" for k in sorted(params))
    valid_sig = base64.b64encode(
        hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")

    spoofed_url = "http://evil.attacker.invalid/webhooks/twilio/sms"
    spoof_payload = spoofed_url + "".join(f"{k}{params[k]}" for k in sorted(params))
    spoof_sig = base64.b64encode(
        hmac.new(token.encode("utf-8"), spoof_payload.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")

    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        # Signature signed for spoofed Host must be rejected.
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Twilio-Signature": spoof_sig,
            },
        )
        assert status == 403

        # Signature signed for configured webhook_public_url succeeds even with spoofed Host.
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Forwarded-Proto": "http",
                "X-Twilio-Signature": valid_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw

        # Query string from request path is preserved when verifying against webhook_public_url.
        qs_path = "/webhooks/twilio/sms?lang=ko-KR&step=1"
        qs_public_url = f"{public_url}?lang=ko-KR&step=1"
        qs_payload = qs_public_url + "".join(f"{k}{params[k]}" for k in sorted(params))
        qs_sig = base64.b64encode(
            hmac.new(token.encode("utf-8"), qs_payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

        # Signature without query string MUST fail when request includes query string.
        status, _, _ = _request(
            port,
            "POST",
            qs_path,
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Twilio-Signature": valid_sig,
            },
        )
        assert status == 403

        # Signature including query string MUST succeed.
        status, _, raw = _request(
            port,
            "POST",
            qs_path,
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Twilio-Signature": qs_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_inbound_sms_log_is_bounded():
    from urllib.parse import urlencode

    with pytest.raises(ValueError, match="max_inbound_sms_log"):
        create_console_server(host="127.0.0.1", port=0, max_inbound_sms_log=0)

    httpd, port = _start_server(allow_unsigned_webhooks=True, max_inbound_sms_log=3)
    try:
        for i in range(6):
            form_bytes = urlencode(
                {"From": "+15550101", "Body": f"msg-{i}", "MessageSid": f"SM_{i}"}
            ).encode("utf-8")
            status, _, _ = _request(
                port,
                "POST",
                "/webhooks/twilio/sms",
                body=form_bytes,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            assert status == 200

        log = list(httpd.inbound_sms_log)  # type: ignore[attr-defined]
        assert len(log) == 3
        assert [entry["body"] for entry in log] == ["msg-3", "msg-4", "msg-5"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_merges_static_and_request_queries_for_signature():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "merge-secret-token"
    params = {
        "From": "+15550101",
        "To": "+15550100",
        "Body": "Is it in stock?",
        "MessageSid": "SM_MERGE_1",
    }
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms?source=twilio&lang=en"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        dropped_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?lang=en&step=1")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?lang=en&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Twilio-Signature": dropped_sig,
            },
        )
        assert status == 403

        merged_sig = _sign(public_url + "&step=1")
        status, headers, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?lang=en&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Host": "evil.attacker.invalid",
                "X-Twilio-Signature": merged_sig,
            },
        )
        assert status == 200
        assert "application/xml" in headers.get("Content-Type", "")
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_does_not_duplicate_static_query_params():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "dedupe-secret-token"
    params = {"From": "+15550101", "Body": "Stock?", "MessageSid": "SM_MERGE_2"}
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms?source=twilio"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        duplicate_sig = _sign(
            "https://proxy.example.com/webhooks/twilio/sms?source=twilio&source=twilio&step=1"
        )
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?source=twilio&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": duplicate_sig,
            },
        )
        assert status == 403

        merged_sig = _sign(public_url + "&step=1")
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?source=twilio&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": merged_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_static_query_value_override_and_fail_closed():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "override-secret-token"
    params = {"From": "+15550101", "Body": "Stock?", "MessageSid": "SM_MERGE_3"}
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms?source=static&lang=en"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        static_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?source=static&lang=en&step=1")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?source=request&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": static_sig,
            },
        )
        assert status == 403

        override_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?source=request&lang=en&step=1")
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?source=request&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": override_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_preserves_repeated_request_query_keys():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "repeat-secret-token"
    params = {"From": "+15550101", "Body": "Stock?", "MessageSid": "SM_REPEAT_1"}
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        collapsed_sig = _sign(public_url + "?tag=b&step=1")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": collapsed_sig,
            },
        )
        assert status == 403

        repeated_sig = _sign(public_url + "?tag=a&tag=b&step=1")
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": repeated_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_preserves_repeated_static_and_request_keys():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "static-repeat-secret-token"
    params = {"From": "+15550101", "Body": "Stock?", "MessageSid": "SM_REPEAT_2"}
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms?tag=a&tag=b"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        collapsed_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?tag=b&step=1")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": collapsed_sig,
            },
        )
        assert status == 403

        merged_sig = _sign(public_url + "&step=1")
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&step=1",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": merged_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_console_webhook_appends_extra_values_for_repeated_key():
    import base64
    import hashlib
    import hmac
    from urllib.parse import urlencode

    token = "extra-repeat-secret-token"
    params = {"From": "+15550101", "Body": "Stock?", "MessageSid": "SM_REPEAT_3"}
    form_bytes = urlencode(params).encode("utf-8")

    def _sign(url: str) -> str:
        payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
        return base64.b64encode(
            hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")

    public_url = "https://proxy.example.com/webhooks/twilio/sms?tag=a"
    httpd, port = _start_server(twilio_auth_token=token, webhook_public_url=public_url)
    try:
        collapsed_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?tag=c")
        status, _, _ = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&tag=c",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": collapsed_sig,
            },
        )
        assert status == 403

        merged_sig = _sign("https://proxy.example.com/webhooks/twilio/sms?tag=a&tag=b&tag=c")
        status, _, raw = _request(
            port,
            "POST",
            "/webhooks/twilio/sms?tag=a&tag=b&tag=c",
            body=form_bytes,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": merged_sig,
            },
        )
        assert status == 200
        assert b"<Response><Message>" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()
