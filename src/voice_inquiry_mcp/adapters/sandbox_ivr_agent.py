"""Judge-facing mock store IVR LiveKit entrypoint (`voice-inquiry-sandbox-ivr`).

Simulates a realistic 2-stage ARS menu -> hold music -> human pickup greeting ->
configurable `confirmed` / `denied` / `uncertain` answers in `en-US`, `ko-KR`,
and `ja-JP`.

The state machine (`SandboxIvrStateMachine`) has zero external dependencies so it
can be tested offline; `livekit-agents` is imported lazily only when running the
LiveKit Cloud worker.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

SANDBOX_AGENT_NAME = "voice-inquiry-sandbox-ivr"
SandboxOutcome = Literal["confirmed", "denied", "uncertain"]


class SandboxIvrStage(str, Enum):
    STAGE_1_MENU = "stage_1_menu"
    STAGE_2_MENU = "stage_2_menu"
    HOLD_MUSIC = "hold_music"
    HUMAN_GREETING = "human_greeting"
    ANSWERED = "answered"
    ENDED = "ended"


@dataclass(frozen=True)
class SandboxScript:
    stage_1_prompt: str
    stage_1_expected_digit: str
    stage_2_prompt: str
    stage_2_expected_digit: str
    retry_prompt: str
    hold_prompt: str
    human_greeting: str
    answers: dict[SandboxOutcome, str]
    farewell_reply: str


_SCRIPTS: dict[str, SandboxScript] = {
    "en-US": SandboxScript(
        stage_1_prompt="Welcome to Demo Store. Press 1 for store inventory, or 2 for store hours.",
        stage_1_expected_digit="1",
        stage_2_prompt="Press 2 to speak with product staff, or 0 for operator.",
        stage_2_expected_digit="2",
        retry_prompt="Sorry, I did not understand that selection. Please try again.",
        hold_prompt="Please hold while we connect you to an associate. [hold music]",
        human_greeting="Hello, this is Demo Store speaking. How can I help you today?",
        answers={
            "confirmed": "Yes, we have it in stock and ready for pickup today.",
            "denied": "Sorry, that item is currently sold out.",
            "uncertain": "I am not sure, let me check later and call back.",
        },
        farewell_reply="Thank you for calling Demo Store. Goodbye!",
    ),
    "ko-KR": SandboxScript(
        stage_1_prompt="데모 매장입니다. 상품 재고 문의는 1번, 영업시간 안내는 2번을 눌러주세요.",
        stage_1_expected_digit="1",
        stage_2_prompt="매장 직원 연결은 2번, 상담원 연결은 0번을 눌러주세요.",
        stage_2_expected_digit="2",
        retry_prompt="잘못 누르셨습니다. 다시 입력해 주세요.",
        hold_prompt="잠시만 기다려 주세요. 담당자에게 연결 중입니다. [hold music]",
        human_greeting="여보세요, 데모 매장입니다. 무엇을 도와드릴까요?",
        answers={
            "confirmed": "네, 현재 재고 있습니다. 오늘 수령 가능합니다.",
            "denied": "죄송합니다, 해당 상품은 품절입니다.",
            "uncertain": "아마 있을 수도 있는데 확인해 보고 다시 전화드리겠습니다.",
        },
        farewell_reply="감사합니다. 좋은 하루 되세요.",
    ),
    "ja-JP": SandboxScript(
        stage_1_prompt="デモ店舗でございます。在庫のお問い合わせは1番、営業時間は2番を押してください。",
        stage_1_expected_digit="1",
        stage_2_prompt="店舗スタッフは2番、オペレーターは0番を押してください。",
        stage_2_expected_digit="2",
        retry_prompt="聞き取れませんでした。もう一度お選びください。",
        hold_prompt="少々お待ちください。ただいまお繋ぎいたします。[hold music]",
        human_greeting="もしもし、お待たせいたしました。デモ店舗です。",
        answers={
            "confirmed": "はい、在庫がございます。本日お取り置き可能です。",
            "denied": "すみません、現在売り切れです。",
            "uncertain": "確認してみますが、折り返しご連絡いたします。",
        },
        farewell_reply="お電話ありがとうございました。失礼いたします。",
    ),
}


def get_sandbox_script(lang: str) -> SandboxScript:
    raw = (lang or "en-US").strip().replace("_", "-")
    if raw in _SCRIPTS:
        return _SCRIPTS[raw]
    lower = raw.lower()
    if lower.startswith("ko"):
        return _SCRIPTS["ko-KR"]
    if lower.startswith("ja"):
        return _SCRIPTS["ja-JP"]
    return _SCRIPTS["en-US"]


@dataclass(frozen=True)
class SandboxIvrTurn:
    stage: SandboxIvrStage
    speaker: Literal["ivr", "callee"]
    text: str
    is_music: bool = False
    ended: bool = False


class SandboxIvrStateMachine:
    """Deterministic 2-stage ARS -> hold music -> human pickup -> answer simulator."""

    def __init__(
        self,
        *,
        lang: str = "en-US",
        outcome: SandboxOutcome = "confirmed",
        max_retries: int = 2,
    ) -> None:
        if outcome not in ("confirmed", "denied", "uncertain"):
            raise ValueError(f"Unsupported sandbox outcome: {outcome!r}")
        self.lang = lang
        self.outcome: SandboxOutcome = outcome
        self.max_retries = max(0, int(max_retries))
        self.script = get_sandbox_script(lang)
        self.stage: SandboxIvrStage = SandboxIvrStage.STAGE_1_MENU
        self.retries: int = 0
        self.history: list[SandboxIvrTurn] = []

    def _emit(self, turn: SandboxIvrTurn) -> SandboxIvrTurn:
        self.history.append(turn)
        return turn

    def start(self) -> SandboxIvrTurn:
        """Emit the Stage 1 ARS menu prompt."""
        self.stage = SandboxIvrStage.STAGE_1_MENU
        return self._emit(
            SandboxIvrTurn(
                stage=self.stage,
                speaker="ivr",
                text=self.script.stage_1_prompt,
            )
        )

    def handle_dtmf(self, digit: str) -> SandboxIvrTurn:
        """Advance ARS stages in response to a DTMF digit."""
        clean = (digit or "").strip()
        if self.stage == SandboxIvrStage.STAGE_1_MENU:
            if clean == self.script.stage_1_expected_digit:
                self.retries = 0
                self.stage = SandboxIvrStage.STAGE_2_MENU
                return self._emit(
                    SandboxIvrTurn(
                        stage=self.stage,
                        speaker="ivr",
                        text=self.script.stage_2_prompt,
                    )
                )
            return self._handle_invalid_digit()

        if self.stage == SandboxIvrStage.STAGE_2_MENU:
            if clean in (self.script.stage_2_expected_digit, "0"):
                self.retries = 0
                self.stage = SandboxIvrStage.HOLD_MUSIC
                return self._emit(
                    SandboxIvrTurn(
                        stage=self.stage,
                        speaker="ivr",
                        text=self.script.hold_prompt,
                        is_music=True,
                    )
                )
            return self._handle_invalid_digit()

        return self._emit(
            SandboxIvrTurn(
                stage=self.stage,
                speaker="ivr",
                text=self.script.retry_prompt,
            )
        )

    def _handle_invalid_digit(self) -> SandboxIvrTurn:
        self.retries += 1
        if self.retries > self.max_retries:
            self.stage = SandboxIvrStage.ENDED
            return self._emit(
                SandboxIvrTurn(
                    stage=self.stage,
                    speaker="ivr",
                    text=self.script.farewell_reply,
                    ended=True,
                )
            )
        return self._emit(
            SandboxIvrTurn(
                stage=self.stage,
                speaker="ivr",
                text=self.script.retry_prompt,
            )
        )

    def advance_hold_to_human(self) -> SandboxIvrTurn:
        """Complete hold music and simulate a human associate picking up."""
        if self.stage != SandboxIvrStage.HOLD_MUSIC:
            raise RuntimeError(f"Cannot pick up from stage '{self.stage.value}'.")
        self.stage = SandboxIvrStage.HUMAN_GREETING
        return self._emit(
            SandboxIvrTurn(
                stage=self.stage,
                speaker="callee",
                text=self.script.human_greeting,
            )
        )

    def handle_caller_speech(self, text: str) -> SandboxIvrTurn:
        """Respond with the configured inquiry outcome or farewell reply."""
        lower = (text or "").lower()
        is_farewell = any(
            marker in lower
            for marker in ("thank", "goodbye", "감사", "안녕히", "ありがとう", "失礼")
        )
        if self.stage == SandboxIvrStage.HUMAN_GREETING:
            self.stage = SandboxIvrStage.ANSWERED
            return self._emit(
                SandboxIvrTurn(
                    stage=self.stage,
                    speaker="callee",
                    text=self.script.answers[self.outcome],
                )
            )
        if self.stage == SandboxIvrStage.ANSWERED and is_farewell:
            self.stage = SandboxIvrStage.ENDED
            return self._emit(
                SandboxIvrTurn(
                    stage=self.stage,
                    speaker="callee",
                    text=self.script.farewell_reply,
                    ended=True,
                )
            )
        return self._emit(
            SandboxIvrTurn(
                stage=self.stage,
                speaker="callee",
                text=self.script.answers[self.outcome],
            )
        )


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


class SandboxIvrLiveKitBridge:
    """Testable LiveKit event bridge for `SandboxIvrStateMachine`.

    Responds to incoming DTMF digits (2-stage ARS) -> hold music prompt ->
    human pickup greeting -> configurable confirmed/denied/uncertain answer in
    `en-US`, `ko-KR`, or `ja-JP`.
    """

    def __init__(
        self,
        machine: SandboxIvrStateMachine,
        room: Any = None,
        *,
        hold_delay_sec: float = 2.0,
        say_fn: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.machine = machine
        self.room = room
        self.hold_delay_sec = max(0.0, float(hold_delay_sec))
        self.say_fn = say_fn
        self.done_event = asyncio.Event()
        self.published_turns: list[dict[str, Any]] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    def _spawn(self, coro: Awaitable[Any]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _turn_payload(self, turn: SandboxIvrTurn) -> dict[str, Any]:
        return {
            "type": "sandbox_ivr_turn",
            "stage": turn.stage.value,
            "speaker": turn.speaker,
            "text": turn.text,
            "lang": self.machine.lang,
            "is_music": turn.is_music,
            "ended": turn.ended,
        }

    async def publish_turn(self, turn: SandboxIvrTurn) -> dict[str, Any]:
        payload = self._turn_payload(turn)
        self.published_turns.append(payload)
        lp = getattr(self.room, "local_participant", None) if self.room is not None else None
        if lp is not None and callable(getattr(lp, "publish_data", None)):
            await _maybe_await(
                lp.publish_data(
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    reliable=True,
                )
            )
        if self.say_fn is not None and turn.text:
            await _maybe_await(self.say_fn(turn.text))
        if turn.ended:
            self.done_event.set()
        return payload

    async def start(self) -> SandboxIvrTurn:
        opening = self.machine.start()
        await self.publish_turn(opening)
        return opening

    async def handle_dtmf(self, digit: str, *, auto_advance_hold: bool = False) -> SandboxIvrTurn:
        turn = self.machine.handle_dtmf(digit)
        await self.publish_turn(turn)
        if auto_advance_hold and turn.stage == SandboxIvrStage.HOLD_MUSIC:
            if self.hold_delay_sec > 0:
                await asyncio.sleep(self.hold_delay_sec)
            human_turn = self.machine.advance_hold_to_human()
            await self.publish_turn(human_turn)
            return human_turn
        return turn

    async def advance_hold_to_human(self) -> SandboxIvrTurn:
        turn = self.machine.advance_hold_to_human()
        await self.publish_turn(turn)
        return turn

    async def handle_caller_speech(self, text: str) -> SandboxIvrTurn:
        turn = self.machine.handle_caller_speech(text)
        await self.publish_turn(turn)
        return turn

    async def handle_data_packet(self, raw: bytes | str | dict[str, Any]) -> dict[str, Any]:
        try:
            if isinstance(raw, bytes):
                data = json.loads(raw.decode("utf-8"))
            elif isinstance(raw, str):
                data = json.loads(raw)
            elif isinstance(raw, dict):
                data = dict(raw)
            else:
                return {"ok": False, "error": "Unsupported packet type."}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Invalid JSON: {exc}"}

        if not isinstance(data, dict):
            return {"ok": False, "error": "Expected JSON object."}

        action = str(data.get("type") or data.get("action") or "").strip().lower()
        if action in ("dtmf", "send_dtmf", "dtmf_sent"):
            digit = str(data.get("digit", "")).strip()
            auto_hold = bool(data.get("auto_advance_hold", False))
            turn = await self.handle_dtmf(digit, auto_advance_hold=auto_hold)
            return {"ok": True, **self._turn_payload(turn)}
        if action == "advance_hold":
            turn = await self.advance_hold_to_human()
            return {"ok": True, **self._turn_payload(turn)}
        if action in ("caller_speech", "speech"):
            text = str(data.get("text", "")).strip()
            turn = await self.handle_caller_speech(text)
            return {"ok": True, **self._turn_payload(turn)}
        return {"ok": False, "error": f"Unknown sandbox IVR action: {action!r}"}

    def attach_room_listeners(self) -> None:
        if self.room is None:
            return
        on = getattr(self.room, "on", None)
        if not callable(on):
            return

        def _on_dtmf_received(dtmf: Any, *args: Any, **kwargs: Any) -> None:
            digit = str(getattr(dtmf, "digit", dtmf) or "").strip()
            if digit:
                self._spawn(self.handle_dtmf(digit, auto_advance_hold=True))

        def _on_data_received(packet: Any, *args: Any, **kwargs: Any) -> None:
            raw = getattr(packet, "data", packet)
            self._spawn(self.handle_data_packet(raw))

        def _on_disconnected(*args: Any, **kwargs: Any) -> None:
            self.done_event.set()

        on("dtmf_received", _on_dtmf_received)
        on("data_received", _on_data_received)
        on("disconnected", _on_disconnected)


def _require_livekit_agents() -> Any:
    try:
        from livekit import agents  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Optional dependency 'livekit-agents' is not installed. "
            "Install with: pip install 'voice-inquiry-mcp[livekit]'"
        ) from exc
    return agents


async def entrypoint(ctx: Any) -> None:
    """LiveKit Cloud entrypoint for `agent_name='voice-inquiry-sandbox-ivr'`."""
    from voice_inquiry_mcp.judge_line import judge_live_mode_enabled

    if judge_live_mode_enabled():
        from voice_inquiry_mcp.judge_voice import live_entrypoint

        await live_entrypoint(ctx, role="sandbox")
        return

    raw_meta = getattr(ctx.job, "metadata", "") or "{}"
    meta: dict[str, Any]
    try:
        if isinstance(raw_meta, bytes):
            loaded = json.loads(raw_meta.decode("utf-8"))
        elif isinstance(raw_meta, str):
            loaded = json.loads(raw_meta)
        elif isinstance(raw_meta, dict):
            loaded = dict(raw_meta)
        else:
            loaded = {}
        meta = loaded if isinstance(loaded, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        meta = {}
    lang = str(meta.get("lang", os.getenv("SANDBOX_IVR_LANG", "en-US"))).strip() or "en-US"
    outcome = str(meta.get("outcome", os.getenv("SANDBOX_IVR_OUTCOME", "confirmed"))).strip()
    if outcome not in ("confirmed", "denied", "uncertain"):
        outcome = "confirmed"
    try:
        hold_delay_sec = float(meta.get("hold_delay_sec", os.getenv("SANDBOX_IVR_HOLD_DELAY_SEC", "2.0")))
        if not math.isfinite(hold_delay_sec) or hold_delay_sec < 0:
            hold_delay_sec = 2.0
    except (TypeError, ValueError):
        hold_delay_sec = 2.0

    machine = SandboxIvrStateMachine(lang=lang, outcome=outcome)  # type: ignore[arg-type]
    bridge = SandboxIvrLiveKitBridge(
        machine=machine,
        room=ctx.room,
        hold_delay_sec=hold_delay_sec,
    )
    bridge.attach_room_listeners()
    await ctx.connect()
    await bridge.start()


def build_sandbox_worker_options() -> Any:
    """Build LiveKit `WorkerOptions` pinned to `agent_name='voice-inquiry-sandbox-ivr'`."""
    agents = _require_livekit_agents()
    return agents.WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=SANDBOX_AGENT_NAME,
    )


def main() -> None:
    agents = _require_livekit_agents()
    agents.cli.run_app(build_sandbox_worker_options())


if __name__ == "__main__":
    main()
