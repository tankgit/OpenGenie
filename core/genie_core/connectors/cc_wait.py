"""Retired (0.3.17's 叫醒 Claude Code hook; docs/09 explains why it couldn't work).

Kept only so Claude Code sessions whose ~/.claude/settings.json still names this file don't fail on every turn: a
missing script makes python exit 2, which Claude Code would take as "wake the model with this error". It does nothing
and exits 0. genie-core removes the hook entries themselves at startup (claude.retire_wake_hook).
"""
import sys

sys.exit(0)
