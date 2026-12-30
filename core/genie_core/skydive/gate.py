"""Safety gate for the Skydive fast lane: allow / confirm / deny before a Genie bridge act call.

A compact adaptation of freefall's safety gate (src/freefall/safety/gate.py, MIT, vendored next door in
`_freefall/`): the deterministic rule tiers that need no model — hard deny, always-confirm, and the
risky-element-name floor. The full freefall gate also asks a decision model for a risk score; that is not
ported here: anything that is not clearly safe comes back as `confirm`, and the lane stops and falls back to
the Brain's ask_user / L2 flow (tools/desktop.py), which already knows how to ask the user.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ._freefall.commands import Command

LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85  ")

# Deleting files (move to Trash, empty Trash, delete immediately).
CONFIRM_COMBOS = (
    frozenset({"cmd", "delete"}),
    frozenset({"cmd", "shift", "delete"}),
    frozenset({"cmd", "option", "delete"}),
)
# Quitting an app or closing its window.
CLOSE_COMBOS = (
    frozenset({"cmd", "q"}),
    frozenset({"cmd", "w"}),
    frozenset({"cmd", "shift", "w"}),
)
# Send shortcuts: Cmd+Return sends in Mail, Messages, Slack, Gmail, Outlook; Cmd+Shift+D is Mail's Send.
SEND_COMBOS = (
    frozenset({"cmd", "return"}),
    frozenset({"cmd", "shift", "d"}),
)
# Control+M is a carriage return and Control+J a line feed in a terminal: both run the line like Return.
RETURN_CHORDS = (
    frozenset({"control", "m"}),
    frozenset({"control", "j"}),
)
# Keys that press whatever has keyboard focus.
FOCUS_KEYS = frozenset({"return", "space"})

# Shell text that runs destructive commands or scripts straight from the network. The full freefall gate has
# a much larger pattern set (shell wrappers, interpreters, Windows cmd/powershell); this covers the common
# shapes and is deny-only (a false positive only means "let the Brain handle it").
DENY_TEXT = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"\bdiskutil\s+erase|csrutil\s+disable|"
    r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k)?sh|python[0-9.]*|perl|ruby|node|osascript)\b)",
    re.I,
)

# Names of controls that do something consequential (mirrors Genie's L2_LABEL in tools/desktop.py).
RISKY_NAME = re.compile(
    r"发送|发出|提交|删除|移除|清空|支付|付款|购买|下单|结算|发布|分享|转账|退出登录|注销|"
    r"\bsend\b|\bsubmit\b|\bdelete\b|\bremove\b|\bpay\b|\bpurchase\b|\bbuy\b|\bcheckout\b|\bpost\b|\bpublish\b|\btransfer\b|"
    r"\bconfirm\b|\bok\b|\btrash\b|\berase\b|\bformat\b",
    re.I,
)


@dataclass(frozen=True)
class Verdict:
    action: str  # allow | confirm | deny
    reason: str = ""


ALLOW = Verdict("allow")


def _confirm(reason: str) -> Verdict:
    return Verdict("confirm", reason)


def _deny(reason: str) -> Verdict:
    return Verdict("deny", reason)


def _is_control(ch: str) -> bool:
    return ch not in LINE_BREAKS and unicodedata.category(ch) == "Cc"


def check(cmd: Command, *, target_name: str = "", target_role: str = "") -> Verdict:
    """The verdict for one parsed line. Pure: no model, no I/O, no clock."""
    v = cmd.verb
    a = cmd.args
    if v in ("type", "el_type"):
        text = a.get("text") or ""
        if DENY_TEXT.search(text):
            return _deny("shell text that runs a destructive command or a script from the network")
        if v == "el_type" and target_name and RISKY_NAME.search(target_name):
            return _confirm(f"acts on 「{target_name}」")
        if any(ch in LINE_BREAKS for ch in text):
            return _confirm("typed text has a line break, which presses Return mid-text and can send")
        if any(_is_control(ch) for ch in text):
            return _confirm("typed text has control characters (Tab, Escape…) that can move focus or submit")
        return ALLOW
    if v == "press":
        keys = frozenset(a.get("keys") or ())
        if keys in CONFIRM_COMBOS:
            return _confirm("deletes files")
        if keys in CLOSE_COMBOS:
            return _confirm("quits or closes")
        if keys in SEND_COMBOS:
            return _confirm("sends the message or email")
        if keys in RETURN_CHORDS:
            return _confirm("acts like Return and can submit or send")
        if keys & FOCUS_KEYS and target_name and RISKY_NAME.search(target_name):
            return _confirm(f"presses 「{target_name}」")
        return ALLOW
    if v in ("click", "double", "el_press", "el_type", "el_focus"):
        if target_name and RISKY_NAME.search(target_name):
            return _confirm(f"acts on 「{target_name}」")
        return ALLOW
    if v in ("move", "drag", "scroll", "open", "wait", "say", "done"):
        return ALLOW
    if v in ("hold", "release", "inspect", "copy", "task", "note", "point_at", "focus", "el_point"):
        # Not dangerous, just not wired to a Genie bridge call yet: the executor reports "unsupported" and the
        # lane hands the request to the Brain.
        return ALLOW
    return _deny(f"unsupported command {v!r}")


def would_ask(verdict: Verdict, *, dry_run: bool) -> bool:
    """In dry-run nothing is injected, so a confirm verdict is reported, not blocked (freefall does the same)."""
    return verdict.action == "confirm" and dry_run
