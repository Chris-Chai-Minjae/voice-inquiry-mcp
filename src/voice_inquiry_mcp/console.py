"""Lightweight stdlib HTTP Live Operator Console for voice-inquiry-mcp."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlparse, urlunparse

from voice_inquiry_mcp.models import CallResult, EtiquetteState, IvrMode
from voice_inquiry_mcp.personas import list_personas, load_persona
from voice_inquiry_mcp.sandbox import SandboxOutcome, run_sandbox_call
from voice_inquiry_mcp.store import CallRegistry

MAX_CONSOLE_BODY_BYTES = 65_536  # 64 KiB
MAX_TEXT_LEN = 500
DEFAULT_MAX_INBOUND_SMS_LOG = 500
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_ALLOWED_SCENARIOS: frozenset[str] = frozenset(
    {"confirmed", "denied", "uncertain", "sip_480"}
)
_CALL_ROUTE_RE = re.compile(r"^/api/calls/([a-zA-Z0-9_-]+)(?:/(whisper|dtmf|cancel|receipt))?$")
_STATIC_TYPES: dict[str, str] = {
    "index.html": "text/html; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}
_CSP_HEADER = (
    "default-src 'self'; style-src 'self'; script-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def verify_twilio_signature(
    url: str,
    params: dict[str, str],
    signature: str,
    auth_token: str,
) -> bool:
    """Validate a Twilio `X-Twilio-Signature` header using HMAC-SHA1 + base64."""
    if not auth_token or not signature:
        return False
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(
        auth_token.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def _merge_webhook_url(configured_url: str, request_path: str) -> str:
    """Return the configured public URL with the request query merged in.

    Static query parameters keep their position. Request values replace the
    static values for the same key at the first static position, and new keys
    append in request order, so repeated keys keep every value in order.
    """
    req_query = urlparse(request_path).query
    if not req_query:
        return configured_url
    parsed = urlparse(configured_url)
    static_parts = [part for part in parsed.query.split("&") if part]
    request_groups: dict[str, list[str]] = {}
    request_order: list[str] = []
    for part in (part for part in req_query.split("&") if part):
        key = unquote_plus(part.split("=", 1)[0])
        if key not in request_groups:
            request_groups[key] = []
            request_order.append(key)
        request_groups[key].append(part)
    merged: list[str] = []
    inserted: set[str] = set()
    for part in static_parts:
        key = unquote_plus(part.split("=", 1)[0])
        if key in request_groups:
            if key not in inserted:
                merged.extend(request_groups[key])
                inserted.add(key)
            continue
        merged.append(part)
    for key in request_order:
        if key not in inserted:
            merged.extend(request_groups[key])
    return urlunparse(parsed._replace(query="&".join(merged)))


def escape_html(value: str) -> str:
    """Strictly HTML-escape untrusted text for safe display."""
    return html.escape(str(value), quote=True)


def derive_call_phase(call: CallResult, *, cancelled: bool = False) -> str:
    """Derive operator console phase badge (`IVR`/`HOLD`/`HUMAN`/`FAREWELL`/`DONE`)."""
    if cancelled or call.error or call.sip_status in (403, 408, 480):
        return "DONE"
    if call.etiquette_verified or call.etiquette_state == EtiquetteState.READY_TO_HANGUP:
        return "DONE"
    if call.etiquette_state == EtiquetteState.FAREWELL_PENDING:
        return "FAREWELL"
    if any(turn.speaker == "callee" for turn in call.transcript):
        return "HUMAN"
    if call.hold_events and call.hold_events[-1].get("type") == "on_hold":
        return "HOLD"
    return "IVR"


def serialize_call_state(call: CallResult, *, cancelled: bool = False) -> dict[str, Any]:
    """Serialize a `CallResult` with derived live console fields."""
    data = call.model_dump(mode="json")
    data["phase"] = derive_call_phase(call, cancelled=cancelled)
    data["cancelled"] = cancelled
    data["receipt_url"] = f"/api/calls/{call.call_id}/receipt"
    data["json_url"] = f"/api/calls/{call.call_id}"
    return data


def _build_receipt_payload(call: CallResult, *, cancelled: bool = False) -> dict[str, Any]:
    return {
        "call_id": call.call_id,
        "persona": call.persona,
        "target_name": call.target_name,
        "target_number": call.target_number,
        "item": call.item,
        "lang": call.lang,
        "dry_run": call.dry_run,
        "phase": derive_call_phase(call, cancelled=cancelled),
        "status": call.status.value,
        "confidence": call.confidence,
        "evidence_quote": call.evidence_quote,
        "translated_quote": call.translated_quote,
        "etiquette_verified": call.etiquette_verified,
        "etiquette_state": call.etiquette_state.value,
        "ivr_path": [step.model_dump(mode="json") for step in call.ivr_path],
        "receipt_url": f"/api/calls/{call.call_id}/receipt",
        "json_url": f"/api/calls/{call.call_id}",
        "sms_fallback_preview": call.sms_receipt,
        "sms_note": "Web/JSON Proof Receipt is primary. Outbound SMS is optional (US A2P 10DLC limits apply).",
    }


def _read_static_asset(filename: str) -> tuple[bytes, str]:
    content_type = _STATIC_TYPES.get(filename)
    if content_type is None:
        raise FileNotFoundError(filename)
    asset = resources.files("voice_inquiry_mcp.static").joinpath(filename)
    return asset.read_bytes(), content_type


def _clean_text(value: Any, *, field: str, max_len: int = MAX_TEXT_LEN, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ValueError(f"Field '{field}' is required.")
    if len(text) > max_len:
        raise ValueError(f"Field '{field}' exceeds max length ({max_len} chars).")
    return text


def create_console_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    bearer_token: str | None = None,
    twilio_auth_token: str | None = None,
    webhook_public_url: str | None = None,
    allow_unsigned_webhooks: bool = False,
    max_inbound_sms_log: int = DEFAULT_MAX_INBOUND_SMS_LOG,
    registry: CallRegistry | None = None,
) -> ThreadingHTTPServer:
    """Create the lightweight operator console HTTP server.

    Binds to `127.0.0.1` by default and refuses unauthenticated binding on
    non-loopback interfaces. Inbound Twilio SMS webhooks fail closed unless
    `twilio_auth_token` is configured (or `allow_unsigned_webhooks=True` is
    explicitly set for local dev/testing). Set `webhook_public_url` when behind
    a reverse proxy or tunnel so HMAC-SHA1 verification does not trust raw
    `Host` or `X-Forwarded-Proto` headers.
    """
    if max_inbound_sms_log < 1:
        raise ValueError("max_inbound_sms_log must be >= 1.")
    call_registry = registry or CallRegistry()
    expected = bearer_token.strip() if bearer_token else None
    webhook_token = twilio_auth_token.strip() if twilio_auth_token else None
    configured_webhook_url = webhook_public_url.strip() if webhook_public_url else None
    inbound_sms_log: deque[dict[str, str]] = deque(maxlen=max_inbound_sms_log)
    if host not in _LOOPBACK_HOSTS and not expected:
        raise ValueError(
            f"Refusing to bind unauthenticated console server to non-loopback host '{host}'. "
            "Set bearer_token or bind to 127.0.0.1 / localhost / ::1."
        )

    class _ConsoleHandler(BaseHTTPRequestHandler):
        def _apply_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP_HEADER)

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._apply_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _send_xml(self, status: int, xml_body: str) -> None:
            raw = xml_body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/xml; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._apply_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _send_static(self, filename: str) -> None:
            try:
                raw, content_type = _read_static_asset(filename)
            except FileNotFoundError:
                self._send_json(404, {"error": "Not found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self._apply_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if not expected:
                return True
            auth = self.headers.get("Authorization", "")
            provided = auth[7:].strip() if auth.startswith("Bearer ") else ""
            if not hmac.compare_digest(provided, expected):
                self._send_json(401, {"error": "Unauthorized"})
                return False
            return True

        def _read_json_body(self) -> dict[str, Any] | None:
            raw_len = self.headers.get("Content-Length", "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header."})
                return None
            if length < 0:
                self._send_json(400, {"error": "Negative Content-Length header."})
                return None
            if length > MAX_CONSOLE_BODY_BYTES:
                self._send_json(
                    413,
                    {"error": f"Payload too large (max {MAX_CONSOLE_BODY_BYTES} bytes)."},
                )
                return None
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                return None
            if not isinstance(parsed, dict):
                self._send_json(400, {"error": "Expected JSON object."})
                return None
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/" or path == "/index.html":
                self._send_static("index.html")
                return
            if path.startswith("/static/"):
                filename = path[len("/static/"):]
                self._send_static(filename)
                return
            if path == "/health":
                self._send_json(
                    200,
                    {"status": "ok", "service": "voice-inquiry-console", "dry_run_default": True},
                )
                return
            if path == "/api/personas":
                if not self._check_auth():
                    return
                self._send_json(200, {"personas": list_personas()})
                return
            if path == "/api/calls":
                if not self._check_auth():
                    return
                items = [
                    serialize_call_state(c, cancelled=c.call_id in call_registry.cancelled)
                    for c in reversed(list(call_registry.calls.values()))
                ]
                self._send_json(200, {"calls": items})
                return
            match = _CALL_ROUTE_RE.match(path)
            if match and match.group(2) in (None, "receipt"):
                if not self._check_auth():
                    return
                call_id, sub = match.group(1), match.group(2)
                call = call_registry.get_call(call_id)
                if call is None:
                    self._send_json(404, {"error": f"Unknown call_id: {call_id}"})
                    return
                cancelled = call_id in call_registry.cancelled
                if sub == "receipt":
                    self._send_json(200, _build_receipt_payload(call, cancelled=cancelled))
                    return
                self._send_json(200, serialize_call_state(call, cancelled=cancelled))
                return
            self._send_json(404, {"error": "Not found"})

        def _handle_inbound_sms_webhook(self) -> None:
            raw_len = self.headers.get("Content-Length", "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length header."})
                return
            if length < 0:
                self._send_json(400, {"error": "Negative Content-Length header."})
                return
            if length > MAX_CONSOLE_BODY_BYTES:
                self._send_json(
                    413,
                    {"error": f"Payload too large (max {MAX_CONSOLE_BODY_BYTES} bytes)."},
                )
                return
            raw = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type", "").lower()
            params: dict[str, str] = {}
            if "application/x-www-form-urlencoded" in ctype:
                parsed_qs = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
                params = {k: (v[0] if v else "") for k, v in parsed_qs.items()}
            else:
                try:
                    parsed_json = json.loads(raw.decode("utf-8") or "{}")
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": f"Invalid webhook body: {exc}"})
                    return
                if not isinstance(parsed_json, dict):
                    self._send_json(400, {"error": "Expected JSON object."})
                    return
                params = {str(k): str(v) for k, v in parsed_json.items()}

            if not allow_unsigned_webhooks:
                if not webhook_token:
                    self._send_json(
                        503,
                        {"error": "Inbound SMS webhook signature verification is not configured."},
                    )
                    return
                sig = self.headers.get("X-Twilio-Signature", "")
                if configured_webhook_url:
                    full_url = _merge_webhook_url(configured_webhook_url, self.path)
                else:
                    req_host = self.headers.get("Host", f"{host}:{port}")
                    scheme = self.headers.get("X-Forwarded-Proto", "http")
                    full_url = f"{scheme}://{req_host}{self.path}"
                if not verify_twilio_signature(full_url, params, sig, webhook_token):
                    self._send_json(403, {"error": "Invalid Twilio webhook signature."})
                    return

            sender = params.get("From", "").strip()
            msg_body = params.get("Body", "").strip()
            msg_sid = params.get("MessageSid", "").strip()
            if not msg_body:
                self._send_json(400, {"error": "Missing inbound SMS 'Body'."})
                return
            inbound_sms_log.append({"from": sender, "body": msg_body, "sid": msg_sid})
            reply = (
                "Received your inquiry message. "
                "Open the voice-inquiry-mcp console for the full Web Proof Receipt."
            )
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                f"<Response><Message>{escape_html(reply)}</Message></Response>"
            )
            self._send_xml(200, xml)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/webhooks/twilio/sms":
                self._handle_inbound_sms_webhook()
                return
            if not path.startswith("/api/"):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_auth():
                return
            body = self._read_json_body()
            if body is None:
                return

            if path in ("/api/calls", "/api/calls/start"):
                try:
                    item = _clean_text(body.get("item"), field="item", max_len=200, required=True)
                    caller_lang = _clean_text(body.get("caller_lang") or "en-US", field="caller_lang", max_len=20)
                    callee_lang = _clean_text(
                        body.get("callee_lang") or body.get("lang") or "en-US",
                        field="callee_lang",
                        max_len=20,
                    )
                    persona_name = _clean_text(body.get("persona") or "personal", field="persona", max_len=40)
                    persona_profile = load_persona(persona_name, allow_custom_paths=False)
                    scenario = _clean_text(body.get("scenario") or "confirmed", field="scenario", max_len=20).lower()
                    if scenario not in _ALLOWED_SCENARIOS:
                        raise ValueError(
                            f"Invalid scenario '{scenario}': expected one of {sorted(_ALLOWED_SCENARIOS)}."
                        )
                    target_name = _clean_text(
                        body.get("target_name") or "Demo Flagship Store",
                        field="target_name",
                        max_len=120,
                    )
                    target_number = _clean_text(
                        body.get("target_number") or "+1-555-0100",
                        field="target_number",
                        max_len=40,
                    )
                    whisper_note = _clean_text(body.get("whisper_instruction"), field="whisper_instruction", max_len=300)
                except (ValueError, FileNotFoundError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return

                sandbox_outcome: SandboxOutcome = scenario  # type: ignore[assignment]
                result = run_sandbox_call(
                    target_number=target_number,
                    target_name=target_name,
                    item=item,
                    lang=callee_lang,
                    caller_lang=caller_lang,
                    persona=persona_profile.id,
                    outcome=sandbox_outcome,
                    ivr_mode=IvrMode.AUTO,
                    whisper_instruction=whisper_note or None,
                    dry_run=True,
                    guard=call_registry.guard,
                    whisper_manager=call_registry.whispers,
                )
                call_registry.save_call(result)
                self._send_json(201, serialize_call_state(result, cancelled=False))
                return

            match = _CALL_ROUTE_RE.match(path)
            if not match or match.group(2) is None:
                self._send_json(404, {"error": "Not found"})
                return

            call_id, action = match.group(1), match.group(2)
            try:
                if action == "whisper":
                    instruction = _clean_text(
                        body.get("instruction"),
                        field="instruction",
                        max_len=300,
                        required=True,
                    )
                    whisper_item = call_registry.queue_whisper(call_id, instruction)
                    call = call_registry.get_call(call_id)
                    assert call is not None
                    self._send_json(
                        200,
                        {
                            "whisper": whisper_item.model_dump(mode="json"),
                            "call": serialize_call_state(
                                call, cancelled=call_id in call_registry.cancelled
                            ),
                        },
                    )
                    return

                if action == "dtmf":
                    digit = _clean_text(body.get("digit"), field="digit", max_len=2, required=True)
                    reason = _clean_text(body.get("reason") or "Operator keypad", field="reason", max_len=120)
                    step = call_registry.append_dtmf(call_id, digit, reason=reason)
                    call = call_registry.get_call(call_id)
                    assert call is not None
                    self._send_json(
                        200,
                        {
                            "step": step.model_dump(mode="json"),
                            "call": serialize_call_state(
                                call, cancelled=call_id in call_registry.cancelled
                            ),
                        },
                    )
                    return

                if action == "cancel":
                    cancelled = call_registry.cancel(call_id)
                    call = call_registry.get_call(call_id)
                    if call is None:
                        self._send_json(404, {"error": f"Unknown call_id: {call_id}"})
                        return
                    self._send_json(
                        200,
                        {
                            "cancelled": cancelled,
                            "call": serialize_call_state(call, cancelled=True),
                        },
                    )
                    return
            except KeyError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, port), _ConsoleHandler)
    server.inbound_sms_log = inbound_sms_log  # type: ignore[attr-defined]
    return server
