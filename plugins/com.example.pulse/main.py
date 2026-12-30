"""任务脉搏 (com.example.pulse) — the example code plugin (docs/11 §4.5, §9.3 P2-5).

It shows the three things a code plugin usually does, with nothing but the SDK and the standard library:

    an event handler   task.finished → count it in ctx.storage (per day, last 14 days kept)
    a tool             pulse_stats → the counts, for the brain ("今天做了多少事？"); show=true also puts them on a card
                       (ctx.cards.show: the card carries this plugin's origin, only it can update it)
    an automation      daily at {{settings.summary_at}} → the `schedule` event → one line of summary, kept in storage and
                       — when the `announce` setting is on — said through ctx.notify (静默模式: only recorded)

It never sees task contents beyond Genie's one-line answer (`say`, cut to 80 characters here) and keeps nothing else.
"""
import datetime as dt

from genie_plugin import plugin

KEEP_DAYS = 14
OK = ("done",)
BAD = ("failed",)


def _today(at=None) -> str:
    t = dt.datetime.fromtimestamp(at) if isinstance(at, (int, float)) else dt.datetime.now()
    return t.strftime("%Y-%m-%d")


def _days(ctx) -> dict:
    d = ctx.storage.get("days", {})
    return d if isinstance(d, dict) else {}


@plugin.on("activate")
def activate(ctx):
    ctx.log.info("任务脉搏启动：已记录 %s 天", len(_days(ctx)))


@plugin.on("task.finished")
def on_task(ctx, e):
    days = _days(ctx)
    day = days.setdefault(_today(e.get("at")), {"done": 0, "failed": 0, "other": 0})
    status = str(e.get("status") or "")
    key = "done" if status in OK else "failed" if status in BAD else "other"
    day[key] = int(day.get(key, 0)) + 1
    for old in sorted(days)[:-KEEP_DAYS]:
        days.pop(old, None)
    ctx.storage.set("days", days)
    ctx.storage.set("last", {"status": status, "say": str(e.get("say") or "")[:80], "at": e.get("at")})


@plugin.tool("pulse_stats")
def stats(ctx, args):
    n = args.get("days") or 1
    try:
        n = max(1, min(int(n), KEEP_DAYS))
    except (TypeError, ValueError):
        n = 1
    days = _days(ctx)
    today = dt.date.today()
    want = [(today - dt.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]
    per_day = {d: days.get(d, {"done": 0, "failed": 0, "other": 0}) for d in want}
    out = {
        "days": per_day,
        "done": sum(int(v.get("done", 0)) for v in per_day.values()),
        "failed": sum(int(v.get("failed", 0)) for v in per_day.values()),
        "last": ctx.storage.get("last"),
        "last_summary": ctx.storage.get("last_summary"),
    }
    if args.get("show"):
        last = (out["last"] or {}).get("say") or "还没有"
        card = {"kind": "panel", "title": "任务脉搏" if n == 1 else f"任务脉搏 · 最近 {n} 天", "sigil": "spark", "tone": "neutral",
                "blocks": [{"type": "metric", "label": "做完", "value": str(out["done"])},
                           {"type": "metric", "label": "失败", "value": str(out["failed"])},
                           {"type": "text", "md": f"最后一个任务：{last}"}]}
        out["card_id"] = ctx.cards.show(card, ctx.storage.get("card_id"))
        ctx.storage.set("card_id", out["card_id"])
    return out


def summary_text(day: dict) -> str:
    done, failed = int(day.get("done", 0)), int(day.get("failed", 0))
    if not done and not failed:
        return "今天还没有做完的任务。"
    return f"今天做完了 {done} 个任务" + (f"，有 {failed} 个没成" if failed else "，全都成了") + "。"


@plugin.on("schedule")
def daily(ctx, e):
    if e.get("automation") != "daily":
        return
    text = summary_text(_days(ctx).get(_today(), {}))
    ctx.storage.set("last_summary", {"text": text, "at": e.get("at")})
    if ctx.settings.get("announce"):
        ctx.notify(text, title="任务脉搏")
