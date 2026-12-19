"""LiveKit Cloud worker entrypoint for the judge line and mock store IVR."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


def build_options() -> object:
    from livekit import agents

    role = os.getenv("JUDGE_LINE_AGENT_ROLE", "inquiry").strip().lower()
    if role == "sandbox":
        from voice_inquiry_mcp.adapters.sandbox_ivr_agent import (
            build_sandbox_worker_options,
        )

        return build_sandbox_worker_options()
    from voice_inquiry_mcp.adapters.livekit_agent import build_worker_options

    return build_worker_options()


def main() -> None:
    from livekit import agents

    agents.cli.run_app(build_options())


if __name__ == "__main__":
    main()
