"""MCP bridge for AI clients (docs/08): a stdio MCP server that talks to the connector port over HTTP.

    claude mcp add genie -- "~/Library/Application Support/OpenGenie/bridge/genie-mcp" --token gk_…
    (genie-core keeps a copy of this file and that launcher in its support folder: integrations.ensure_bridge)

Run it as a plain script (settings › 连接 › 接入方式 gives the exact command). Standard library only, and nothing in
this folder may shadow a stdlib module name (the script's folder is first on sys.path). Finds the port from --url, $GENIE_URL,
~/Library/Application Support/OpenGenie/connect.json, or the default 47830.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

SERVER = {"name": "opengenie", "version": "1.0"}
PROTOCOL = "2025-06-18"

TOOLS = [
    {"name": "genie_notify",
     "description": "Tell the user something through Genie, the desktop assistant (a line under its orb, or spoken aloud). "
                    "Use it when a long job finishes, fails, or needs attention while the user may be away from this window.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "What to tell the user, one or two sentences."},
         "title": {"type": "string"},
         "level": {"type": "string", "enum": ["silent", "notify", "speak"],
                   "description": "silent = just record; notify = subtitle (default); speak = Genie says it aloud"},
         "trigger": {"type": "string", "description": "Event name such as task.done or build.failed (the user can tune each one)."}},
         "required": ["text"]}},
    {"name": "genie_ask",
     "description": "Ask the user a question through Genie and wait for the answer (buttons under the orb, or spoken). "
                    "Returns the chosen option / typed answer, or that it timed out.",
     "inputSchema": {"type": "object", "properties": {
         "question": {"type": "string"},
         "options": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
         "free_text": {"type": "boolean", "description": "Allow a free answer besides the options."},
         "timeout_s": {"type": "integer", "minimum": 10, "maximum": 900, "default": 300}},
         "required": ["question"]}},
    {"name": "genie_status",
     "description": "Show progress of a long-running job on the user's desktop (a small card that updates).",
     "inputSchema": {"type": "object", "properties": {
         "job": {"type": "string"}, "text": {"type": "string"},
         "progress": {"type": "number", "minimum": 0, "maximum": 1},
         "state": {"type": "string", "enum": ["running", "done", "failed"]}},
         "required": ["job", "text"]}},
    {"name": "genie_sync",
     "description": "Share a piece of current context with Genie (e.g. the branch you are on, what you are working on). "
                    "Genie's own model sees it when the user talks to it. Empty text removes the key.",
     "inputSchema": {"type": "object", "properties": {
         "key": {"type": "string"}, "text": {"type": "string"},
         "ttl_s": {"type": "integer", "minimum": 10, "maximum": 604800, "default": 3600}},
         "required": ["key", "text"]}},
    {"name": "genie_show",
     "description": (
         "Show a card on the user's desktop: markdown with a title (headings, lists, tables, code all render), or a GenieUI "
         "card spec — which can be a live little app. Plain reading goes into Genie's 通知 card; a card with buttons / inputs "
         "/ a canvas / live `sources` / `services`, or dock: 'stay', or standalone: true, is a card of its own. Give it an `id` "
         "and send the same id again to UPDATE it in place "
         "(updates don't pop it out of the screen edge; alert: true does). A card of its own is checked ~2 s after it is "
         "shown and the answer reports problems (script errors, failed local requests, failing sources) — fix and resend. "
         "Live data without code: card.sources = {name: {url: 'http://127.0.0.1:PORT/path' | 'svc://service/path', every: 5, "
         "stream?: true}} and write {{name.field}} in any block string (a field that is only '{{name.list}}' becomes the value, "
         "e.g. table rows / chart data). Blocks: heading text metric kv list table chart progress steps callout code image "
         "link input checklist actions stack columns canvas. canvas = sandboxed HTML/JS: fetch() only to this Mac "
         "(127.0.0.1 / localhost / svc://), no internet / WebSocket / CDN scripts; Genie.on('data', fn), Genie.store "
         "(persists), Genie.send(event). Need a backend? genie_service. Read genie_card_help once for the full guide."),
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string"}, "markdown": {"type": "string"},
         "card": {"type": "object", "description": "GenieUI spec {kind, title, sigil, tone, dock, style, sources, services, store, blocks:[...]} (optional)."},
         "id": {"type": "string", "description": "Your name for this card; the same id updates it in place."},
         "quiet": {"type": "boolean", "description": "Update without popping the card out (default for updates)."},
         "alert": {"type": "boolean", "description": "Pop the card out again on this update."},
         "standalone": {"type": "boolean", "description": "A card of its own even if it is only text."}}}},
    {"name": "genie_card_status",
     "description": "Check one of your cards: is it on screen (or tucked / in a collection), its size, script errors inside it, "
                    "its local requests and live sources. snapshot: true adds a picture of the card so you can see it.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string", "description": "The id you gave in genie_show."},
         "snapshot": {"type": "boolean", "default": False}},
         "required": ["id"]}},
    {"name": "genie_card_help",
     "description": "The full guide to Genie cards: every block, live sources and {{templates}}, canvas rules, card services, "
                    "examples. Read it before making a card that updates itself or needs a backend.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "genie_service",
     "description": (
         "A backend for a card, run and supervised by Genie on this Mac (it outlives your session, restarts if it crashes, "
         "comes back after a restart while a card uses it). action: create | update | status | logs | restart | stop | delete | list. "
         "create/update: name, title, files {relative path: content}, cmd (run in the service folder with the user's login shell; "
         "PORT and HOST=127.0.0.1 are set — listen on them), health (a path that answers 200 when ready), env. The user approves "
         "the code the first time (and after changes — a change shows them a diff, and the approved version keeps running "
         "until they say yes; the call answers within ~90 s even if they haven't, and their yes later still applies). "
         "Cards reach it at svc://NAME/path (sources url, canvas fetch, img src) and list it in card.services. Use logs to debug."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["create", "update", "status", "logs", "restart", "stop", "delete", "list"]},
         "name": {"type": "string", "description": "a-z 0-9 -, unique per service"},
         "title": {"type": "string"},
         "files": {"type": "object", "description": "{relative path: file content}"},
         "cmd": {"type": "string", "description": "e.g. python3 server.py  (or node server.js)"},
         "health": {"type": "string", "description": "e.g. /health"},
         "env": {"type": "object"},
         "lines": {"type": "integer", "description": "logs: how many lines (default 80)"}},
         "required": ["action"]}},
    {"name": "genie_inbox",
     "description": "Get messages for you from the user via Genie: replies to your questions, things the user asked Genie to "
                    "tell you, and invocations of actions you declared. Optionally wait for the next one.",
     "inputSchema": {"type": "object", "properties": {
         "wait_s": {"type": "integer", "minimum": 0, "maximum": 60, "default": 0}}}},
    {"name": "genie_secret",
     "description": "Get a password, API key or token the user keeps in Genie's 密钥库 (macOS Keychain). The user approves "
                    "each request with Touch ID or their Mac password — the dialog shows your name, which secret and `why` — "
                    "and Genie tells them you got it. Returns the value. Use it only for the step at hand: never print it, "
                    "write it into files, logs or commits, or repeat it to the user. `list: true` returns the names only.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "The secret's name in the 密钥库 (use list first if unsure)."},
         "why": {"type": "string", "description": "What you need it for, in a few words (shown in the approval dialog)."},
         "list": {"type": "boolean", "description": "Just list the names (no values, no approval needed)."}}}},
    {"name": "genie_result",
     "description": "Answer an `invoke` message from genie_inbox: the result of running one of your declared actions.",
     "inputSchema": {"type": "object", "properties": {
         "in_reply_to": {"type": "string"}, "text": {"type": "string"}, "ok": {"type": "boolean", "default": True}},
         "required": ["in_reply_to", "text"]}},
]


# What the AI on the other end reads about Genie (MCP clients put this into their system prompt).
INSTRUCTIONS = """Genie (OpenGenie) is the user's desktop assistant on this Mac: an orb on the screen that talks with the user by voice, \
can see the screen and operate the computer, keeps their notes and files (信息库) and their passwords / API keys (密钥库), \
and reaches them on Feishu when they are away. These tools let you reach the user through Genie even when they aren't \
looking at your window. Write to the user in their language (usually Chinese).
- genie_notify: you finished something that took a while, something failed, or you need the user to come back. One or \
two sentences, conclusion first ("测试全过了，改了 3 个文件"). level=speak only when it matters right now. Not for routine steps.
- genie_ask: you need a decision and the user may be away (deploy?, which option?). ≤4 short options; it waits for the answer.
- genie_status: progress of a long job; keep the same job name, end with state done or failed.
- genie_show: a longer result the user should read (a summary, a table) as a card on their desktop — or a live little app
  (sources that refresh, a canvas, a backend via genie_service). Give it an id to update it in place; read the status it
  returns; genie_card_status shows a card's errors and a picture of it; genie_card_help is the full guide.
- genie_service: a backend for a card that Genie runs and keeps alive on this Mac (outlives your session).
- genie_sync: what you're working on (branch, task), so the user can ask Genie about it later.
- genie_inbox: messages the user sent you through Genie ("告诉 Claude Code …"). Check it when you start and after long steps.
- genie_secret: a password / API key / token the user keeps in Genie's 密钥库. The user approves with Touch ID every time and \
Genie tells them you got it. Ask with `why`; use the value only for that step — never print, log, commit or repeat it. \
Don't ask the user to paste secrets into the chat; ask Genie.
- genie_result: answer an `invoke` from genie_inbox.
Don't send the same message twice; one notify at the end of a task is usually enough."""


def discover(url: str | None) -> str:
    if url:
        return url.rstrip("/")
    if os.environ.get("GENIE_URL"):
        return os.environ["GENIE_URL"].rstrip("/")
    info = Path.home() / "Library/Application Support/OpenGenie/connect.json"
    try:
        return json.loads(info.read_text())["url"].rstrip("/")
    except (OSError, ValueError, KeyError):
        return "http://127.0.0.1:47830"


def own_session() -> str:
    """The Claude Code session that started this MCP server (its record in ~/.claude/sessions/<pid>.json)."""
    try:
        d = json.loads((Path.home() / f".claude/sessions/{os.getppid()}.json").read_text())
        return str(d.get("sessionId") or "")
    except (OSError, ValueError):
        return ""


class Client:
    def __init__(self, url: str, token: str):
        self.url, self.token = url, token
        self.since = 0
        self.session = own_session()

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 15) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310 — local Genie
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode() or "{}")
            except ValueError:
                return {"ok": False, "error": {"code": str(e.code), "message": e.reason}}
        except (TimeoutError, socket.timeout) as e:   # Genie is there but slow to answer (e.g. waiting for the user)
            return {"ok": False, "error": {"code": "timeout", "message": f"Genie 在 {timeout:.0f} 秒内没有答复（{e}）。它可能还在处理或在等用户，"
                                                                          "稍后用 status / genie_card_status 查结果，不要立刻重发。"}}
        except urllib.error.URLError as e:
            if isinstance(e.reason, (TimeoutError, socket.timeout)):
                return {"ok": False, "error": {"code": "timeout", "message": f"Genie 在 {timeout:.0f} 秒内没有答复。它可能还在处理或在等用户，"
                                                                              "稍后用 status / genie_card_status 查结果，不要立刻重发。"}}
            return {"ok": False, "error": {"code": "offline", "message": f"连不上 Genie（{self.url}）：{e.reason}。Genie 可能没在运行。"}}
        except OSError as e:
            return {"ok": False, "error": {"code": "offline", "message": f"连不上 Genie（{self.url}）：{e}"}}

    # ---- tools
    def run(self, name: str, a: dict) -> tuple[str, bool]:
        if name == "genie_notify":
            r = self.call("POST", "/v1/notify", {k: a[k] for k in ("text", "title", "level", "trigger") if a.get(k)})
            return (f"Delivered ({r.get('delivered')})." if r.get("ok") else _err(r)), not r.get("ok")
        if name == "genie_ask":
            t = int(a.get("timeout_s") or 300)
            body = {"question": a["question"], "options": a.get("options") or [], "wait": t, "ttl": t + 30}
            if "free_text" in a:
                body["free_text"] = bool(a["free_text"])
            r = self.call("POST", "/v1/ask", body, timeout=t + 20)
            if not r.get("ok"):
                return _err(r), True
            if r.get("answered"):
                if r.get("expired"):
                    return "The question expired without an answer.", False
                ans = r.get("label") or r.get("text") or ""
                return f"The user answered: {ans}" + (f" (option id: {r['choice']})" if r.get("choice") else ""), False
            return f"No answer within {t}s (question id {r.get('ask_id')}; a late answer will show up in genie_inbox).", False
        if name == "genie_status":
            r = self.call("POST", "/v1/status", {k: a[k] for k in ("job", "text", "progress", "state") if k in a})
            return ("OK." if r.get("ok") else _err(r)), not r.get("ok")
        if name == "genie_sync":
            r = self.call("POST", "/v1/context", {"key": a["key"], "text": a.get("text", ""), "ttl": a.get("ttl_s") or 3600})
            return ("Synced." if r.get("ok") else _err(r)), not r.get("ok")
        if name == "genie_show":
            body = {"card": a["card"]} if isinstance(a.get("card"), dict) else {"title": a.get("title") or "", "markdown": a.get("markdown") or ""}
            for k in ("id", "quiet", "alert", "standalone"):
                if a.get(k) not in (None, ""):
                    body[k] = a[k]
            r = self.call("POST", "/v1/card", body, timeout=40)
            if not r.get("ok"):
                return _err(r), True
            if r.get("card") == "cx.notices":
                return (f"{'Updated' if r.get('updated') else 'Added'} as an entry in Genie's 通知 card (it only holds things to read). "
                        "For a card of its own that stays on the desktop (a dashboard), send it again with standalone: true "
                        "or card.dock: \"stay\"."), False
            head = f"{'Updated' if r.get('updated') else 'Shown'} card id={r.get('id')}."
            if r.get("notes"):
                head += "\n" + "\n".join(f"- {x}" for x in r["notes"])
            return head + ("\n" + _status_text(r["status"]) if r.get("status") else ""), False
        if name == "genie_card_status":
            r = self.call("POST", "/v1/card_status", {"id": a.get("id") or "", "snapshot": bool(a.get("snapshot"))}, timeout=30)
            if not r.get("ok"):
                return _err(r), True
            out = [{"type": "text", "text": _status_text(r)}]
            if r.get("snapshot"):
                out.append({"type": "image", "data": r["snapshot"], "mimeType": "image/png"})
            return out, False
        if name == "genie_card_help":
            try:
                with urllib.request.urlopen(self.url + "/v1/cards", timeout=15) as resp:   # noqa: S310 — local Genie
                    return resp.read().decode("utf-8"), False
            except (urllib.error.URLError, OSError) as e:
                return f"Genie: could not read the guide ({e})", True
        if name == "genie_service":
            r = self.call("POST", "/v1/service", {k: v for k, v in a.items() if v not in (None, "")}, timeout=200)
            if not r.get("ok"):
                return _err(r), True
            return json.dumps({k: v for k, v in r.items() if k != "ok"}, ensure_ascii=False, indent=1), False
        if name == "genie_inbox":
            w = int(a.get("wait_s") or 0)
            who = f"&reader=session:{self.session}" if self.session else ""
            r = self.call("GET", f"/v1/inbox?since={self.since}&wait={w}{who}", timeout=w + 15)
            if not r.get("ok"):
                return _err(r), True
            msgs = r.get("messages") or []
            self.since = r.get("next") or self.since
            if not msgs:
                return "No new messages.", False
            return json.dumps(msgs, ensure_ascii=False, indent=1), False
        if name == "genie_secret":
            if a.get("list"):
                r = self.call("POST", "/v1/secret", {"list": True})
                if not r.get("ok"):
                    return _err(r), True
                items = r.get("secrets") or []
                return ("Secrets (names only): " + "; ".join(
                    i["name"] + (f" ({i['account']})" if i.get("account") else "") + (f" — {i['note']}" if i.get("note") else "")
                    for i in items)) if items else "The 密钥库 is empty.", False
            if not a.get("name"):
                return "Give the secret's name (or list: true).", True
            r = self.call("POST", "/v1/secret", {"name": a["name"], "why": a.get("why") or ""}, timeout=200)
            if not r.get("ok"):
                return _err(r), True
            acct = f" (account: {r['account']})" if r.get("account") else ""
            return (f"The user approved. {r.get('name')}{acct}:\n{r.get('value')}\n\n"
                    "Use it only for this step; don't print it, save it to files/logs/commits, or repeat it."), False
        if name == "genie_result":
            r = self.call("POST", "/v1/result", {"in_reply_to": a["in_reply_to"], "text": a["text"], "ok": a.get("ok", True)})
            return ("Sent." if r.get("ok") else _err(r)), not r.get("ok")
        return f"Unknown tool {name}", True


def _status_text(st: dict) -> str:
    """A card's status (hub.card_health) in a few lines for the AI."""
    if not st.get("shown"):
        return f"Not on screen: {st.get('note') or 'closed'}."
    lines = [f"State: {st.get('state')} · {(st.get('size') or {}).get('w')}×{(st.get('size') or {}).get('h')} · {st.get('summary') or ''}"]
    probs = st.get("problems") or []
    if probs:
        lines.append("Problems (fix and send the same id again):")
        lines += [f"- {p}" for p in probs[:12]]
    else:
        lines.append("No errors reported from inside the card.")
    return "\n".join(lines)


def _err(r: dict) -> str:
    e = r.get("error") or {}
    return f"Genie: {e.get('message') or e.get('code') or 'error'}"


def serve(client: Client) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:   # notifications (initialized, cancelled): nothing to answer
            continue
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                          "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER,
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                out, is_err = client.run(params.get("name", ""), params.get("arguments") or {})
                content = out if isinstance(out, list) else [{"type": "text", "text": out}]
                result = {"content": content, "isError": is_err}
            else:
                _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}})
                continue
            _send({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as e:  # noqa: BLE001
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}})


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    ap = argparse.ArgumentParser(prog="genie-mcp", description="MCP bridge to OpenGenie's connector port")
    ap.add_argument("--token", default=os.environ.get("GENIE_TOKEN"))
    ap.add_argument("--url", default=None)
    args = ap.parse_args()
    if not args.token:
        sys.stderr.write("genie-mcp: pass --token (or set GENIE_TOKEN); create one in Genie › 设置 › 连接\n")
        sys.exit(2)
    serve(Client(discover(args.url), args.token))


if __name__ == "__main__":
    main()
