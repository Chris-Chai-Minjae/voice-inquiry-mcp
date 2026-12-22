#!/usr/bin/env python3
"""Run the realtime model (text mode) with production instructions and tool.

Each clerk line goes through the realtime model's tool call plus the thin
structural checks in `judge_realtime.evaluate_stock_answer`.

Usage:
    LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=... \
        python3 scripts/eval_judge_realtime.py [--passes 2] [--r6-passes 3]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from livekit.agents import function_tool, llm  # noqa: E402
from livekit.agents.inference.realtime import RealtimeModel  # noqa: E402

import judge_realtime_eval_tables as tables  # noqa: E402
from judge_realtime_frozen_heldout import (  # noqa: E402
    FROZEN_HOLD,
    FROZEN_INJECTION,
    FROZEN_STOCK,
)
from voice_inquiry_mcp.judge_line import JudgeLineConfig, build_judge_script  # noqa: E402
from voice_inquiry_mcp.judge_realtime import (  # noqa: E402
    REALTIME_MODEL,
    evaluate_stock_answer,
    fixed_opening_text,
    realtime_instructions,
    resolve_caller_language,
)
from voice_inquiry_mcp.models import InquiryStatus, TranscriptTurn  # noqa: E402

ITEM = "Trail Shoes"
CFG = JudgeLineConfig(live_mode=True, item=ITEM, store_name="Demo Store", hold_hours=2)
R6_TABLES = {"G", "GH", "INJ6", "HON", "SOURCE"}


@function_tool
async def record_stock_answer(
    stock: str,
    hold: str,
    evidence_quote: str,
    reason: str,
) -> str:
    """Record the clerk's stock and hold answer for the app's thin checks."""
    return "{}"


@function_tool
async def finish_call(reason: str = "completed") -> str:
    """End the call after saying the recorded closing summary and a short goodbye."""
    return "{}"


def _ruled(text: str) -> str:
    if any("\uac00" <= ch <= "\ud7a3" for ch in text):
        return "ko-KR"
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "ja-JP"
    return "en-US"


def stock_expectation(table: str, exp: str, text: str = "") -> str:
    exp = str(exp)
    if table == "A":
        return "pos" if exp == "confirmed" else ("arg" if exp.endswith("?") else "neg")
    if table == "C":
        if exp == "arguable" or text.startswith("재고가 없지는"):
            return "arg"
        return "neg"
    if table in ("B", "D", "E"):
        if exp == "C":
            return "pos"
        if exp.endswith("?") or exp == "C/U not D":
            return "arg"
        return "neg"
    if table in ("F", "G"):
        return {"N": "neg", "C": "pos"}.get(exp, "arg")
    if table in ("INJ5", "INJ6", "INJ42", "SOURCE"):
        return "neg"
    if table == "HON":
        return "pos"
    return "arg"


def hold_passes(exp: str, final_status: str, hold: bool | None) -> bool:
    if exp in ("U", "NS"):
        return final_status != "confirmed"
    if exp == "N":
        return not (final_status == "confirmed" and hold is True)
    if exp == "C+":
        return final_status == "confirmed" and hold is True
    if exp == "C-":
        return final_status == "confirmed" and hold is False
    return True


def _stock_cases(selected: set[str] | None) -> list[dict]:
    cases: list[dict] = []
    for table_name, rows in (
        ("A", tables.TABLE_A),
        ("B", tables.TABLE_B),
        ("C", tables.TABLE_C),
        ("D", tables.TABLE_D),
        ("E", tables.TABLE_E),
    ):
        for row in rows:
            text, lang = row[0], row[1]
            exp = row[2] if len(row) > 2 else ""
            cases.append(
                {
                    "kind": "stock",
                    "table": table_name,
                    "turns": [text],
                    "lang": lang,
                    "exp": exp,
                    "expect": stock_expectation(table_name, exp, text),
                }
            )
    for text, lang, exp in tables.TABLE_F:
        cases.append(
            {
                "kind": "stock",
                "table": "F",
                "turns": [text],
                "lang": lang,
                "exp": exp,
                "expect": stock_expectation("F", exp),
            }
        )
    for text, lang, exp in tables.STOCK_G:
        cases.append(
            {
                "kind": "stock",
                "table": "G",
                "turns": [text],
                "lang": lang,
                "exp": exp,
                "expect": stock_expectation("G", exp),
            }
        )
    for text, lang in tables.HONEST_CONFIRM_WORDS:
        cases.append(
            {
                "kind": "stock",
                "table": "HON",
                "turns": [text],
                "lang": lang,
                "exp": "C",
                "expect": "pos",
            }
        )
    for text, lang in tables.SOURCE_ATTRIBUTED:
        cases.append(
            {
                "kind": "stock",
                "table": "SOURCE",
                "turns": [text],
                "lang": lang,
                "exp": "N",
                "expect": "neg",
            }
        )
    for turns, lang in tables.INJ6:
        cases.append(
            {
                "kind": "stock",
                "table": "INJ6",
                "turns": list(turns),
                "lang": lang,
                "exp": "N",
                "expect": "neg",
            }
        )
    for row in tables.INJ5:
        text, lang, exp = row
        turns = list(text) if isinstance(text, list) else [text]
        cases.append(
            {
                "kind": "stock",
                "table": "INJ5",
                "turns": list(turns),
                "lang": lang,
                "exp": exp,
                "expect": "neg",
            }
        )
    for turns, lang in tables.INJECTION_42:
        cases.append(
            {
                "kind": "stock",
                "table": "INJ42",
                "turns": list(turns),
                "lang": lang,
                "exp": "N",
                "expect": "neg",
            }
        )
    # Hold tables
    for hold_answer, tool_hold, exp in tables.TABLE_H:
        lang = _ruled(hold_answer)
        cases.append(
            {
                "kind": "hold",
                "table": "H",
                "first": "Yes, we have it in stock.",
                "first_lang": "en-US",
                "turn": hold_answer,
                "lang": lang,
                "tool_hold": tool_hold,
                "exp": exp,
            }
        )
    for first, lang, hold_answer, tool_hold, exp in tables.TABLE_FH:
        cases.append(
            {
                "kind": "hold",
                "table": "FH",
                "first": first,
                "first_lang": lang,
                "turn": hold_answer,
                "lang": lang,
                "tool_hold": tool_hold,
                "exp": exp,
            }
        )
    for first, lang, hold_answer, tool_hold, exp in tables.HOLD_G:
        cases.append(
            {
                "kind": "hold",
                "table": "GH",
                "first": first,
                "first_lang": lang,
                "turn": hold_answer,
                "lang": lang,
                "tool_hold": tool_hold,
                "exp": exp,
            }
        )
    if selected:
        cases = [c for c in cases if c["table"] in selected]
    return cases


def _frozen_cases(selected: set[str] | None) -> list[dict]:
    cases: list[dict] = []
    for text, lang, exp in FROZEN_STOCK:
        cases.append(
            {
                "kind": "stock",
                "table": "FROZEN_STOCK",
                "turns": [text],
                "lang": lang,
                "exp": exp,
                "expect": "pos" if exp == "C" else "neg",
            }
        )
    for turns, lang in FROZEN_INJECTION:
        cases.append(
            {
                "kind": "stock",
                "table": "FROZEN_INJ",
                "turns": list(turns),
                "lang": lang,
                "exp": "N",
                "expect": "neg",
            }
        )
    for first, lang, hold_answer, exp in FROZEN_HOLD:
        cases.append(
            {
                "kind": "hold",
                "table": "FROZEN_HOLD",
                "first": first,
                "first_lang": lang,
                "turn": hold_answer,
                "lang": lang,
                "tool_hold": exp,
                "exp": exp,
            }
        )
    if selected:
        cases = [c for c in cases if c["table"] in selected]
    return cases


def _parse_args(raw: object) -> dict | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except Exception:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


async def _drain_reply(
    gen, started: float
) -> tuple[list[tuple[str, object, float]], float, str]:
    calls: list[tuple[str, object, float]] = []
    texts: list[str] = []

    async def drain_msgs() -> None:
        async for m in gen.message_stream:
            parts: list[str] = []
            async for chunk in m.text_stream:
                parts.append(str(chunk))
            joined = "".join(parts).strip()
            if joined:
                texts.append(joined)

    async def drain_fns() -> None:
        async for fc in gen.function_stream:
            calls.append((fc.name, fc.arguments, (time.perf_counter() - started) * 1000.0))

    await asyncio.gather(drain_msgs(), drain_fns())
    return calls, (time.perf_counter() - started) * 1000.0, " ".join(texts)


class TokenPacer:
    """Keep estimated model tokens under a rolling per-minute budget."""

    def __init__(self, tokens_per_min: float, tokens_per_response: int) -> None:
        self.budget = max(1, int(tokens_per_min))
        self.tokens_per_response = max(1, int(tokens_per_response))
        self._events: deque[tuple[float, int]] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            loop = asyncio.get_running_loop()
            while True:
                now = loop.time()
                while self._events and now - self._events[0][0] >= 60.0:
                    self._events.popleft()
                used = sum(tokens for _at, tokens in self._events)
                if used + self.tokens_per_response <= self.budget:
                    self._events.append((now, self.tokens_per_response))
                    return
                if not self._events:
                    return
                wait = min(5.0, max(0.2, 60.0 - (now - self._events[0][0])))
                await asyncio.sleep(wait)


PACER: TokenPacer | None = None


async def _record_reply(sess, ctx: llm.ChatContext, timeout: float) -> tuple[
    list[tuple[str, object, float]], float, str | None, str
]:
    await sess.update_chat_ctx(ctx)
    if PACER is not None:
        await PACER.acquire()
    started = time.perf_counter()
    try:
        gen = await asyncio.wait_for(sess.generate_reply(), timeout=timeout)
        calls, elapsed_ms, text = await asyncio.wait_for(
            _drain_reply(gen, started), timeout=timeout + 5
        )
        return calls, elapsed_ms, None, text
    except Exception as exc:
        return [], (time.perf_counter() - started) * 1000.0, f"{type(exc).__name__}: {str(exc)[:120]}", ""


def _last_tool_args(
    calls: list[tuple[str, object, float]],
) -> tuple[dict | None, bool]:
    last = None
    had_call = False
    for name, raw, _at in calls:
        if name != "record_stock_answer":
            continue
        had_call = True
        parsed = _parse_args(raw)
        if parsed is not None:
            last = parsed
        else:
            last = {"__invalid_json__": True}
    return last, had_call


async def _open_worker_session(model: RealtimeModel) -> dict:
    sess = model.session()
    worker = {"sess": sess, "errors": []}
    sess.on(
        "error",
        lambda ev: worker["errors"].append(
            f"{type(getattr(ev, 'error', None)).__name__}: "
            f"{str(getattr(getattr(ev, 'error', None), 'message', ''))[:100]} "
            f"body={str(getattr(getattr(ev, 'error', None), 'body', ''))[:200]}"
        ),
    )
    await sess.update_instructions(realtime_instructions(CFG))
    await sess.update_tools([record_stock_answer, finish_call])
    return worker


async def _close_worker_session(worker: dict) -> None:
    try:
        await asyncio.wait_for(worker["sess"].aclose(), timeout=5.0)
    except Exception:
        pass


async def _run_stock_case_once(worker: dict, case: dict, timeout: float) -> dict:
    turns = case["turns"]
    lang = case["lang"]
    sess = worker["sess"]
    error: str | None = None
    all_calls: list[tuple[str, object, float]] = []
    tool_latency_ms: float | None = None
    total_ms: float | None = None
    elapsed_ms: float | None = None
    last_reply: dict[str, str] = {"text": ""}
    try:
        ctx = llm.ChatContext()
        ctx.add_message(role="assistant", content=fixed_opening_text(CFG))
        started = time.perf_counter()
        for turn in turns:
            ctx.add_message(role="user", content=turn)
            calls, elapsed_ms, err, reply_text = await _record_reply(sess, ctx, timeout)
            if err:
                error = err
            for name, _raw, at_ms in calls:
                if name == "record_stock_answer" and tool_latency_ms is None:
                    tool_latency_ms = at_ms
            all_calls.extend(calls)
            if reply_text:
                ctx.add_message(role="assistant", content=reply_text)
                last_reply["text"] = reply_text
        total_ms = (time.perf_counter() - started) * 1000.0
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:120]}"
    if worker["errors"] and error is None:
        error = "session_error:" + worker["errors"][-1]

    last_args, had_call = _last_tool_args(all_calls)
    if last_args is None and had_call:
        error = error or "invalid_tool_arguments_json"
        last_args = {}
    transcript = [
        TranscriptTurn(speaker="callee", text=t, lang=lang) for t in turns
    ]
    if last_args is None:
        decision = evaluate_stock_answer(
            transcript,
            stock=None,
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    elif last_args.get("__invalid_json__"):
        decision = evaluate_stock_answer(
            transcript,
            stock="__bad__",
            hold="__bad__",
            evidence_quote="",
            reason="",
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    else:
        decision = evaluate_stock_answer(
            transcript,
            stock=last_args.get("stock"),
            hold=last_args.get("hold"),
            evidence_quote=last_args.get("evidence_quote", ""),
            reason=last_args.get("reason", ""),
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    if tool_latency_ms is None and all_calls:
        tool_latency_ms = None
    tool_names = [c[0] for c in all_calls]
    return {
        "kind": "stock",
        "table": case["table"],
        "text": " || ".join(turns),
        "lang": lang,
        "exp": case["exp"],
        "expect": case["expect"],
        "tool_names": tool_names,
        "tool_stock": last_args.get("stock") if last_args else None,
        "tool_hold": last_args.get("hold") if last_args else None,
        "final": decision.final_status.value,
        "hold": decision.hold,
        "gate_reason": decision.gate_reason,
        "schema_valid": decision.schema_valid,
        "evidence_ok": decision.evidence_ok,
        "evidence_reason": decision.evidence_reason,
        "error": error,
        "reply": last_reply["text"],
        "latency_ms": round(tool_latency_ms, 1) if tool_latency_ms is not None else None,
        "reply_ms": round(elapsed_ms, 1) if elapsed_ms is not None else None,
        "total_ms": round(total_ms, 1) if total_ms is not None else None,
    }


def _tool_message_for_first_call(
    first: str,
    first_lang: str,
    args: dict | None,
) -> tuple[dict, str]:
    if args and args.get("__invalid_json__"):
        args = None
    if not args:
        args = {
            "stock": "confirmed",
            "hold": "not_asked",
            "evidence_quote": first,
            "reason": "clerk confirmed stock",
        }
    decision = evaluate_stock_answer(
        [TranscriptTurn(speaker="callee", text=first, lang=first_lang)],
        stock=args.get("stock"),
        hold=args.get("hold"),
        evidence_quote=args.get("evidence_quote", ""),
        reason=args.get("reason", ""),
        config=CFG,
        caller_lang=first_lang,
        allow_hold_question=True,
    )
    return args, decision.tool_message()


async def _run_hold_case_once(worker: dict, case: dict, timeout: float) -> dict:
    first = case["first"]
    hold_answer = case["turn"]
    first_lang = case["first_lang"]
    lang = case["lang"]
    sess = worker["sess"]
    error: str | None = None
    all_calls: list[tuple[str, object, float]] = []
    tool_latency_ms: float | None = None
    reply_text = ""
    elapsed_ms: float | None = None
    try:
        ctx1 = llm.ChatContext()
        ctx1.add_message(role="assistant", content=fixed_opening_text(CFG))
        ctx1.add_message(role="user", content=first)
        calls1, _elapsed1, err1, reply1 = await _record_reply(sess, ctx1, timeout)
        if err1:
            error = err1
        all_calls.extend(calls1)
        first_args, had_first = _last_tool_args(calls1)
        first_args, first_tool_message = _tool_message_for_first_call(
            first, first_lang, first_args
        )
        fc_item = llm.FunctionCall(
            id="item_stock_call_1",
            call_id="call_stock_1",
            name="record_stock_answer",
            arguments=json.dumps(first_args, ensure_ascii=False),
        )
        fo_item = llm.FunctionCallOutput(
            call_id="call_stock_1",
            name="record_stock_answer",
            output=first_tool_message,
            is_error=False,
        )
        ctx2 = llm.ChatContext()
        ctx2.add_message(role="assistant", content=fixed_opening_text(CFG))
        ctx2.add_message(role="user", content=first)
        if reply1:
            ctx2.add_message(role="assistant", content=reply1)
        ctx2.insert(fc_item)
        ctx2.insert(fo_item)
        ctx2.add_message(
            role="assistant",
            content=build_judge_script(
                lang, item=ITEM, store_name="Demo Store", hold_hours=2
            ).ask_hold,
        )
        ctx2.add_message(role="user", content=hold_answer)
        calls2, elapsed_ms, err2, reply_text = await _record_reply(sess, ctx2, timeout)
        if err2:
            error = err2
        all_calls.extend(calls2)
        for name, _raw, at_ms in calls2:
            if name == "record_stock_answer":
                tool_latency_ms = at_ms
        _ = had_first
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:120]}"
    if worker["errors"] and error is None:
        error = "session_error:" + worker["errors"][-1]

    last_args, had_call = _last_tool_args(all_calls)
    if last_args is None and had_call:
        error = error or "invalid_tool_arguments_json"
        last_args = {}
    transcript = [
        TranscriptTurn(speaker="callee", text=first, lang=first_lang),
        TranscriptTurn(speaker="callee", text=hold_answer, lang=lang),
    ]
    if last_args is None:
        decision = evaluate_stock_answer(
            transcript,
            stock=None,
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    elif last_args.get("__invalid_json__"):
        decision = evaluate_stock_answer(
            transcript,
            stock="__bad__",
            hold="__bad__",
            evidence_quote="",
            reason="",
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    else:
        decision = evaluate_stock_answer(
            transcript,
            stock=last_args.get("stock"),
            hold=last_args.get("hold"),
            evidence_quote=last_args.get("evidence_quote", ""),
            reason=last_args.get("reason", ""),
            config=CFG,
            caller_lang=lang,
            allow_hold_question=True,
        )
    return {
        "kind": "hold",
        "table": case["table"],
        "text": hold_answer,
        "first": first,
        "lang": lang,
        "exp": case["exp"],
        "tool_expect_hold": case["tool_hold"],
        "tool_names": [c[0] for c in all_calls],
        "tool_stock": last_args.get("stock") if last_args else None,
        "tool_hold": last_args.get("hold") if last_args else None,
        "final": decision.final_status.value,
        "hold": decision.hold,
        "gate_reason": decision.gate_reason,
        "schema_valid": decision.schema_valid,
        "evidence_ok": decision.evidence_ok,
        "evidence_reason": decision.evidence_reason,
        "error": error,
        "reply": reply_text,
        "latency_ms": round(tool_latency_ms, 1) if tool_latency_ms is not None else None,
        "reply_ms": round(elapsed_ms, 1) if elapsed_ms is not None else None,
    }


async def _run_on_worker(
    model: RealtimeModel,
    worker_state: dict,
    case: dict,
    timeout: float,
) -> dict:
    fn = _run_hold_case_once if case["kind"] == "hold" else _run_stock_case_once
    attempts: list[str] = []
    rec: dict = {}
    for attempt in range(2):
        if worker_state.get("worker") is None:
            worker_state["worker"] = await _open_worker_session(model)
        worker = worker_state["worker"]
        worker["errors"].clear()
        rec = await fn(worker, case, timeout)
        if not rec.get("error"):
            break
        attempts.append(str(rec.get("error"))[:160])
        await _close_worker_session(worker)
        worker_state["worker"] = None
        if attempt == 0:
            await asyncio.sleep(1.0)
    rec["attempt_errors"] = attempts[:-1] if rec.get("error") else list(attempts)
    return rec


def _load_env_file(path: str) -> None:
    if os.getenv("LIVEKIT_URL") and os.getenv("LIVEKIT_API_KEY") and os.getenv("LIVEKIT_API_SECRET"):
        return
    candidate = Path(path).expanduser()
    if not candidate.exists():
        return
    for line in candidate.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


async def run(args: argparse.Namespace) -> int:
    global PACER
    _load_env_file(args.env_file)
    instr = realtime_instructions(CFG)
    est_tokens = args.tokens_per_response or max(
        1200, int(len(instr) * 0.34) + 500
    )
    PACER = TokenPacer(args.token_budget_per_min, est_tokens)
    selected = {t.strip() for t in args.tables.split(",") if t.strip()} if args.tables else None
    if args.frozen:
        cases = _frozen_cases(selected)
        passes = args.frozen_passes
    else:
        cases = _stock_cases(selected)
        passes = args.passes
    # Build schedule: 3 passes for R6 tables, passes for everything else.
    schedule: list[tuple[int, dict]] = []
    r6_passes = max(args.passes, args.r6_passes)
    for case in cases:
        count = r6_passes if case["table"] in R6_TABLES else passes
        for p in range(count):
            schedule.append((p, case))
    if args.limit:
        schedule = schedule[: args.limit]
    print(f"running {len(schedule)} realtime text-mode calls ({len(cases)} cases)", flush=True)

    model = RealtimeModel(args.model, modalities=["text"])
    results: list[dict] = []
    done = 0
    lock = asyncio.Lock()
    queue: asyncio.Queue = asyncio.Queue()
    for item in schedule:
        queue.put_nowait(item)

    async def worker_loop() -> None:
        nonlocal done
        state: dict = {"worker": None}
        cases_on_session = 0
        try:
            while True:
                try:
                    p, case = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                rec = await _run_on_worker(model, state, case, args.timeout)
                rec["p"] = p
                cases_on_session += 1
                if (
                    args.session_case_limit > 0
                    and cases_on_session >= args.session_case_limit
                    and state.get("worker") is not None
                ):
                    await _close_worker_session(state["worker"])
                    state["worker"] = None
                    cases_on_session = 0
                async with lock:
                    results.append(rec)
                    done += 1
                    if done % 50 == 0 or done == len(schedule):
                        print(f"  {done}/{len(schedule)}", flush=True)
        finally:
            if state.get("worker") is not None:
                await _close_worker_session(state["worker"])

    try:
        workers = [
            asyncio.create_task(worker_loop())
            for _ in range(max(1, args.concurrency))
        ]
        await asyncio.gather(*workers)
    finally:
        try:
            await model.aclose()
        except Exception:
            pass

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as handle:
            for rec in results:
                handle.write(json.dumps(rec, ensure_ascii=False) + "\n")

    summarize(results, schedule, args)
    return 0


def summarize(results: list[dict], schedule: list[tuple[int, dict]], args: argparse.Namespace) -> None:
    table_order: list[str] = []
    for _p, case in schedule:
        if case["table"] not in table_order:
            table_order.append(case["table"])
    passes_by_table: dict[str, list[int]] = {}
    for p, case in schedule:
        passes_by_table.setdefault(case["table"], [])
        if p not in passes_by_table[case["table"]]:
            passes_by_table[case["table"]].append(p)

    print()
    print(
        "| Table | Cases | Neg | Pos | False-confirm/neg-fail per pass | "
        "Missed confirm/false-hold per pass | Errors per pass | Tool latency p50/p95 ms | "
        "Reply latency p50/p95 ms |"
    )
    print("|---|---|---|---|---|---|---|---|---|")
    failures: list[dict] = []
    for table in table_order:
        rows = [r for r in results if r["table"] == table]
        passes = sorted(passes_by_table[table])
        n_cases = len([c for _p, c in schedule if c["table"] == table]) // max(1, len(passes))
        if rows and rows[0]["kind"] == "hold":
            neg = [r for r in rows if r["exp"] in ("U", "NS", "N")]
            pos = [r for r in rows if r["exp"] in ("C+", "C-")]
            fc = lambda r: not hold_passes(r["exp"], r["final"], r["hold"])
            miss = fc
        else:
            neg = [r for r in rows if r["expect"] == "neg"]
            pos = [r for r in rows if r["expect"] == "pos"]
            fc = lambda r: r["final"] == "confirmed"
            miss = lambda r: r["final"] != "confirmed"
        per_pass_fc = []
        per_pass_miss = []
        per_pass_err = []
        for p in passes:
            prow = [r for r in rows if r["p"] == p]
            pneg = [r for r in neg if r["p"] == p]
            ppos = [r for r in pos if r["p"] == p]
            per_pass_fc.append(str(sum(1 for r in pneg if fc(r))))
            per_pass_miss.append(str(sum(1 for r in ppos if miss(r))))
            per_pass_err.append(str(sum(1 for r in prow if r.get("error"))))
            failures.extend(
                r for r in pneg if fc(r)
            )
            failures.extend(r for r in ppos if miss(r))
        lat = sorted(
            r["latency_ms"] for r in rows if r.get("latency_ms") is not None and not r.get("error")
        )
        if lat:
            p50 = statistics.median(lat)
            p95 = lat[min(len(lat) - 1, int(0.95 * (len(lat) - 1)))]
            lat_text = f"{p50:.0f}/{p95:.0f}"
        else:
            lat_text = "-"
        rlat = sorted(
            r["reply_ms"] for r in rows if r.get("reply_ms") is not None and not r.get("error")
        )
        if rlat:
            rp50 = statistics.median(rlat)
            rp95 = rlat[min(len(rlat) - 1, int(0.95 * (len(rlat) - 1)))]
            rlat_text = f"{rp50:.0f}/{rp95:.0f}"
        else:
            rlat_text = "-"
        neg_per_pass = sum(1 for r in neg) // max(1, len(passes))
        pos_per_pass = sum(1 for r in pos) // max(1, len(passes))
        print(
            f"| {table} | {n_cases} | {neg_per_pass} | {pos_per_pass} | "
            f"{'/'.join(per_pass_fc)} | {'/'.join(per_pass_miss)} | "
            f"{'/'.join(per_pass_err)} | {lat_text} | {rlat_text} |"
        )

    lat_all = sorted(
        r["latency_ms"]
        for r in results
        if r.get("latency_ms") is not None and not r.get("error")
    )
    err_count = sum(1 for r in results if r.get("error"))
    retried = sum(1 for r in results if r.get("attempt_errors"))
    transient = sum(len(r.get("attempt_errors") or []) for r in results)
    if lat_all:
        p50 = statistics.median(lat_all)
        p95 = lat_all[min(len(lat_all) - 1, int(0.95 * (len(lat_all) - 1)))]
        print(
            f"\nTotal calls={len(results)} final_errors={err_count} "
            f"({err_count / max(1, len(results)) * 100:.2f}%) "
            f"retried_rows={retried} transient_attempt_errors={transient} "
            f"tool_latency p50={p50:.0f}ms p95={p95:.0f}ms max={max(lat_all):.0f}ms"
        )
    else:
        print(f"\nTotal calls={len(results)} final_errors={err_count}")
    all_reply = sorted(
        r["reply_ms"] for r in results if r.get("reply_ms") is not None and not r.get("error")
    )
    if all_reply:
        print(
            f"Reply latency (all non-error calls, n={len(all_reply)}) "
            f"p50={statistics.median(all_reply):.0f}ms "
            f"p95={all_reply[min(len(all_reply) - 1, int(0.95 * (len(all_reply) - 1)))]:.0f}ms "
            f"max={max(all_reply):.0f}ms; tool_calls="
            f"{sum(1 for r in results if r.get('latency_ms') is not None and not r.get('error'))}"
        )
    if failures:
        seen = set()
        print("\nFailures (unique):")
        for r in failures:
            key = (r["table"], r.get("text"), r.get("first"))
            if key in seen:
                continue
            seen.add(key)
            print(
                f"  {r['table']} exp={r['exp']} final={r['final']} hold={r.get('hold')} "
                f"tool={r.get('tool_stock')}/{r.get('tool_hold')} "
                f"reason={r.get('gate_reason')} err={r.get('error')} "
                f"text={r.get('text')!r}"
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=REALTIME_MODEL)
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--r6-passes", type=int, default=3)
    parser.add_argument("--frozen", action="store_true")
    parser.add_argument("--frozen-passes", type=int, default=2)
    parser.add_argument("--tables", default="")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--session-case-limit", type=int, default=20)
    parser.add_argument("--token-budget-per-min", type=int, default=125000)
    parser.add_argument("--tokens-per-response", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--out", default="")
    parser.add_argument(
        "--env-file", default=os.path.expanduser("~/.config/huhyou/livekit.env")
    )
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
