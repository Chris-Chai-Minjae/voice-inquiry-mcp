"""Judge-facing phone line: routing, caps, language menu, and conversations."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Literal

from voice_inquiry_mcp.classifier import (
    DEFAULT_CLASSIFIER_MODEL,
    DEFAULT_CLASSIFIER_TIMEOUT_SEC,
    ClassifierHold,
    ClassifierOutput,
)
from voice_inquiry_mcp.etiquette import EtiquetteGate, HangupDecision
from voice_inquiry_mcp.extractor import (
    ExtractionOutput,
    downgrade_to_uncertain,
    extract_evidence,
    is_non_answer_reply,
    render_sms_receipt,
    veto_hold_text,
)
from voice_inquiry_mcp.speech_text import normalize_tts_text
from voice_inquiry_mcp.hold_detector import HoldDetector, HoldTransition
from voice_inquiry_mcp.ivr import IvrDecision, IvrNavigator
from voice_inquiry_mcp.models import (
    CallResult,
    EtiquetteState,
    InquiryStatus,
    IvrMode,
    TranscriptTurn,
)
from voice_inquiry_mcp.safety import diagnose_sip_error

logger = logging.getLogger("voice-inquiry-mcp.judge-line")

JUDGE_AGENT_NAME = "voice-inquiry-mcp"
JUDGE_SANDBOX_AGENT_NAME = "voice-inquiry-sandbox-ivr"
JUDGE_MAX_CALL_SECONDS = 300
JUDGE_DEFAULT_LANGUAGE = "en-US"
JUDGE_LANGUAGE_BY_DIGIT: dict[str, str] = {
    "1": "en-US",
    "2": "ko-KR",
    "3": "ja-JP",
}
JUDGE_LANGUAGE_MENU_TIMEOUT_SEC = 3.0
JUDGE_SILENCE_TIMEOUT_SEC = 20.0
JUDGE_LEDGER_SALT_DEFAULT = "voice-inquiry-judge-line"
JUDGE_PER_CALLER_DAILY_LIMIT = 3
JUDGE_GLOBAL_DAILY_LIMIT = 40


def _digits_only(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def is_same_phone_number(left: str | None, right: str | None) -> bool:
    """Compare phone numbers across formatting, including US `+1` vs 10-digit form."""
    a = _digits_only(left)
    b = _digits_only(right)
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) == 11 and a.startswith("1") and b == a[1:]:
        return True
    if len(b) == 11 and b.startswith("1") and a == b[1:]:
        return True
    return False


def is_outbound_caller(caller_number: str | None, outbound_number: str | None) -> bool:
    """Return True when the SIP caller ID is our own outbound trunk number."""
    return is_same_phone_number(caller_number, outbound_number)


def route_inbound_call(caller_number: str | None, outbound_number: str | None) -> str:
    """Route loopback calls to the mock store and every other caller to judge mode."""
    return "sandbox_ivr" if is_outbound_caller(caller_number, outbound_number) else "judge"


def caller_from_sip_attributes(attributes: dict[str, Any] | None) -> str:
    """Read the caller phone number from LiveKit SIP participant attributes."""
    if not isinstance(attributes, dict):
        return ""
    for key in ("sip.phoneNumber", "sip.callerNumber"):
        value = attributes.get(key)
        if value:
            return str(value).strip()
    return ""


def _clamp_int(value: Any, default: int, minimum: int, maximum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed < minimum:
        parsed = default if default >= minimum else minimum
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def _clamp_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def judge_live_mode_enabled() -> bool:
    return _parse_bool(os.getenv("JUDGE_LINE_LIVE_MODE"), False)


@dataclass(frozen=True)
class JudgeLineConfig:
    """Environment-driven configuration for the judge phone line."""

    live_mode: bool = False
    outbound_number: str = ""
    judge_number: str = ""
    store_name: str = "Demo Store"
    item: str = "Trail Shoes"
    hold_hours: int = 2
    max_call_seconds: int = JUDGE_MAX_CALL_SECONDS
    per_caller_daily_limit: int = JUDGE_PER_CALLER_DAILY_LIMIT
    global_daily_limit: int = JUDGE_GLOBAL_DAILY_LIMIT
    language_menu_timeout_sec: float = JUDGE_LANGUAGE_MENU_TIMEOUT_SEC
    silence_timeout_sec: float = JUDGE_SILENCE_TIMEOUT_SEC
    ledger_salt: str = JUDGE_LEDGER_SALT_DEFAULT
    tts_voice_id: str = "hpp4J3VqNfWAUOO0d1Us"
    stt_model: str = "scribe_v2"
    sip_outbound_trunk_id: str = ""
    classifier_model: str = DEFAULT_CLASSIFIER_MODEL
    classifier_timeout_sec: float = DEFAULT_CLASSIFIER_TIMEOUT_SEC

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "max_call_seconds",
            _clamp_int(self.max_call_seconds, JUDGE_MAX_CALL_SECONDS, 1, JUDGE_MAX_CALL_SECONDS),
        )
        object.__setattr__(
            self,
            "per_caller_daily_limit",
            _clamp_int(self.per_caller_daily_limit, JUDGE_PER_CALLER_DAILY_LIMIT, 1, 1000),
        )
        object.__setattr__(
            self,
            "global_daily_limit",
            _clamp_int(self.global_daily_limit, JUDGE_GLOBAL_DAILY_LIMIT, 1, 10000),
        )
        object.__setattr__(
            self,
            "hold_hours",
            _clamp_int(self.hold_hours, 2, 1, 24),
        )
        object.__setattr__(
            self,
            "language_menu_timeout_sec",
            _clamp_float(
                self.language_menu_timeout_sec,
                JUDGE_LANGUAGE_MENU_TIMEOUT_SEC,
                0.5,
                10.0,
            ),
        )
        object.__setattr__(
            self,
            "silence_timeout_sec",
            _clamp_float(
                self.silence_timeout_sec,
                JUDGE_SILENCE_TIMEOUT_SEC,
                5.0,
                120.0,
            ),
        )
        object.__setattr__(
            self,
            "classifier_timeout_sec",
            _clamp_float(
                self.classifier_timeout_sec,
                DEFAULT_CLASSIFIER_TIMEOUT_SEC,
                0.5,
                10.0,
            ),
        )

    @classmethod
    def from_env(cls) -> "JudgeLineConfig":
        return cls(
            live_mode=judge_live_mode_enabled(),
            outbound_number=os.getenv("JUDGE_LINE_OUTBOUND_NUMBER", "").strip(),
            judge_number=os.getenv("JUDGE_LINE_NUMBER", "").strip(),
            store_name=os.getenv("JUDGE_LINE_STORE_NAME", "Demo Store").strip() or "Demo Store",
            item=os.getenv("JUDGE_LINE_ITEM", "Trail Shoes").strip() or "Trail Shoes",
            hold_hours=_clamp_int(os.getenv("JUDGE_LINE_HOLD_HOURS"), 2, 1, 24),
            max_call_seconds=_clamp_int(
                os.getenv("JUDGE_LINE_MAX_CALL_SECONDS"),
                JUDGE_MAX_CALL_SECONDS,
                1,
                JUDGE_MAX_CALL_SECONDS,
            ),
            per_caller_daily_limit=_clamp_int(
                os.getenv("JUDGE_LINE_PER_CALLER_DAILY_LIMIT"),
                JUDGE_PER_CALLER_DAILY_LIMIT,
                1,
                1000,
            ),
            global_daily_limit=_clamp_int(
                os.getenv("JUDGE_LINE_GLOBAL_DAILY_LIMIT"),
                JUDGE_GLOBAL_DAILY_LIMIT,
                1,
                10000,
            ),
            language_menu_timeout_sec=_clamp_float(
                os.getenv("JUDGE_LINE_LANGUAGE_TIMEOUT_SEC"),
                JUDGE_LANGUAGE_MENU_TIMEOUT_SEC,
                0.5,
                10.0,
            ),
            silence_timeout_sec=_clamp_float(
                os.getenv("JUDGE_LINE_SILENCE_TIMEOUT_SEC"),
                JUDGE_SILENCE_TIMEOUT_SEC,
                5.0,
                120.0,
            ),
            ledger_salt=os.getenv("JUDGE_LINE_LEDGER_SALT", "").strip(),
            tts_voice_id=os.getenv(
                "JUDGE_LINE_TTS_VOICE_ID", "hpp4J3VqNfWAUOO0d1Us"
            ).strip()
            or "hpp4J3VqNfWAUOO0d1Us",
            stt_model=os.getenv("JUDGE_LINE_STT_MODEL", "scribe_v2").strip() or "scribe_v2",
            sip_outbound_trunk_id=os.getenv("LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "").strip(),
            classifier_model=os.getenv(
                "JUDGE_LINE_CLASSIFIER_MODEL", DEFAULT_CLASSIFIER_MODEL
            ).strip()
            or DEFAULT_CLASSIFIER_MODEL,
            classifier_timeout_sec=_clamp_float(
                os.getenv("JUDGE_LINE_CLASSIFIER_TIMEOUT_SEC"),
                DEFAULT_CLASSIFIER_TIMEOUT_SEC,
                0.5,
                10.0,
            ),
        )


@dataclass(frozen=True)
class JudgeLineGuardDecision:
    allowed: bool
    reason: str
    caller_today_count: int
    global_today_count: int
    call_deadline_sec: float | None = None
    outbound_allowed: bool = False


class LedgerError(RuntimeError):
    pass


class JudgeLineGuard:
    """Daily caller/global caps, 5-minute duration cap, and no inbound-triggered outbound."""

    def __init__(
        self,
        config: JudgeLineConfig | None = None,
        *,
        clock: Callable[[], float] = time.time,
        ledger_path: str | Path | None = None,
        ledger_salt: str | None = None,
    ) -> None:
        self.config = config or JudgeLineConfig()
        self.max_call_seconds = _clamp_int(
            self.config.max_call_seconds,
            JUDGE_MAX_CALL_SECONDS,
            1,
            JUDGE_MAX_CALL_SECONDS,
        )
        self.per_caller_daily_limit = _clamp_int(
            self.config.per_caller_daily_limit,
            JUDGE_PER_CALLER_DAILY_LIMIT,
            1,
        )
        self.global_daily_limit = _clamp_int(
            self.config.global_daily_limit,
            JUDGE_GLOBAL_DAILY_LIMIT,
            1,
        )
        self._clock = clock
        self.ledger_path = str(ledger_path) if ledger_path else None
        self.ledger_salt = (
            ledger_salt if ledger_salt is not None else self.config.ledger_salt
        )
        self._day: str | None = None
        self._per_caller: dict[str, int] = {}
        self._global_count = 0

    @staticmethod
    def _day_key(now: float) -> str:
        return datetime.fromtimestamp(now, tz=timezone.utc).date().isoformat()

    @staticmethod
    def _caller_key(caller_number: str | None) -> str:
        digits = _digits_only(caller_number)
        if len(digits) == 10:
            return f"1{digits}"
        return digits

    def _ledger_key(self, caller_key: str) -> str:
        return hashlib.sha256(f"{self.ledger_salt}:{caller_key}".encode("utf-8")).hexdigest()

    def caller_hash(self, caller_number: str | None) -> str:
        """Return the salted ledger key for logging, never the phone number."""
        key = self._caller_key(caller_number)
        return self._ledger_key(key) if key else ""

    def _roll_day(self, now: float) -> None:
        key = self._day_key(now)
        if key != self._day:
            self._day = key
            self._per_caller.clear()
            self._global_count = 0

    def _fresh_ledger(self, now: float) -> dict[str, Any]:
        return {
            "day": self._day_key(now),
            "per_caller": {},
            "global_count": 0,
        }

    def initialize_ledger(self, *, now: float | None = None) -> bool:
        if self.ledger_path is None:
            return True
        moment_value = self._clock() if now is None else float(now)
        path = Path(self.ledger_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                return True
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(json.dumps(self._fresh_ledger(moment_value), sort_keys=True))
                handle.flush()
                os.fsync(handle.fileno())
            return True
        except FileExistsError:
            return True
        except OSError:
            logger.warning("judge-line ledger initialization failed", exc_info=True)
            return False

    def _parse_ledger(self, raw: str, now: float) -> dict[str, Any]:
        if not raw.strip():
            raise LedgerError("empty ledger")
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise LedgerError("corrupt ledger JSON") from exc
        if not isinstance(data, dict):
            raise LedgerError("ledger must be a JSON object")
        day = data.get("day")
        if not isinstance(day, str) or not day:
            raise LedgerError("ledger day missing")
        if day != self._day_key(now):
            return self._fresh_ledger(now)
        per_caller_raw = data.get("per_caller")
        if not isinstance(per_caller_raw, dict):
            raise LedgerError("ledger per_caller must be an object")
        per_caller: dict[str, int] = {}
        for key, value in per_caller_raw.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise LedgerError("ledger per_caller count invalid")
            if value > 0:
                per_caller[str(key)] = value
        global_raw = data.get("global_count")
        if isinstance(global_raw, bool) or not isinstance(global_raw, int) or global_raw < 0:
            raise LedgerError("ledger global_count invalid")
        return {
            "day": day,
            "per_caller": per_caller,
            "global_count": global_raw,
        }

    def _ledger_read(self, now: float) -> dict[str, Any]:
        assert self.ledger_path is not None
        path = Path(self.ledger_path)
        if not path.exists():
            raise LedgerError("ledger file missing")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
                try:
                    raw = handle.read()
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError as exc:
            raise LedgerError("ledger read failed") from exc
        return self._parse_ledger(raw, now)

    def _ledger_authorize(
        self,
        caller_number: str | None,
        now: float,
    ) -> JudgeLineGuardDecision:
        assert self.ledger_path is not None
        path = Path(self.ledger_path)
        if not path.exists():
            logger.warning("judge-line ledger is missing; denying call")
            return self._ledger_error_decision()
        raw_key = self._caller_key(caller_number)
        storage_key = self._ledger_key(raw_key) if raw_key else ""
        try:
            with open(path, "r+", encoding="utf-8") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    data = self._parse_ledger(handle.read(), now)
                    per_count = data["per_caller"].get(storage_key, 0)
                    global_count = data["global_count"]
                    decision = self._decide(
                        storage_key,
                        per_count,
                        global_count,
                        now=now,
                    )
                    if decision.allowed:
                        data["per_caller"][storage_key] = per_count + 1
                        data["global_count"] = global_count + 1
                    handle.seek(0)
                    handle.truncate()
                    handle.write(json.dumps(data, ensure_ascii=True, sort_keys=True))
                    handle.flush()
                    os.fsync(handle.fileno())
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return decision
        except (OSError, LedgerError, ValueError):
            logger.warning("judge-line ledger error; denying call", exc_info=True)
            return self._ledger_error_decision()

    def _ledger_error_decision(self) -> JudgeLineGuardDecision:
        return JudgeLineGuardDecision(
            allowed=False,
            reason="ledger_error",
            caller_today_count=0,
            global_today_count=0,
            outbound_allowed=False,
        )

    def _decide(
        self,
        key: str,
        per_count: int,
        global_count: int,
        *,
        now: float,
    ) -> JudgeLineGuardDecision:
        if not key:
            return JudgeLineGuardDecision(
                allowed=False,
                reason="missing_caller_number",
                caller_today_count=0,
                global_today_count=global_count,
                outbound_allowed=False,
            )
        if per_count >= self.per_caller_daily_limit:
            return JudgeLineGuardDecision(
                allowed=False,
                reason="per_caller_daily_limit",
                caller_today_count=per_count,
                global_today_count=global_count,
                outbound_allowed=False,
            )
        if global_count >= self.global_daily_limit:
            return JudgeLineGuardDecision(
                allowed=False,
                reason="global_daily_limit",
                caller_today_count=per_count,
                global_today_count=global_count,
                outbound_allowed=False,
            )
        return JudgeLineGuardDecision(
            allowed=True,
            reason="ok",
            caller_today_count=per_count + 1,
            global_today_count=global_count + 1,
            call_deadline_sec=now + float(self.max_call_seconds),
            outbound_allowed=False,
        )

    def counts_for_caller(self, caller_number: str | None, *, now: float | None = None) -> int:
        moment_value = self._clock() if now is None else float(now)
        key = self._caller_key(caller_number)
        storage_key = self._ledger_key(key) if key else ""
        if self.ledger_path is not None:
            try:
                return self._ledger_read(moment_value)["per_caller"].get(storage_key, 0)
            except (OSError, LedgerError, ValueError):
                logger.warning("judge-line ledger error; failing closed", exc_info=True)
                return self.per_caller_daily_limit
        self._roll_day(moment_value)
        return self._per_caller.get(storage_key, 0)

    def global_count(self, *, now: float | None = None) -> int:
        moment_value = self._clock() if now is None else float(now)
        if self.ledger_path is not None:
            try:
                return int(self._ledger_read(moment_value)["global_count"])
            except (OSError, LedgerError, ValueError):
                logger.warning("judge-line ledger error; failing closed", exc_info=True)
                return self.global_daily_limit
        self._roll_day(moment_value)
        return self._global_count

    def remaining_for_caller(self, caller_number: str | None, *, now: float | None = None) -> int:
        return max(0, self.per_caller_daily_limit - self.counts_for_caller(caller_number, now=now))

    def remaining_global(self, *, now: float | None = None) -> int:
        return max(0, self.global_daily_limit - self.global_count(now=now))

    def authorize_inbound(
        self,
        caller_number: str | None,
        *,
        now: float | None = None,
    ) -> JudgeLineGuardDecision:
        """Reserve one inbound judge-mode call or deny with a typed reason."""
        moment_value = self._clock() if now is None else float(now)
        if self.ledger_path is not None:
            return self._ledger_authorize(caller_number, moment_value)
        self._roll_day(moment_value)
        key = self._caller_key(caller_number)
        storage_key = self._ledger_key(key) if key else ""
        per_count = self._per_caller.get(storage_key, 0)
        decision = self._decide(storage_key, per_count, self._global_count, now=moment_value)
        if decision.allowed:
            self._per_caller[storage_key] = per_count + 1
            self._global_count += 1
        return decision


@dataclass(frozen=True)
class LanguageChoice:
    lang: str
    digit: str | None
    selected: bool
    timed_out: bool = False
    invalid: bool = False


class JudgeLanguageMenu:
    """Short DTMF language menu: 1 English, 2 Korean, 3 Japanese, default English."""

    def __init__(self, default_lang: str = JUDGE_DEFAULT_LANGUAGE) -> None:
        self.default_lang = default_lang if default_lang in JUDGE_LANGUAGE_BY_DIGIT.values() else JUDGE_DEFAULT_LANGUAGE

    def resolve(self, digit: str | None) -> LanguageChoice:
        clean = (digit or "").strip()
        if not clean:
            return LanguageChoice(
                lang=self.default_lang,
                digit=None,
                selected=False,
                timed_out=True,
            )
        if clean in JUDGE_LANGUAGE_BY_DIGIT:
            return LanguageChoice(
                lang=JUDGE_LANGUAGE_BY_DIGIT[clean],
                digit=clean,
                selected=True,
            )
        return LanguageChoice(
            lang=self.default_lang,
            digit=clean,
            selected=False,
            invalid=True,
        )


@dataclass(frozen=True)
class JudgeScript:
    lang: str
    language_menu: str
    ask_item: str
    ask_hold: str
    summary_confirmed: str
    summary_confirmed_no_hold: str
    summary_confirmed_hold_unknown: str
    summary_denied: str
    summary_uncertain: str
    farewell: str
    blocked: str


_JUDGE_SCRIPTS: dict[str, JudgeScript] = {
    "en-US": JudgeScript(
        lang="en-US",
        language_menu=(
            "Hello, this is an AI assistant calling {store}. "
            "Press 1 for English, 2 for Korean, or 3 for Japanese."
        ),
        ask_item=(
            "Hello, this is an AI assistant calling {store}. "
            "Do you have {item} in stock?"
        ),
        ask_hold="Thank you. Could you hold one for me for {hold}?",
        summary_confirmed=(
            "Here is the result: {store} has {item} in stock and can hold one for {hold}."
        ),
        summary_confirmed_no_hold=(
            "Here is the result: {store} has {item} in stock but cannot hold one for {hold}."
        ),
        summary_confirmed_hold_unknown=(
            "Here is the result: {store} has {item} in stock."
        ),
        summary_denied="Here is the result: {store} does not have {item} in stock right now.",
        summary_uncertain="Here is the result: stock is uncertain and I will need to follow up.",
        farewell="Thank you for your time. Goodbye!",
        blocked="Sorry, the judge line is unavailable right now. Thank you for calling. Goodbye!",
    ),
    "ko-KR": JudgeScript(
        lang="ko-KR",
        language_menu=(
            "안녕하세요, AI 비서입니다. 데모 매장에 전화드렸습니다. "
            "영어는 1번, 한국어는 2번, 일본어는 3번을 눌러 주세요."
        ),
        ask_item=(
            "안녕하세요, AI 비서입니다. {store}에 {item} 재고가 있는지 확인 부탁드립니다. "
            "재고가 있나요?"
        ),
        ask_hold="감사합니다. {hold} 동안 하나만 보류해 주실 수 있나요?",
        summary_confirmed=(
            "확인 결과, {store}에 {item} 재고가 있고 {hold} 동안 보류할 수 있습니다."
        ),
        summary_confirmed_no_hold=(
            "확인 결과, {store}에 {item} 재고는 있지만 {hold} 동안 보류는 어렵습니다."
        ),
        summary_confirmed_hold_unknown=(
            "확인 결과, {store}에 {item} 재고가 있습니다."
        ),
        summary_denied="확인 결과, {store}에 {item} 재고가 없습니다.",
        summary_uncertain="확인 결과, 재고가 불확실해서 다시 확인이 필요합니다.",
        farewell="확인해 주셔서 감사합니다. 안녕히 계세요.",
        blocked="죄송합니다. 지금은 통화가 어렵습니다. 감사합니다. 안녕히 계세요.",
    ),
    "ja-JP": JudgeScript(
        lang="ja-JP",
        language_menu=(
            "恐れ入ります、AIアシスタントです。デモ店舗にお電話いたしました。"
            "英語は1番、韓国語は2番、日本語は3番を押してください。"
        ),
        ask_item=(
            "恐れ入ります、AIアシスタントです。{store}に{item}の在庫があるか確認をお願いします。"
            "在庫はありますか。"
        ),
        ask_hold="ありがとうございます。{hold}ほど1点お取り置きは可能でしょうか。",
        summary_confirmed=(
            "確認結果、{store}に{item}の在庫があり、{hold}お取り置き可能です。"
        ),
        summary_confirmed_no_hold=(
            "確認結果、{store}に{item}の在庫はありますが、{hold}のお取り置きは難しいです。"
        ),
        summary_confirmed_hold_unknown=(
            "確認結果、{store}に{item}の在庫があります。"
        ),
        summary_denied="確認結果、{store}に{item}の在庫はありません。",
        summary_uncertain="確認結果、在庫は不確実で、再度確認が必要です。",
        farewell="ご確認ありがとうございます。失礼いたします。",
        blocked="申し訳ありません。ただいまお電話を受け付けられません。ありがとうございます。失礼いたします。",
    ),
}


def build_judge_script(
    lang: str,
    *,
    item: str = "Trail Shoes",
    store_name: str = "Demo Store",
    hold_hours: int = 2,
) -> JudgeScript:
    """Format the judge script for `lang` with the configured item/store/hold label."""
    canonical = lang if lang in _JUDGE_SCRIPTS else JUDGE_DEFAULT_LANGUAGE
    template = _JUDGE_SCRIPTS[canonical]
    if canonical == "en-US":
        hold = "two hours" if hold_hours == 2 else f"{hold_hours} hours"
    elif canonical == "ko-KR":
        hold = f"{hold_hours}시간"
    else:
        hold = f"{hold_hours}時間"
    values = {
        "store": normalize_tts_text(store_name),
        "item": normalize_tts_text(item),
        "hold": hold,
    }
    return JudgeScript(
        lang=template.lang,
        language_menu=template.language_menu.format(**values),
        ask_item=template.ask_item.format(**values),
        ask_hold=template.ask_hold.format(**values),
        summary_confirmed=template.summary_confirmed.format(**values),
        summary_confirmed_no_hold=template.summary_confirmed_no_hold.format(**values),
        summary_confirmed_hold_unknown=template.summary_confirmed_hold_unknown.format(**values),
        summary_denied=template.summary_denied.format(**values),
        summary_uncertain=template.summary_uncertain.format(**values),
        farewell=template.farewell,
        blocked=template.blocked,
    )


class JudgeStage(str, Enum):
    LANGUAGE_MENU = "language_menu"
    AWAIT_ITEM_ANSWER = "await_item_answer"
    AWAIT_HOLD_ANSWER = "await_hold_answer"
    AWAIT_SUMMARY_PLAYBACK = "await_summary_playback"
    AWAIT_FAREWELL_PLAYBACK = "await_farewell_playback"
    BLOCKED = "blocked"
    ENDED = "ended"


PromptKind = Literal["language_menu", "ask_item", "ask_hold", "summary", "farewell", "blocked"]


@dataclass(frozen=True)
class JudgePrompt:
    kind: PromptKind
    text: str
    lang: str
    stage: JudgeStage


@dataclass(frozen=True)
class JudgeFlowUpdate:
    stage: JudgeStage
    prompt: JudgePrompt | None = None
    suppress_speech: bool = False
    resumed: bool = False
    waiting: bool = False
    reprompt: bool = False
    dtmf_digit: str | None = None
    hold_transition: HoldTransition | None = None
    extraction: ExtractionOutput | None = None
    call_result: CallResult | None = None
    hangup: HangupDecision | None = None


_GREETING_RE = re.compile(
    r"^(?:hello|hi|hey|good (?:morning|afternoon|evening)|"
    r"demo store(?: speaking)?|how can i help(?: you)?(?: today)?|"
    r"여보세요|안녕하세요|무엇을 도와드릴까요|"
    r"もしもし|お待たせいたしました|いらっしゃいませ)",
    re.IGNORECASE,
)
def _looks_like_greeting(text: str) -> bool:
    return bool(_GREETING_RE.match((text or "").strip()))


class JudgeLineFlow:
    """Pure judge-mode conversation flow with honest extraction and courtesy gate."""

    def __init__(
        self,
        *,
        caller_number: str,
        config: JudgeLineConfig | None = None,
        guard: JudgeLineGuard | None = None,
        authorized: bool | None = None,
        clock: Callable[[], float] = time.time,
        start_time: float | None = None,
        classifier: Callable[[list[TranscriptTurn], str], ClassifierOutput | None]
        | None = None,
    ) -> None:
        self.config = config or JudgeLineConfig()
        self.classifier = classifier
        self.caller_number = caller_number
        self._clock = clock
        self.started_at = self._clock() if start_time is None else float(start_time)
        self.guard_decision: JudgeLineGuardDecision | None = None
        if guard is not None:
            self.guard_decision = guard.authorize_inbound(caller_number, now=self.started_at)
            self.authorized = self.guard_decision.allowed
            self.blocked_reason = self.guard_decision.reason
        else:
            self.authorized = True if authorized is None else bool(authorized)
            self.blocked_reason = "" if self.authorized else "blocked"
        self.deadline_sec = self.started_at + float(self.config.max_call_seconds)
        self.language_menu = JudgeLanguageMenu()
        self.lang = JUDGE_DEFAULT_LANGUAGE
        self.script = build_judge_script(
            self.lang,
            item=self.config.item,
            store_name=self.config.store_name,
            hold_hours=self.config.hold_hours,
        )
        self.stage = JudgeStage.LANGUAGE_MENU if self.authorized else JudgeStage.BLOCKED
        self.hold_detector = HoldDetector()
        self.etiquette: EtiquetteGate | None = None
        self.transcript: list[TranscriptTurn] = []
        self._non_answer_count = 0
        self._item_turn: TranscriptTurn | None = None
        self._hold_turn: TranscriptTurn | None = None
        self._item_extraction: ExtractionOutput | None = None
        self.hold_allowed: bool = False
        self.call_result: CallResult | None = None
        self.hangup_decision: HangupDecision | None = None
        self.language_choice: LanguageChoice | None = None
        self.spoken_summary: str | None = None
        self.end_reason: str = ""

    def remaining_seconds(self, *, now: float | None = None) -> float:
        moment = self._clock() if now is None else float(now)
        return max(0.0, self.deadline_sec - moment)

    def is_expired(self, *, now: float | None = None) -> bool:
        return self.remaining_seconds(now=now) <= 0.0

    def start(self) -> JudgePrompt:
        if not self.authorized:
            self.stage = JudgeStage.BLOCKED
            return JudgePrompt(
                kind="blocked",
                text=self.script.blocked,
                lang=self.lang,
                stage=self.stage,
            )
        self.stage = JudgeStage.LANGUAGE_MENU
        return JudgePrompt(
            kind="language_menu",
            text=self.script.language_menu,
            lang=self.lang,
            stage=self.stage,
        )

    def choose_language(self, digit: str | None) -> JudgePrompt:
        if not self.authorized:
            raise RuntimeError("Cannot choose a language on a blocked judge-line call.")
        if self.stage != JudgeStage.LANGUAGE_MENU:
            raise RuntimeError(f"Cannot choose language from stage '{self.stage.value}'.")
        choice = self.language_menu.resolve(digit)
        self.language_choice = choice
        self.lang = choice.lang
        self.script = build_judge_script(
            self.lang,
            item=self.config.item,
            store_name=self.config.store_name,
            hold_hours=self.config.hold_hours,
        )
        self.etiquette = EtiquetteGate(lang=self.lang)
        self.stage = JudgeStage.AWAIT_ITEM_ANSWER
        return JudgePrompt(
            kind="ask_item",
            text=self.script.ask_item,
            lang=self.lang,
            stage=self.stage,
        )

    def _append_callee_turn(self, text: str, timestamp_ms: int) -> TranscriptTurn:
        turn = TranscriptTurn(
            speaker="callee",
            text=text.strip(),
            lang=self.lang,
            timestamp_ms=timestamp_ms,
        )
        self.transcript.append(turn)
        return turn

    def _classify(
        self, turns: list[TranscriptTurn]
    ) -> ClassifierOutput | None:
        if self.classifier is None:
            return None
        return self.classifier(turns, self.lang)

    def _summary_prompt(self) -> JudgePrompt:
        extraction = self._item_extraction or extract_evidence([], caller_lang=self.lang)
        self.call_result = self._build_call_result(extraction)
        if extraction.status == InquiryStatus.CONFIRMED:
            text = (
                self.script.summary_confirmed
                if self.hold_allowed
                else self.script.summary_confirmed_no_hold
            )
        elif extraction.status == InquiryStatus.DENIED:
            text = self.script.summary_denied
        else:
            text = self.script.summary_uncertain
        self.spoken_summary = text
        self.stage = JudgeStage.AWAIT_SUMMARY_PLAYBACK
        return JudgePrompt(kind="summary", text=text, lang=self.lang, stage=self.stage)

    def _parse_timestamp(self, value: Any) -> int:
        if isinstance(value, bool) or value is None:
            return 0
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return 0
        if numeric < 0:
            return 0
        return int(numeric)

    def handle_callee_text(
        self,
        text: str,
        *,
        is_music: bool = False,
        timestamp_ms: Any = 0,
    ) -> JudgeFlowUpdate:
        ts_ms = self._parse_timestamp(timestamp_ms)
        hold_tx = self.hold_detector.observe(text, is_music=is_music, timestamp_ms=ts_ms)
        if self.stage in (JudgeStage.ENDED, JudgeStage.BLOCKED, JudgeStage.LANGUAGE_MENU):
            return JudgeFlowUpdate(
                stage=self.stage,
                suppress_speech=hold_tx.suppress_speech,
                hold_transition=hold_tx,
            )
        if hold_tx.suppress_speech:
            return JudgeFlowUpdate(
                stage=self.stage,
                suppress_speech=True,
                hold_transition=hold_tx,
            )
        if hold_tx.resumed_now:
            if self.stage == JudgeStage.AWAIT_ITEM_ANSWER:
                prompt = JudgePrompt(
                    kind="ask_item",
                    text=self.script.ask_item,
                    lang=self.lang,
                    stage=self.stage,
                )
                return JudgeFlowUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    resumed=True,
                    hold_transition=hold_tx,
                )
            if self.stage == JudgeStage.AWAIT_HOLD_ANSWER:
                prompt = JudgePrompt(
                    kind="ask_hold",
                    text=self.script.ask_hold,
                    lang=self.lang,
                    stage=self.stage,
                )
                return JudgeFlowUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    resumed=True,
                    hold_transition=hold_tx,
                )
            return JudgeFlowUpdate(stage=self.stage, resumed=True, hold_transition=hold_tx)

        clean = (text or "").strip()
        if not clean:
            return JudgeFlowUpdate(stage=self.stage, hold_transition=hold_tx)

        if self.stage == JudgeStage.AWAIT_ITEM_ANSWER:
            turn = self._append_callee_turn(clean, ts_ms)
            verdict = self._classify([turn])
            extraction = extract_evidence(
                [turn], caller_lang=self.lang, classifier=verdict
            )
            if is_non_answer_reply(clean, extraction.status):
                self._non_answer_count += 1
                if self._non_answer_count == 1:
                    prompt = JudgePrompt(
                        kind="ask_item",
                        text=self.script.ask_item,
                        lang=self.lang,
                        stage=self.stage,
                    )
                    return JudgeFlowUpdate(
                        stage=self.stage,
                        prompt=prompt,
                        reprompt=True,
                        hold_transition=hold_tx,
                        extraction=extraction,
                    )
                self._item_extraction = extraction
                prompt = self._summary_prompt()
                return JudgeFlowUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    hold_transition=hold_tx,
                    extraction=extraction,
                    call_result=self.call_result,
                )
            self._non_answer_count = 0
            self._item_turn = turn
            self._item_extraction = extraction
            if extraction.status == InquiryStatus.CONFIRMED:
                self.stage = JudgeStage.AWAIT_HOLD_ANSWER
                prompt = JudgePrompt(
                    kind="ask_hold",
                    text=self.script.ask_hold,
                    lang=self.lang,
                    stage=self.stage,
                )
                return JudgeFlowUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    hold_transition=hold_tx,
                    extraction=extraction,
                )
            prompt = self._summary_prompt()
            return JudgeFlowUpdate(
                stage=self.stage,
                prompt=prompt,
                hold_transition=hold_tx,
                extraction=extraction,
                call_result=self.call_result,
            )

        if self.stage == JudgeStage.AWAIT_HOLD_ANSWER:
            turn = self._append_callee_turn(clean, ts_ms)
            self._hold_turn = turn
            hold_verdict = self._classify([turn])
            hold_extraction = extract_evidence(
                [turn],
                caller_lang=self.lang,
                classifier=hold_verdict,
            )
            self.hold_allowed = bool(
                hold_verdict is not None and hold_verdict.hold == ClassifierHold.AGREED
            )
            if veto_hold_text(clean).vetoed:
                self._item_extraction = downgrade_to_uncertain(hold_extraction)
                self.hold_allowed = False
            prompt = self._summary_prompt()
            return JudgeFlowUpdate(
                stage=self.stage,
                prompt=prompt,
                hold_transition=hold_tx,
                extraction=hold_extraction,
                call_result=self.call_result,
            )

        return JudgeFlowUpdate(stage=self.stage, hold_transition=hold_tx)

    def on_summary_playback_completed(self) -> JudgePrompt:
        if self.stage != JudgeStage.AWAIT_SUMMARY_PLAYBACK:
            raise RuntimeError(f"Cannot finish summary from stage '{self.stage.value}'.")
        self.stage = JudgeStage.AWAIT_FAREWELL_PLAYBACK
        return JudgePrompt(
            kind="farewell",
            text=self.script.farewell,
            lang=self.lang,
            stage=self.stage,
        )

    def on_farewell_playback_completed(self, *, now: float | None = None) -> HangupDecision:
        if self.stage != JudgeStage.AWAIT_FAREWELL_PLAYBACK:
            raise RuntimeError(f"Cannot finish farewell from stage '{self.stage.value}'.")
        gate = self.etiquette or EtiquetteGate(lang=self.lang)
        gate.record_agent_turn(self.script.farewell, playback_completed=True)
        decision = gate.can_end_call()
        self.etiquette = gate
        self.hangup_decision = decision
        self.end_reason = "completed"
        self.stage = JudgeStage.ENDED
        if self.call_result is not None:
            self.call_result = self._finalize_call_result(self.call_result, decision, now=now)
        return decision

    def on_blocked_playback_completed(self) -> HangupDecision:
        if self.stage != JudgeStage.BLOCKED:
            raise RuntimeError(f"Cannot finish blocked prompt from stage '{self.stage.value}'.")
        gate = EtiquetteGate(lang=JUDGE_DEFAULT_LANGUAGE)
        gate.record_agent_turn(self.script.blocked, playback_completed=True)
        decision = gate.can_end_call()
        self.hangup_decision = decision
        self.end_reason = "blocked_guard_or_ledger"
        self.stage = JudgeStage.ENDED
        return decision

    def _build_call_result(self, extraction: ExtractionOutput) -> CallResult:
        dry_run = not self.config.live_mode
        receipt = render_sms_receipt(
            target_name=self.config.store_name,
            target_number=self.config.judge_number or self.caller_number or "unknown",
            item=self.config.item,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            etiquette_verified=False,
            ivr_path=[],
            dry_run=dry_run,
        )
        return CallResult(
            call_id=self.caller_number or "judge-line",
            target_name=self.config.store_name,
            target_number=self.config.judge_number or self.caller_number or "unknown",
            lang=self.lang,
            item=self.config.item,
            persona="personal",
            dry_run=dry_run,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            translated_quote=extraction.translated_quote,
            follow_up_needed=extraction.follow_up_needed,
            ivr_path=[],
            etiquette_verified=False,
            etiquette_state=EtiquetteState.IDLE,
            hold_events=list(self.hold_detector.events),
            whisper_queue=[],
            sip_status=200,
            sip_diagnostic=None,
            sms_receipt=receipt,
            transcript=list(self.transcript),
            duration_sec=max(0.0, self._clock() - self.started_at),
            max_duration_sec=self.config.max_call_seconds,
        )

    def _finalize_call_result(
        self,
        result: CallResult,
        decision: HangupDecision,
        *,
        now: float | None = None,
    ) -> CallResult:
        moment = self._clock() if now is None else float(now)
        verified = decision.allowed and decision.state == EtiquetteState.READY_TO_HANGUP
        receipt = render_sms_receipt(
            target_name=result.target_name,
            target_number=result.target_number,
            item=result.item,
            status=result.status,
            confidence=result.confidence,
            evidence_quote=result.evidence_quote,
            etiquette_verified=verified,
            ivr_path=result.ivr_path,
            sip_diagnostic=result.sip_diagnostic,
            dry_run=result.dry_run,
        )
        return result.model_copy(
            update={
                "etiquette_verified": verified,
                "etiquette_state": decision.state,
                "hold_events": list(self.hold_detector.events),
                "transcript": list(self.transcript),
                "duration_sec": max(0.0, moment - self.started_at),
                "sms_receipt": receipt,
            }
        )


class LoopbackStage(str, Enum):
    IVR_NAVIGATION = "ivr_navigation"
    HOLD = "hold"
    AWAIT_ANSWER = "await_answer"
    AWAIT_SUMMARY_PLAYBACK = "await_summary_playback"
    AWAIT_FAREWELL_PLAYBACK = "await_farewell_playback"
    ENDED = "ended"


@dataclass(frozen=True)
class LoopbackUpdate:
    stage: LoopbackStage
    prompt: JudgePrompt | None = None
    dtmf_digit: str | None = None
    suppress_speech: bool = False
    resumed: bool = False
    waiting: bool = False
    ivr_decision: IvrDecision | None = None
    hold_transition: HoldTransition | None = None
    call_result: CallResult | None = None
    hangup: HangupDecision | None = None


_PICKUP_RE = re.compile(
    r"\b(?:hello|hi there|how can i help|speaking|demo store speaking)\b|"
    r"여보세요|안녕하세요|무엇을 도와|もしもし|お待たせいたしました",
    re.IGNORECASE,
)


class LoopbackInquiryFlow:
    """Outbound inquiry agent flow over a real PSTN call into the mock store IVR."""

    def __init__(
        self,
        *,
        config: JudgeLineConfig | None = None,
        target_number: str = "",
        clock: Callable[[], float] = time.time,
        start_time: float | None = None,
        classifier: Callable[[list[TranscriptTurn], str], ClassifierOutput | None]
        | None = None,
    ) -> None:
        self.config = config or JudgeLineConfig()
        self.classifier = classifier
        self.target_number = target_number or self.config.judge_number
        self._clock = clock
        self.started_at = self._clock() if start_time is None else float(start_time)
        self.deadline_sec = self.started_at + float(self.config.max_call_seconds)
        self.lang = JUDGE_DEFAULT_LANGUAGE
        self.script = build_judge_script(
            self.lang,
            item=self.config.item,
            store_name=self.config.store_name,
            hold_hours=self.config.hold_hours,
        )
        self.ivr = IvrNavigator(mode=IvrMode.AUTO)
        self.hold_detector = HoldDetector()
        self.etiquette = EtiquetteGate(lang=self.lang)
        self.transcript: list[TranscriptTurn] = []
        self.stage = LoopbackStage.IVR_NAVIGATION
        self._non_answer_count = 0
        self._answer_turn: TranscriptTurn | None = None
        self._extraction: ExtractionOutput | None = None
        self.hold_allowed = False
        self.call_result: CallResult | None = None
        self.hangup_decision: HangupDecision | None = None
        self.ivr_digits: list[str] = []
        self.sip_status: int | None = None

    def remaining_seconds(self, *, now: float | None = None) -> float:
        moment = self._clock() if now is None else float(now)
        return max(0.0, self.deadline_sec - moment)

    def start(self) -> LoopbackUpdate:
        self.stage = LoopbackStage.IVR_NAVIGATION
        return LoopbackUpdate(stage=self.stage)

    def _ask_inquiry_prompt(self) -> JudgePrompt:
        store = normalize_tts_text(self.config.store_name)
        item = normalize_tts_text(self.config.item)
        return JudgePrompt(
            kind="ask_item",
            text=(
                f"Hello, this is an AI assistant calling {store}. "
                f"Do you have {item} in stock, and can you hold one for "
                f"{self._hold_label()}?"
            ),
            lang=self.lang,
            stage=self.stage if self.stage != LoopbackStage.IVR_NAVIGATION else LoopbackStage.AWAIT_ANSWER,
        )

    def _hold_label(self) -> str:
        hours = self.config.hold_hours
        return "two hours" if hours == 2 else f"{hours} hours"

    def _append_callee_turn(self, text: str, timestamp_ms: int) -> TranscriptTurn:
        turn = TranscriptTurn(
            speaker="callee",
            text=text.strip(),
            lang=self.lang,
            timestamp_ms=timestamp_ms,
        )
        self.transcript.append(turn)
        return turn

    def observe_callee_text(
        self,
        text: str,
        *,
        is_music: bool = False,
        timestamp_ms: Any = 0,
        classifier_output: ClassifierOutput | None = None,
    ) -> LoopbackUpdate:
        ts_ms = self._parse_timestamp(timestamp_ms)
        hold_tx = self.hold_detector.observe(text, is_music=is_music, timestamp_ms=ts_ms)
        clean = (text or "").strip()

        if self.stage == LoopbackStage.HOLD:
            if hold_tx.resumed_now:
                self.stage = LoopbackStage.AWAIT_ANSWER
                self._append_callee_turn(clean, ts_ms)
                prompt = self._ask_inquiry_prompt()
                return LoopbackUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    resumed=True,
                    hold_transition=hold_tx,
                )
            return LoopbackUpdate(
                stage=self.stage,
                suppress_speech=True,
                hold_transition=hold_tx,
            )

        if self.stage == LoopbackStage.IVR_NAVIGATION:
            if hold_tx.suppress_speech:
                self.stage = LoopbackStage.HOLD
                return LoopbackUpdate(
                    stage=self.stage,
                    suppress_speech=True,
                    hold_transition=hold_tx,
                )
            if not clean:
                return LoopbackUpdate(stage=self.stage, hold_transition=hold_tx)
            decision = self.ivr.next_step(clean, timestamp_ms=ts_ms)
            if decision.digit:
                self.ivr_digits.append(decision.digit)
                return LoopbackUpdate(
                    stage=self.stage,
                    dtmf_digit=decision.digit,
                    ivr_decision=decision,
                    hold_transition=hold_tx,
                )
            if decision.escalated:
                self.sip_status = 480
                self.call_result = self._build_call_result(
                    ExtractionOutput(
                        status=InquiryStatus.UNCERTAIN,
                        confidence=0.0,
                        evidence_quote=None,
                        translated_quote=None,
                        follow_up_needed=True,
                    )
                )
                self.stage = LoopbackStage.ENDED
                return LoopbackUpdate(
                    stage=self.stage,
                    ivr_decision=decision,
                    hold_transition=hold_tx,
                    call_result=self.call_result,
                )
            if _PICKUP_RE.search(clean):
                self._append_callee_turn(clean, ts_ms)
                self.stage = LoopbackStage.AWAIT_ANSWER
                prompt = self._ask_inquiry_prompt()
                return LoopbackUpdate(
                    stage=self.stage,
                    prompt=prompt,
                    hold_transition=hold_tx,
                )
            return LoopbackUpdate(stage=self.stage, hold_transition=hold_tx)

        if self.stage == LoopbackStage.AWAIT_ANSWER:
            if hold_tx.suppress_speech:
                self.stage = LoopbackStage.HOLD
                return LoopbackUpdate(
                    stage=self.stage,
                    suppress_speech=True,
                    hold_transition=hold_tx,
                )
            if not clean:
                return LoopbackUpdate(stage=self.stage, hold_transition=hold_tx)
            turn = self._append_callee_turn(clean, ts_ms)
            if _looks_like_greeting(clean):
                self._non_answer_count += 1
                if self._non_answer_count == 1:
                    return LoopbackUpdate(stage=self.stage, waiting=True, hold_transition=hold_tx)
                self._extraction = extract_evidence([], caller_lang=self.lang)
                return self._to_summary(hold_tx)
            self._answer_turn = turn
            verdict = classifier_output
            if verdict is None and self.classifier is not None:
                verdict = self.classifier([turn], self.lang)
            self._extraction = extract_evidence(
                [turn], caller_lang=self.lang, classifier=verdict
            )
            self.hold_allowed = bool(
                verdict is not None and verdict.hold == ClassifierHold.AGREED
            )
            return self._to_summary(hold_tx)

        return LoopbackUpdate(stage=self.stage, hold_transition=hold_tx)

    def _to_summary(self, hold_tx: HoldTransition) -> LoopbackUpdate:
        extraction = self._extraction or extract_evidence([], caller_lang=self.lang)
        self.call_result = self._build_call_result(extraction)
        if extraction.status == InquiryStatus.CONFIRMED:
            if self.hold_allowed:
                text = self.script.summary_confirmed
            else:
                text = self.script.summary_confirmed_no_hold
        elif extraction.status == InquiryStatus.DENIED:
            text = self.script.summary_denied
        else:
            text = self.script.summary_uncertain
        self.stage = LoopbackStage.AWAIT_SUMMARY_PLAYBACK
        return LoopbackUpdate(
            stage=self.stage,
            prompt=JudgePrompt(kind="summary", text=text, lang=self.lang, stage=self.stage),
            hold_transition=hold_tx,
            call_result=self.call_result,
        )

    def on_summary_playback_completed(self) -> JudgePrompt:
        if self.stage != LoopbackStage.AWAIT_SUMMARY_PLAYBACK:
            raise RuntimeError(f"Cannot finish summary from stage '{self.stage.value}'.")
        self.stage = LoopbackStage.AWAIT_FAREWELL_PLAYBACK
        return JudgePrompt(
            kind="farewell",
            text=self.script.farewell,
            lang=self.lang,
            stage=self.stage,
        )

    def on_farewell_playback_completed(self, *, now: float | None = None) -> HangupDecision:
        if self.stage != LoopbackStage.AWAIT_FAREWELL_PLAYBACK:
            raise RuntimeError(f"Cannot finish farewell from stage '{self.stage.value}'.")
        self.etiquette.record_agent_turn(self.script.farewell, playback_completed=True)
        decision = self.etiquette.can_end_call()
        self.hangup_decision = decision
        self.stage = LoopbackStage.ENDED
        if self.call_result is not None:
            self.call_result = self._finalize_call_result(self.call_result, decision, now=now)
        return decision

    def record_sip_failure(self, code: int, reason: str = "") -> LoopbackUpdate:
        """Finalize a failed outbound SIP leg with structured diagnostics and no redial."""
        diagnostic = diagnose_sip_error(code, self.target_number or "unknown", reason)
        self.sip_status = code
        extraction = ExtractionOutput(
            status=InquiryStatus.UNCERTAIN,
            confidence=0.0,
            evidence_quote=None,
            translated_quote=None,
            follow_up_needed=True,
        )
        self.call_result = self._build_call_result(extraction, sip_status=code)
        self.stage = LoopbackStage.ENDED
        return LoopbackUpdate(
            stage=self.stage,
            call_result=self.call_result,
            hangup=self.etiquette.can_end_call(remote_hangup=True),
        )

    def _build_call_result(
        self,
        extraction: ExtractionOutput,
        *,
        sip_status: int | None = 200,
    ) -> CallResult:
        effective_status = self.sip_status or sip_status
        dry_run = not self.config.live_mode
        diagnostic = (
            diagnose_sip_error(effective_status, self.target_number or "unknown")
            if effective_status not in (None, 200)
            else None
        )
        receipt = render_sms_receipt(
            target_name=self.config.store_name,
            target_number=self.target_number or "unknown",
            item=self.config.item,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            etiquette_verified=False,
            ivr_path=list(self.ivr.path),
            sip_diagnostic=diagnostic,
            dry_run=dry_run,
        )
        return CallResult(
            call_id=f"loopback-{self.target_number or 'judge'}",
            target_name=self.config.store_name,
            target_number=self.target_number or "unknown",
            lang=self.lang,
            item=self.config.item,
            persona="personal",
            dry_run=dry_run,
            status=extraction.status,
            confidence=extraction.confidence,
            evidence_quote=extraction.evidence_quote,
            translated_quote=extraction.translated_quote,
            follow_up_needed=extraction.follow_up_needed,
            ivr_path=list(self.ivr.path),
            etiquette_verified=False,
            etiquette_state=EtiquetteState.IDLE,
            hold_events=list(self.hold_detector.events),
            whisper_queue=[],
            sip_status=effective_status,
            sip_diagnostic=diagnostic,
            sms_receipt=receipt,
            transcript=list(self.transcript),
            duration_sec=max(0.0, self._clock() - self.started_at),
            max_duration_sec=self.config.max_call_seconds,
        )

    def _finalize_call_result(
        self,
        result: CallResult,
        decision: HangupDecision,
        *,
        now: float | None = None,
    ) -> CallResult:
        moment = self._clock() if now is None else float(now)
        verified = decision.allowed and decision.state == EtiquetteState.READY_TO_HANGUP
        receipt = render_sms_receipt(
            target_name=result.target_name,
            target_number=result.target_number,
            item=result.item,
            status=result.status,
            confidence=result.confidence,
            evidence_quote=result.evidence_quote,
            etiquette_verified=verified,
            ivr_path=result.ivr_path,
            sip_diagnostic=result.sip_diagnostic,
            dry_run=result.dry_run,
        )
        return result.model_copy(
            update={
                "etiquette_verified": verified,
                "etiquette_state": decision.state,
                "hold_events": list(self.hold_detector.events),
                "transcript": list(self.transcript),
                "duration_sec": max(0.0, moment - self.started_at),
                "sms_receipt": receipt,
            }
        )

    def _parse_timestamp(self, value: Any) -> int:
        if isinstance(value, bool) or value is None:
            return 0
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return 0
        if numeric < 0:
            return 0
        return int(numeric)
