"""Settings Genie may change in conversation (docs/07): its voice and the user's 约定 (standing rules).

Changes go through the settings RPC (apply_values), exactly like the settings page: saved, the page refreshes, and the
voice session reconnects — a few seconds later, so Genie can still say "好了" in the old session first.
"""
from __future__ import annotations

from .. import settings, voices
from ..memory import _STOP, _grams
from .registry import Registry, ToolContext, ToolError

MAX_RULES = 50
MAX_RULE = 200


def _allowed() -> bool:
    return bool(settings.get("settings.self_manage"))


def _apply(ctx: ToolContext, values: dict) -> str:
    rpc = getattr(ctx.conductor, "settings_rpc", None)
    if rpc is not None:
        return rpc.apply_values(values)
    settings.store().set(values)   # no settings RPC (scripts, tests): saved, applied on the next start
    return "hot"


def _voice_line(v: dict, cur: str) -> str:
    mark = "（正在用）" if v["id"] == cur else ""
    return f"- {v['name']}{mark}：{v['desc']}{' · ' + str(v['seconds']) + ' 秒' if v.get('seconds') else ''}  id={v['id'] or '默认'}"


def _rules() -> list[str]:
    return [str(r) for r in (settings.get("behavior.rules") or [])]


def _numbered(rules: list[str]) -> str:
    return "\n".join(f"{k}. {r}" for k, r in enumerate(rules, 1)) if rules else "（还没有约定）"


def _pick(rules: list[str], n, match: str | None) -> int:
    """The index of the rule meant: by its number (1-based), else the one most like `match`."""
    if n not in (None, ""):
        try:
            k = int(n)
        except (TypeError, ValueError):
            raise ToolError("invalid", f"n 应该是数字（1–{len(rules)}）") from None
        if not 1 <= k <= len(rules):
            raise ToolError("not_found", f"没有第 {k} 条约定，现在一共 {len(rules)} 条：\n{_numbered(rules)}")
        return k - 1
    q = _grams(match or "") - _STOP
    if not q:
        raise ToolError("invalid", "给出约定的编号 n，或者用 match 写出它的大意")
    best, sim = -1, 0.0
    for k, r in enumerate(rules):
        g = _grams(r) - _STOP
        s = len(q & g) / max(min(len(q), len(g)), 1) if g else 0
        if s > sim:
            best, sim = k, s
    if best < 0 or sim < 0.34:
        raise ToolError("not_found", f"没找到像「{match}」的约定。现在的约定：\n{_numbered(rules)}")
    return best


def register(reg: Registry) -> None:
    # ------------------------------------------------------------------ voice
    @reg.tool("voice_list", "列出 Genie 可以用的声音（预置音色和用户自己录的），标出正在用的那个。用户问“有哪些声音/音色”时用。",
              kind="coord")
    async def voice_list(ctx: ToolContext, a: dict):
        r = voices.list_voices(settings.get("front.voice") or "")
        cur = r["current"]
        return f"共 {len(r['voices'])} 个声音：\n" + "\n".join(_voice_line(v, cur) for v in r["voices"])

    @reg.tool("voice_set", "换 Genie 说话的声音。voice 写声音的名字（如“低沉男声”“温柔女声”“默认”“我自己的”）或 voice_list 里的 id。"
              "换好后语音会话几秒内重连，之后就用新声音说话。名字对不上时会返回可选的声音，问用户要哪个。",
              {"voice": {"type": "string"}}, ["voice"], kind="coord", available=_allowed)
    async def voice_set(ctx: ToolContext, a: dict):
        cur = settings.get("front.voice") or ""
        hit, others = voices.find(str(a.get("voice") or ""), cur)
        if hit is None:
            pool = others or voices.list_voices(cur)["voices"]
            raise ToolError("ambiguous" if others else "not_found",
                            ("有几个都对得上，问用户要哪个：\n" if others else f"没有叫「{a.get('voice')}」的声音。可以选：\n")
                            + "\n".join(_voice_line(v, cur) for v in pool))
        if hit["id"] == (cur if cur != "preset:default" else ""):
            return f"现在用的就是「{hit['name']}」。"
        if hit.get("missing"):
            raise ToolError("missing", f"「{hit['name']}」的音频文件找不到了，换一个吧。")
        effect = _apply(ctx, {"front.voice": hit["id"]})
        ctx.bridge.fire("show.emote", name="hello")
        tail = "语音会话几秒后重连，之后就是新声音。" if effect == "front" else "下次连上语音时生效。"
        return f"换成「{hit['name']}」了。{tail}"

    # ------------------------------------------------------------------ 约定 (behavior.rules)
    @reg.tool("rule_list", "列出用户定下的约定（希望 Genie 一直遵守的规矩），带编号。改或删之前先看编号。", kind="coord")
    async def rule_list(ctx: ToolContext, a: dict):
        rules = _rules()
        front = "；前台语音也遵守" if settings.get("behavior.rules_to_front") else "；只有大脑遵守"
        return f"共 {len(rules)} 条约定{front}：\n{_numbered(rules)}"

    @reg.tool("rule_add", "新加一条约定：用户希望你以后一直遵守的规矩（“以后别用表情符号”“写给别人的消息先给我看”）。"
              "写成一句清楚的规矩（≤60 字），不要带“用户说”。只是这一次的要求不要加；关于用户本人的事实用 remember。",
              {"text": {"type": "string"}}, ["text"], kind="coord", available=_allowed)
    async def rule_add(ctx: ToolContext, a: dict):
        text = " ".join(str(a.get("text") or "").split())[:MAX_RULE]
        if len(text) < 2:
            raise ToolError("invalid", "约定是空的")
        rules = _rules()
        if text in rules:
            return f"已经有这条约定了（第 {rules.index(text) + 1} 条）。"
        if len(rules) >= MAX_RULES:
            raise ToolError("full", f"约定已经有 {MAX_RULES} 条了，先删掉不需要的")
        _apply(ctx, {"behavior.rules": rules + [text]})
        ctx.bridge.fire("show.emote", name="nod")
        return f"约定好了（第 {len(rules) + 1} 条）：{text}"

    @reg.tool("rule_update", "改一条约定。n 是 rule_list 里的编号；不知道编号时用 match 写出它的大意。text 是改好后的完整约定。",
              {"n": {"type": "integer"}, "match": {"type": "string"}, "text": {"type": "string"}}, ["text"],
              kind="coord", available=_allowed)
    async def rule_update(ctx: ToolContext, a: dict):
        rules = _rules()
        k = _pick(rules, a.get("n"), a.get("match"))
        text = " ".join(str(a.get("text") or "").split())[:MAX_RULE]
        if len(text) < 2:
            raise ToolError("invalid", "改成的约定是空的；要删掉就用 rule_delete")
        old, rules[k] = rules[k], text
        _apply(ctx, {"behavior.rules": rules})
        ctx.bridge.fire("show.emote", name="nod")
        return f"第 {k + 1} 条约定改好了：「{old}」→「{text}」"

    @reg.tool("rule_delete", "删掉一条约定。n 是 rule_list 里的编号；不知道编号时用 match 写出它的大意。",
              {"n": {"type": "integer"}, "match": {"type": "string"}}, kind="coord", available=_allowed)
    async def rule_delete(ctx: ToolContext, a: dict):
        rules = _rules()
        k = _pick(rules, a.get("n"), a.get("match"))
        gone = rules.pop(k)
        _apply(ctx, {"behavior.rules": rules})
        ctx.bridge.fire("show.emote", name="oops")
        return f"删掉了第 {k + 1} 条约定：{gone}"
