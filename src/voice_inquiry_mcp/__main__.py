"""CLI entry point for voice-inquiry-mcp (demo, stdio, http)."""

from __future__ import annotations

import argparse
import os
import sys

from voice_inquiry_mcp.console import create_console_server
from voice_inquiry_mcp.sandbox import format_demo_report, run_sandbox_call
from voice_inquiry_mcp.server import VoiceInquiryMcpServer, create_http_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="voice-inquiry-mcp",
        description="Multilingual phone inquiry MCP server with safety & etiquette gates.",
    )
    sub = parser.add_subparsers(dest="command")

    demo_p = sub.add_parser("demo", help="Run an offline ARS -> hold -> whisper -> receipt demo.")
    demo_p.add_argument("--lang", default="en-US", choices=["en-US", "ko-KR", "ja-JP"])
    demo_p.add_argument("--item", default="Trail Running Shoes (Size 10)")
    demo_p.add_argument(
        "--outcome",
        default="confirmed",
        choices=["confirmed", "denied", "uncertain", "sip_480"],
    )
    demo_p.add_argument(
        "--whisper",
        default="Ask if they can hold one item for 2 hours.",
    )

    sub.add_parser("stdio", help="Serve MCP over line-delimited JSON-RPC stdio.")

    http_p = sub.add_parser("http", help="Serve MCP Streamable HTTP on /mcp.")
    http_p.add_argument("--host", default=os.getenv("VOICE_INQUIRY_HOST", "127.0.0.1"))
    http_p.add_argument("--port", type=int, default=int(os.getenv("VOICE_INQUIRY_PORT", "8080")))
    http_p.add_argument("--bearer-token", default=os.getenv("VOICE_INQUIRY_BEARER_TOKEN") or None)

    console_p = sub.add_parser("console", help="Serve the lightweight Live Operator Console UI.")
    console_p.add_argument("--host", default=os.getenv("VOICE_INQUIRY_CONSOLE_HOST", "127.0.0.1"))
    console_p.add_argument("--port", type=int, default=int(os.getenv("VOICE_INQUIRY_CONSOLE_PORT", "8765")))
    console_p.add_argument("--bearer-token", default=os.getenv("VOICE_INQUIRY_BEARER_TOKEN") or None)
    console_p.add_argument(
        "--webhook-public-url",
        default=os.getenv("VOICE_INQUIRY_WEBHOOK_PUBLIC_URL") or None,
        help="Explicit public URL used for Twilio HMAC-SHA1 webhook verification behind proxies.",
    )

    args = parser.parse_args(argv)
    cmd = args.command or "demo"

    if cmd == "demo":
        result = run_sandbox_call(
            target_number="+1-555-0100",
            target_name="Demo Flagship Store",
            item=args.item,
            lang=args.lang,
            caller_lang="en-US",
            outcome=args.outcome,
            whisper_instruction=args.whisper,
            dry_run=True,
        )
        print(format_demo_report(result))
        return 0

    if cmd == "stdio":
        VoiceInquiryMcpServer().serve_stdio()
        return 0

    if cmd == "http":
        httpd = create_http_server(
            host=args.host,
            port=args.port,
            bearer_token=args.bearer_token,
        )
        print(f"Serving voice-inquiry-mcp on http://{args.host}:{args.port}/mcp", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0

    if cmd == "console":
        httpd = create_console_server(
            host=args.host,
            port=args.port,
            bearer_token=args.bearer_token,
            webhook_public_url=args.webhook_public_url,
        )
        print(f"Serving voice-inquiry-mcp console on http://{args.host}:{args.port}/", file=sys.stderr)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
