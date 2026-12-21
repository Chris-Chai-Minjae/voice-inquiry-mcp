"""Sandbox Mock Store IVR Simulator and CLI demo runner."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from voice_inquiry_mcp.classifier import ClassifierHold, ClassifierOutput, ClassifierStock
from voice_inquiry_mcp.etiquette import EtiquetteGate, load_etiquette_policy
from voice_inquiry_mcp.extractor import (
    extraction_from_gate_outcome,
    render_sms_receipt,
)
from voice_inquiry_mcp.hold_detector import HoldDetector
from voice_inquiry_mcp.ivr import IvrNavigator
from voice_inquiry_mcp.judge_line import JudgeLineConfig
from voice_inquiry_mcp.judge_realtime import evaluate_stock_gate
from voice_inquiry_mcp.models import (
    CallResult,
    InquiryStatus,
    IvrMode,
    TranscriptTurn,
)
from voice_inquiry_mcp.personas import load_persona
from voice_inquiry_mcp.safety import PreDialGuard, diagnose_sip_error
from voice_inquiry_mcp.whisper import WhisperManager

SandboxOutcome = Literal["confirmed", "denied", "uncertain", "sip_480", "timeout", "no_answer"]


@dataclass(frozen=True)
class _LangScript:
    ivr_stage1: str
    ivr_stage2: str
    hold_prompt: str
    human_greeting: str
    inquiry_template: str
    reply_confirmed: str
    reply_denied: str
    reply_uncertain: str
    whisper_followup: str


_SCRIPTS: dict[str, _LangScript] = {
    "en-US": _LangScript(
        ivr_stage1="Welcome to Demo Store. Press 1 for store inventory, press 2 for hours.",
        ivr_stage2="For flagship floor stock press 2, for returns press 9.",
        hold_prompt="Please hold while we transfer your call to a store associate. [hold music]",
        human_greeting="Hello, how can I help you today?",
        inquiry_template="Hi, could you check if you have {item} in stock right now?",
        reply_confirmed="Yes, we have {item} in stock and ready for pickup today.",
        reply_denied="Sorry, {item} is completely out of stock right now.",
        reply_uncertain="Maybe next Tuesday, I'm not sure yet. Let me check later.",
        whisper_followup="Got it — could you also let me know if you can hold one for 2 hours?",
    ),
    "ko-KR": _LangScript(
        ivr_stage1="데모 매장입니다. 재고 문의는 1번, 영업시간 안내는 2번을 눌러주세요.",
        ivr_stage2="매장 직원 연결은 2번, 교환 및 환불은 9번을 눌러주세요.",
        hold_prompt="잠시만 기다려 주세요. 담당 직원에게 연결 중입니다. [hold music]",
        human_greeting="여보세요, 무엇을 도와드릴까요?",
        inquiry_template="안녕하세요, 지금 {item} 재고가 있는지 확인 부탁드립니다.",
        reply_confirmed="네, {item} 재고 있습니다. 오늘 바로 구매 가능합니다.",
        reply_denied="죄송합니다. {item} 제품은 현재 품절입니다.",
        reply_uncertain="아마 오후엔 있을 수도 있는데 잘 모르겠어요. 확인해 볼게요.",
        whisper_followup="혹시 2시간 정도 수령 보류가 가능한지도 여쭤봐도 될까요?",
    ),
    "ja-JP": _LangScript(
        ivr_stage1="デモストアです。在庫確認は1番、営業時間は2番を押してください。",
        ivr_stage2="店舗スタッフへのお繋ぎは2番、返品は9番を押してください。",
        hold_prompt="そのままお待ちください。担当スタッフにお繋ぎいたします。[hold music]",
        human_greeting="もしもし、お待たせいたしました。ご用件をどうぞ。",
        inquiry_template="恐れ入ります、ただいま{item}の在庫はございますでしょうか。",
        reply_confirmed="はい、{item}は在庫あります。本日ご来店いただけます。",
        reply_denied="申し訳ありません、ただいま在庫切れとなっております。",
        reply_uncertain="確認してみます。たぶん来週以降かもしれません。",
        whisper_followup="念のため、2時間ほどお取り置きは可能でしょうか。",
    ),
}


def _script_for(lang: str) -> _LangScript:
    canonical = load_etiquette_policy(lang).lang
    return _SCRIPTS.get(canonical, _SCRIPTS["en-US"])


def run_sandbox_call(
    *,
    target_number: str,
    item: str,
    lang: str = "en-US",
    caller_lang: str = "en-US",
    target_name: str = "Demo Store",
    country: str | None = None,
    outcome: SandboxOutcome = "confirmed",
    custom_reply: str | None = None,
    ivr_mode: IvrMode = IvrMode.AUTO,
    preset_digits: list[str] | None = None,
    whisper_instruction: str | None = None,
    persona: str = "personal",
    dry_run: bool = True,
    guard: PreDialGuard | None = None,
    whisper_manager: WhisperManager | None = None,
    call_id: str | None = None,
) -> CallResult:
    """Run a complete offline E2E simulated call with ARS, hold, whisper, and etiquette."""
    cid = call_id or f"call_{uuid.uuid4().hex[:8]}"
    safety_guard = guard or PreDialGuard()
    whispers = whisper_manager or WhisperManager()
    policy = load_etiquette_policy(lang)
    persona_profile = load_persona(persona)
    script = _script_for(lang)

    # Step 1: Pre-dial safety guard.
    check = safety_guard.check(
        target_number,
        country=country,
        dry_run=dry_run,
        consume_quota=True,
    )
    if not check.allowed:
        sip_code = check.diagnostic.code if check.diagnostic else 403
        receipt = render_sms_receipt(
            target_name=target_name,
            target_number=check.normalized_number or target_number,
            item=item,
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            etiquette_verified=False,
            sip_diagnostic=check.diagnostic,
            dry_run=dry_run,
        )
        return CallResult(
            call_id=cid,
            target_name=target_name,
            target_number=check.normalized_number or target_number,
            lang=policy.lang,
            item=item,
            persona=persona_profile.id,
            dry_run=dry_run,
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            follow_up_needed=True,
            sip_status=sip_code,
            sip_diagnostic=check.diagnostic,
            sms_receipt=receipt,
            max_duration_sec=check.max_duration_sec,
            error=check.reason,
        )

    # Step 2: Simulated SIP failure outcomes (no auto-redial).
    if outcome in ("sip_480", "timeout", "no_answer"):
        code = 480 if outcome in ("sip_480", "no_answer") else 408
        reason = {
            "sip_480": "Temporarily Unavailable",
            "timeout": "Request Timeout",
            "no_answer": "No Answer",
        }[outcome]
        diag = diagnose_sip_error(code, check.normalized_number, reason)
        receipt = render_sms_receipt(
            target_name=target_name,
            target_number=check.normalized_number,
            item=item,
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            etiquette_verified=False,
            sip_diagnostic=diag,
            dry_run=dry_run,
        )
        return CallResult(
            call_id=cid,
            target_name=target_name,
            target_number=check.normalized_number,
            lang=policy.lang,
            item=item,
            persona=persona_profile.id,
            dry_run=dry_run,
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            follow_up_needed=True,
            sip_status=code,
            sip_diagnostic=diag,
            sms_receipt=receipt,
            max_duration_sec=check.max_duration_sec,
            error=diag.explanation,
        )

    # Step 3: 2-stage IVR DTMF navigation.
    transcript: list[TranscriptTurn] = []
    nav = IvrNavigator(
        mode=ivr_mode,
        preset_digits=preset_digits if ivr_mode == IvrMode.PRESET else None,
    )
    t_ms = 500
    for stage_prompt, guided_digit in (
        (script.ivr_stage1, "1"),
        (script.ivr_stage2, "2"),
    ):
        transcript.append(
            TranscriptTurn(speaker="ivr", text=stage_prompt, lang=policy.lang, timestamp_ms=t_ms)
        )
        decision = nav.next_step(
            stage_prompt,
            timestamp_ms=t_ms + 300,
            guided_digit=guided_digit if ivr_mode == IvrMode.GUIDED else None,
        )
        if decision.digit:
            transcript.append(
                TranscriptTurn(
                    speaker="system",
                    text=f"[DTMF] sent '{decision.digit}' ({decision.reason})",
                    lang=policy.lang,
                    timestamp_ms=t_ms + 350,
                )
            )
        t_ms += 1500

    # Step 4: Hold-music detection & auto-resume.
    hold = HoldDetector()
    transcript.append(
        TranscriptTurn(speaker="ivr", text=script.hold_prompt, lang=policy.lang, timestamp_ms=t_ms)
    )
    hold.observe(script.hold_prompt, is_music=True, timestamp_ms=t_ms)
    transcript.append(
        TranscriptTurn(
            speaker="system",
            text="[HOLD] agent speech suppressed while waiting",
            lang=policy.lang,
            timestamp_ms=t_ms + 500,
        )
    )
    t_ms += 2000

    transcript.append(
        TranscriptTurn(
            speaker="callee",
            text=script.human_greeting,
            lang=policy.lang,
            timestamp_ms=t_ms,
        )
    )
    hold.observe(script.human_greeting, is_music=False, timestamp_ms=t_ms)
    t_ms += 400

    # Step 5: Main inquiry utterance (with persona confidentiality guard).
    inquiry_text, blocked_inquiry = persona_profile.redact_blocked_phrases(
        script.inquiry_template.format(item=item)
    )
    if blocked_inquiry:
        transcript.append(
            TranscriptTurn(
                speaker="system",
                text=f"[CONFIDENTIALITY] redacted {len(blocked_inquiry)} blocked term(s) for persona '{persona_profile.id}'",
                lang=policy.lang,
                timestamp_ms=t_ms,
            )
        )
    transcript.append(
        TranscriptTurn(speaker="agent", text=inquiry_text, lang=policy.lang, timestamp_ms=t_ms)
    )
    t_ms += 1200

    # Optional Live Whisper queued mid-call -> injected -> consumed without leaking raw text.
    if whisper_instruction:
        whispers.queue(cid, whisper_instruction, timestamp_ms=t_ms - 600)
    pending_whispers = whispers.inject_pending(cid, timestamp_ms=t_ms)
    if pending_whispers:
        safe_followup = whispers.sanitize_agent_utterance(
            script.whisper_followup, pending_whispers
        )
        safe_followup, blocked_followup = persona_profile.redact_blocked_phrases(safe_followup)
        if blocked_followup:
            transcript.append(
                TranscriptTurn(
                    speaker="system",
                    text=f"[CONFIDENTIALITY] redacted {len(blocked_followup)} blocked term(s) for persona '{persona_profile.id}'",
                    lang=policy.lang,
                    timestamp_ms=t_ms,
                )
            )
        transcript.append(
            TranscriptTurn(
                speaker="system",
                text=f"[WHISPER] injected {len(pending_whispers)} private instruction(s)",
                lang=policy.lang,
                timestamp_ms=t_ms,
            )
        )
        transcript.append(
            TranscriptTurn(
                speaker="agent",
                text=safe_followup,
                lang=policy.lang,
                timestamp_ms=t_ms + 200,
            )
        )
        whispers.consume_injected(cid, timestamp_ms=t_ms + 250)
        t_ms += 1000

    # Step 6: Callee response.
    if custom_reply is not None:
        callee_reply = custom_reply
    elif outcome == "confirmed":
        callee_reply = script.reply_confirmed.format(item=item)
    elif outcome == "denied":
        callee_reply = script.reply_denied.format(item=item)
    else:
        callee_reply = script.reply_uncertain.format(item=item)

    transcript.append(
        TranscriptTurn(speaker="callee", text=callee_reply, lang=policy.lang, timestamp_ms=t_ms)
    )
    t_ms += 1000

    # Step 7: 3-state EtiquetteGate verification before end_call / SIP BYE.
    gate = EtiquetteGate(lang=policy.lang)
    gate.record_agent_turn(policy.default_farewell, playback_completed=False)
    blocked = gate.can_end_call()
    assert not blocked.allowed, "EtiquetteGate must block while playback_completed=False"
    gate.mark_playback_completed()
    allowed = gate.can_end_call()
    transcript.append(
        TranscriptTurn(
            speaker="agent",
            text=policy.default_farewell,
            lang=policy.lang,
            timestamp_ms=t_ms,
            playback_completed=True,
        )
    )
    t_ms += int(allowed.wait_sec * 1000)

    # Step 8: Anti-hallucination receipt from the scripted outcome + veto layer.
    scripted_stock = {
        "confirmed": ClassifierStock.CONFIRMED,
        "denied": ClassifierStock.NOT_IN_STOCK,
    }.get(outcome, ClassifierStock.UNCERTAIN)
    scripted_hold = (
        ClassifierHold.NOT_ASKED
        if scripted_stock != ClassifierStock.UNCERTAIN
        else ClassifierHold.UNCLEAR
    )
    scripted_verdict = ClassifierOutput(
        stock=scripted_stock,
        hold=scripted_hold,
        evidence_quote=callee_reply,
        reason="scripted sandbox outcome",
    )
    gate_outcome = evaluate_stock_gate(
        transcript,
        classifier=scripted_verdict,
        tool_status=None,
        config=JudgeLineConfig(
            live_mode=not dry_run,
            item=item,
            store_name=target_name,
        ),
        caller_lang=caller_lang,
        allow_reask=False,
        allow_hold_question=False,
    )
    extracted = extraction_from_gate_outcome(
        gate_outcome, transcript, caller_lang=caller_lang
    )
    sip_diag = diagnose_sip_error(200, check.normalized_number, "OK")
    receipt = render_sms_receipt(
        target_name=target_name,
        target_number=check.normalized_number,
        item=item,
        status=extracted.status,
        confidence=extracted.confidence,
        evidence_quote=extracted.evidence_quote,
        etiquette_verified=gate.verified,
        ivr_path=nav.path,
        sip_diagnostic=sip_diag,
        dry_run=dry_run,
    )

    return CallResult(
        call_id=cid,
        target_name=target_name,
        target_number=check.normalized_number,
        lang=policy.lang,
        item=item,
        persona=persona_profile.id,
        dry_run=dry_run,
        status=extracted.status,
        confidence=extracted.confidence,
        evidence_quote=extracted.evidence_quote,
        translated_quote=extracted.translated_quote,
        follow_up_needed=extracted.follow_up_needed,
        ivr_path=nav.path,
        etiquette_verified=gate.verified,
        etiquette_state=gate.state,
        hold_events=hold.events,
        whisper_queue=whispers.get_queue(cid),
        sip_status=200,
        sip_diagnostic=sip_diag,
        sms_receipt=receipt,
        transcript=transcript,
        duration_sec=round(t_ms / 1000.0, 2),
        max_duration_sec=check.max_duration_sec,
    )


def format_demo_report(result: CallResult) -> str:
    """Pretty-print a sandbox call trace for the CLI hackathon demo."""
    lines = [
        "=== voice-inquiry-mcp Sandbox Demo ===",
        f"Call ID   : {result.call_id} (dry_run={result.dry_run})",
        f"Target    : {result.target_name} ({result.target_number}) [{result.lang}]",
        f"Item      : {result.item}",
        "",
        "--- Transcript Trace ---",
    ]
    for turn in result.transcript:
        lines.append(f"[{turn.timestamp_ms:>5}ms] {turn.speaker.upper():<6}: {turn.text}")
    lines.extend(
        [
            "",
            "--- Audit & Safety ---",
            f"IVR Path  : {' -> '.join(s.digit_sent for s in result.ivr_path) or 'none'}",
            f"Hold Evts : {len(result.hold_events)} ({', '.join(e['type'] for e in result.hold_events)})",
            f"Whispers  : {len(result.whisper_queue)} ({', '.join(w.status.value for w in result.whisper_queue) or 'none'})",
            f"Etiquette : {result.etiquette_state.value} (verified={result.etiquette_verified})",
            f"Verdict   : {result.status.value.upper()} (confidence={result.confidence:.2f})",
            "",
            "--- SMS Proof Receipt ---",
            result.sms_receipt,
        ]
    )
    return "\n".join(lines)
