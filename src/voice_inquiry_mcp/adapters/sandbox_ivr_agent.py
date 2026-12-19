"""Judge-facing mock store IVR LiveKit entrypoint (`voice-inquiry-sandbox-ivr`).

Simulates a realistic 2-stage ARS menu -> hold music -> human pickup greeting ->
configurable `confirmed` / `denied` / `uncertain` answers in `en-US`, `ko-KR`,
and `ja-JP`.

The state machine (`SandboxIvrStateMachine`) has zero external dependencies so it
can be tested offline; `livekit-agents` is imported lazily only when running the
LiveKit Cloud worker.
"""

from __future__ import annotations

import json
import os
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
    raw_meta = getattr(ctx.job, "metadata", "") or "{}"
    meta = json.loads(raw_meta) if isinstance(raw_meta, str) else dict(raw_meta)
    lang = str(meta.get("lang", os.getenv("SANDBOX_IVR_LANG", "en-US"))).strip() or "en-US"
    outcome = str(meta.get("outcome", os.getenv("SANDBOX_IVR_OUTCOME", "confirmed"))).strip()
    if outcome not in ("confirmed", "denied", "uncertain"):
        outcome = "confirmed"

    machine = SandboxIvrStateMachine(lang=lang, outcome=outcome)  # type: ignore[arg-type]
    await ctx.connect()
    opening = machine.start()
    await ctx.room.local_participant.publish_data(
        json.dumps(
            {
                "stage": opening.stage.value,
                "speaker": opening.speaker,
                "text": opening.text,
                "is_music": opening.is_music,
            }
        ).encode("utf-8"),
        reliable=True,
    )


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
