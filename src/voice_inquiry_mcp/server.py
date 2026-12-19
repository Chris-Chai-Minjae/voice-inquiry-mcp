"""MCP server exposing voice-inquiry-mcp tools over stdio and Streamable HTTP (/mcp)."""

from __future__ import annotations

import hmac
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from voice_inquiry_mcp.etiquette import list_etiquette_policies
from voice_inquiry_mcp.fallback import check_inventory_fallback
from voice_inquiry_mcp.models import IvrMode, StoreTarget
from voice_inquiry_mcp.personas import list_personas
from voice_inquiry_mcp.safety import load_safety_policies
from voice_inquiry_mcp.sandbox import run_sandbox_call
from voice_inquiry_mcp.store import CallRegistry

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "voice-inquiry-mcp", "version": "0.1.0"}
MAX_HTTP_BODY_BYTES = 1_048_576  # 1 MiB
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "call_and_inquire",
        "description": (
            "Run a multilingual phone inquiry (dry-run sandbox by default) with "
            "pre-dial safety guard, IVR DTMF navigation, hold-music detection, "
            "code-level etiquette gate, and anti-hallucination evidence JSON."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_number": {"type": "string"},
                "item": {"type": "string"},
                "lang": {"type": "string", "default": "en-US"},
                "caller_lang": {"type": "string", "default": "en-US"},
                "persona": {"type": "string", "default": "personal"},
                "target_name": {"type": "string", "default": "Demo Store"},
                "dry_run": {"type": "boolean", "default": True},
                "ivr_mode": {"type": "string", "enum": ["auto", "guided", "preset"], "default": "auto"},
                "preset_digits": {"type": "array", "items": {"type": "string"}},
                "whisper_instruction": {"type": "string"},
                "mock_outcome": {
                    "type": "string",
                    "enum": ["confirmed", "denied", "uncertain", "sip_480", "timeout", "no_answer"],
                    "default": "confirmed",
                },
                "custom_reply": {"type": "string"},
            },
            "required": ["target_number", "item"],
        },
    },
    {
        "name": "send_dtmf",
        "description": "Send a manual DTMF digit to an active/recorded call and append to ivr_path[].",
        "inputSchema": {
            "type": "object",
            "properties": {
                "call_id": {"type": "string"},
                "digit": {"type": "string"},
                "reason": {"type": "string", "default": "Manual send_dtmf"},
            },
            "required": ["call_id", "digit"],
        },
    },
    {
        "name": "whisper_to_call",
        "description": "Queue a private operator instruction for the next agent turn without leaking it verbatim.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "call_id": {"type": "string"},
                "instruction": {"type": "string"},
            },
            "required": ["call_id", "instruction"],
        },
    },
    {
        "name": "check_inventory_fallback",
        "description": (
            "Sequentially call multiple candidate stores; advances on denied/SIP 480/timeout "
            "and never treats uncertain as confirmed."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {"type": "array", "items": {"type": "object"}},
                "item": {"type": "string"},
                "caller_lang": {"type": "string", "default": "en-US"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["targets", "item"],
        },
    },
    {
        "name": "get_call_result",
        "description": "Fetch the structured CallResult JSON for a given call_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"call_id": {"type": "string"}},
            "required": ["call_id"],
        },
    },
    {
        "name": "get_transcript",
        "description": "Fetch the timestamped transcript turns for a given call_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"call_id": {"type": "string"}},
            "required": ["call_id"],
        },
    },
    {
        "name": "list_policies",
        "description": "List bundled etiquette language policy packs and country safety policies.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cancel_call",
        "description": "Request cancellation of a call by call_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"call_id": {"type": "string"}},
            "required": ["call_id"],
        },
    },
]


class VoiceInquiryMcpServer:
    """Transport-agnostic JSON-RPC 2.0 MCP server."""

    def __init__(self, registry: CallRegistry | None = None) -> None:
        self.registry = registry or CallRegistry()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "call_and_inquire":
            result = run_sandbox_call(
                target_number=str(args["target_number"]),
                item=str(args["item"]),
                lang=str(args.get("lang", "en-US")),
                caller_lang=str(args.get("caller_lang", "en-US")),
                persona=str(args.get("persona", "personal")),
                target_name=str(args.get("target_name", "Demo Store")),
                dry_run=bool(args.get("dry_run", True)),
                ivr_mode=IvrMode(args.get("ivr_mode", "auto")),
                preset_digits=args.get("preset_digits"),
                whisper_instruction=args.get("whisper_instruction"),
                outcome=args.get("mock_outcome", "confirmed"),
                custom_reply=args.get("custom_reply"),
                guard=self.registry.guard,
                whisper_manager=self.registry.whispers,
            )
            self.registry.save_call(result)
            return result.model_dump(mode="json")

        if name == "send_dtmf":
            step = self.registry.append_dtmf(
                str(args["call_id"]),
                str(args["digit"]),
                reason=str(args.get("reason", "Manual send_dtmf")),
            )
            return {"call_id": args["call_id"], "step": step.model_dump(mode="json")}

        if name == "whisper_to_call":
            item = self.registry.queue_whisper(
                str(args["call_id"]),
                str(args["instruction"]),
            )
            return {"whisper": item.model_dump(mode="json")}

        if name == "check_inventory_fallback":
            targets = [StoreTarget.model_validate(t) for t in args.get("targets", [])]
            comparison = check_inventory_fallback(
                targets,
                str(args["item"]),
                caller_lang=str(args.get("caller_lang", "en-US")),
                dry_run=bool(args.get("dry_run", True)),
                guard=self.registry.guard,
            )
            for attempt in comparison.attempts:
                self.registry.save_call(attempt)
            return comparison.model_dump(mode="json")

        if name == "get_call_result":
            call = self.registry.get_call(str(args["call_id"]))
            if call is None:
                raise KeyError(f"Unknown call_id: {args['call_id']}")
            return call.model_dump(mode="json")

        if name == "get_transcript":
            call = self.registry.get_call(str(args["call_id"]))
            if call is None:
                raise KeyError(f"Unknown call_id: {args['call_id']}")
            return {
                "call_id": call.call_id,
                "transcript": [t.model_dump(mode="json") for t in call.transcript],
            }

        if name == "list_policies":
            return {
                "etiquette_packs": list_etiquette_policies(),
                "safety_policies": load_safety_policies(),
                "persona_packs": list_personas(),
            }

        if name == "cancel_call":
            cancelled = self.registry.cancel(str(args["call_id"]))
            return {"call_id": args["call_id"], "cancelled": cancelled}

        raise ValueError(f"Unknown tool: {name}")

    def handle_jsonrpc(self, payload: Any) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: expected JSON object."},
            }
        method = payload.get("method")
        req_id = payload.get("id")
        params = payload.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: expected JSON object."},
            }

        # Notifications have no id and expect no response.
        if method == "notifications/initialized" and req_id is None:
            return None

        try:
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOL_DEFINITIONS}
            elif method == "tools/call":
                tool_name = params.get("name", "")
                tool_args = params.get("arguments") or {}
                data = self.call_tool(tool_name, tool_args)
                result = {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                    "structuredContent": data,
                    "isError": False,
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except (KeyError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }

    def serve_stdio(self) -> None:
        """Run line-delimited JSON-RPC over stdin/stdout."""
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            else:
                resp = self.handle_jsonrpc(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    bearer_token: str | None = None,
    mcp_server: VoiceInquiryMcpServer | None = None,
) -> ThreadingHTTPServer:
    """Create a Streamable HTTP MCP server mounted at `/mcp` with optional Bearer auth."""
    server_impl = mcp_server or VoiceInquiryMcpServer()
    expected = bearer_token.strip() if bearer_token else None
    if host not in _LOOPBACK_HOSTS and not expected:
        raise ValueError(
            f"Refusing to bind unauthenticated MCP HTTP server to non-loopback host '{host}'. "
            "Set bearer_token or bind to 127.0.0.1 / localhost / ::1."
        )

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "server": SERVER_INFO})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            if expected:
                auth = self.headers.get("Authorization", "")
                provided = auth[7:].strip() if auth.startswith("Bearer ") else ""
                if not hmac.compare_digest(provided, expected):
                    self._send_json(401, {"error": "Unauthorized"})
                    return
            raw_len = self.headers.get("Content-Length", "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length header."}},
                )
                return
            if length < 0:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Negative Content-Length header."}},
                )
                return
            if length > MAX_HTTP_BODY_BYTES:
                self._send_json(
                    413,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": f"Payload too large (max {MAX_HTTP_BODY_BYTES} bytes)."}},
                )
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError as exc:
                self._send_json(
                    400,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}},
                )
                return
            resp = server_impl.handle_jsonrpc(payload)
            if resp is None:
                self.send_response(202)
                self.end_headers()
                return
            self._send_json(200, resp)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), _Handler)
