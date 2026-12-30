"""Claude Code ⇄ Genie permission prompts (docs/09 · 放行).

A Claude Code session Genie started runs headless (`claude -p`): nobody is at its terminal to answer "may I run this
command?". Without help, anything its permission mode doesn't allow is simply refused and the job stalls. So Genie
starts it with `--permission-prompt-tool mcp__genie_permit__ask`, and this tiny stdio MCP server is that tool: each
prompt becomes a question to the user — chips under the orb, or buttons on Feishu when the task came from there —
and the answer (允许 / 本任务都允许 / 不允许) goes back to Claude Code as {"behavior": "allow" | "deny"}. Claude Code's
own multiple-choice questions (AskUserQuestion) come through here as well: the user's picks go back in
updatedInput.answers.

    claude -p … --mcp-config '{"mcpServers":{"genie_permit":{"command":"<python>","args":["<this file>","--run","cc1"]}}}' \
               --permission-prompt-tool mcp__genie_permit__ask

It talks to genie-core over the connector port's internal endpoint (POST /v1/internal/permit, local only, authorised
with a one-time key from permit.key in Genie's support folder, passed as --support). Standard library only; nothing in
this folder may shadow a stdlib module name.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

SUPPORT = Path.home() / "Library/Application Support/OpenGenie"
TOOL = {
    "name": "ask",
    "description": "Ask the user (through Genie) whether Claude Code may use a tool.",
    "inputSchema": {"type": "object", "properties": {
        "tool_name": {"type": "string"}, "input": {"type": "object"}, "tool_use_id": {"type": "string"}},
        "required": ["tool_name"]},
}


def _support(arg: str) -> None:
    global SUPPORT
    if arg:
        SUPPORT = Path(arg)


def _url() -> str:
    try:
        return json.loads((SUPPORT / "connect.json").read_text())["url"].rstrip("/")
    except (OSError, ValueError, KeyError):
        return "http://127.0.0.1:47830"


def ask(run: str, tool: str, inp: dict, mode: str = "ask") -> dict:
    try:
        key = (SUPPORT / "permit.key").read_text().strip()
    except OSError:
        key = ""
    body = json.dumps({"run": run, "tool": tool, "input": inp, "mode": mode}, ensure_ascii=False).encode()
    req = urllib.request.Request(_url() + "/v1/internal/permit", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Genie-Permit": key})
    try:
        with urllib.request.urlopen(req, timeout=960) as r:   # noqa: S310 — local Genie; the user may take a while
            d = json.loads(r.read().decode() or "{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return {"behavior": "deny", "message": f"Genie 没有回应（{e}），这一步没放行。"}
    if d.get("allow"):
        upd = d.get("updatedInput")
        return {"behavior": "allow", "updatedInput": upd if isinstance(upd, dict) else inp}
    return {"behavior": "deny", "message": d.get("message") or "用户没有同意这一步。换个不需要它的做法，或者停下来说明需要什么。"}


def main() -> None:
    ap = argparse.ArgumentParser(prog="genie-permit")
    ap.add_argument("--run", default="")
    ap.add_argument("--support", default="")
    ap.add_argument("--mode", default="ask")
    args = ap.parse_args()
    run = args.run
    _support(args.support)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            continue
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                      "capabilities": {"tools": {"listChanged": False}}, "serverInfo": {"name": "genie_permit", "version": "1.0"}}
        elif method == "tools/list":
            result = {"tools": [TOOL]}
        elif method == "tools/call":
            a = params.get("arguments") or {}
            verdict = ask(run, str(a.get("tool_name") or ""), a.get("input") if isinstance(a.get("input"), dict) else {}, args.mode)
            result = {"content": [{"type": "text", "text": json.dumps(verdict, ensure_ascii=False)}]}
        elif method == "ping":
            result = {}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": method}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
