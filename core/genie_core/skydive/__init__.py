"""Skydive fast lane for Genie — freefall-style instant commands and streamed line commands.

`FastLane` is attached to the Conductor only when `GENIE_SKYDIVE` is set (see `__main__.serve`); the rest of
Genie behaves exactly as before when it is not. Design and feasibility notes: docs/12-Skydive与Freefall.md.
"""
from .executor import Executor, FrameInfo, Step, Unsupported, frame_from_status, to_call
from .gate import Verdict, check as check_command
from .lane import FastLane, Outcome

__all__ = [
    "Executor", "FastLane", "FrameInfo", "Outcome", "Step", "Unsupported", "Verdict",
    "check_command", "frame_from_status", "to_call",
]
