"""Deterministic coverage for the Skydive partial-ASR sampling window."""
from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import patch

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from genie_core.skydive.voice import VoiceTurn  # noqa: E402


class FakeASR:
    def __init__(self):
        self.calls = []

    async def transcribe(self, pcm: bytes) -> str:
        self.calls.append(len(pcm))
        return "打开 Finder"


class FakeFront:
    def __init__(self, asr):
        self.asr = asr
        self.client = object()
        self.transcripts = []

    async def _on_transcript(self, text: str, *, final: bool):
        self.transcripts.append((text, final))


async def main() -> None:
    asr = FakeASR()
    front = FakeFront(asr)
    turn = VoiceTurn(front)
    turn.begin(speech=True)
    frame = b"x" * 3200

    # Defaults are 600 ms for the first probe and 300 ms while speech continues.
    turn.sample([frame] * 11, 0)
    assert turn.partial is None, "11 frames must not start the default 600 ms probe"
    turn.sample([frame] * 12, 0)
    assert turn.partial is not None
    await turn.partial
    assert len(asr.calls) == 1
    assert front.transcripts == [("打开 Finder", False)]

    turn.sample([frame] * 17, 0)
    assert len(asr.calls) == 1, "the 300 ms cadence must not fire after only five frames"
    turn.sample([frame] * 18, 0)
    await turn.partial
    assert len(asr.calls) == 2

    # The trial knobs remain bounded and only affect the Skydive sampler.
    asr2 = FakeASR()
    front2 = FakeFront(asr2)
    turn2 = VoiceTurn(front2)
    turn2.begin(speech=True)
    with patch.dict(os.environ, {"SKYDIVE_PARTIAL_MIN_MS": "900", "SKYDIVE_PARTIAL_INTERVAL_MS": "500"}):
        turn2.sample([frame] * 17, 0)
        assert turn2.partial is None
        turn2.sample([frame] * 18, 0)
        await turn2.partial
        assert len(asr2.calls) == 1

    print("partial ASR sampling checks passed")


if __name__ == "__main__":
    asyncio.run(main())
