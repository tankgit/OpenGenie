"""Chinese aliases for the Skydive fast lane's instant grammar (docs/12).

freefall's instant grammar (`_freefall/instant.py`, vendored unmodified) is English/Spanish. `to_english()`
maps a small, conservative set of Chinese phrases to the English instant phrasing freefall's matcher already
understands — 向下滚动 → `scroll down`, 下一个标签页 → `next tab`, 按 cmd+t → `press cmd+t`, 打开 Safari →
`open Safari` — and returns None for anything else. A None goes to the planner / Brain exactly like an
unmatched English phrase; the safety gate, executor and Genie Hands are unchanged.

Only whole-phrase matches count (a sentence with 并 / 然后 / 把 / 的 … is not an instant command), so task
requests are never hijacked.
"""

from __future__ import annotations

import re

from ._freefall.act.keys import parse_combo
from ._freefall.commands import quote

_TRAIL = " \t\r\n。．.!！?？~～,，、;；"
_POLITE_PREFIX = re.compile(r"^(?:请你?|麻烦你?|请帮忙|帮我|帮忙|给我)+")
_POLITE_SUFFIX = re.compile(r"(?:吧|好吗|可以吗|行吗|谢谢)$")

_MODS = {"cmd", "shift", "option", "control", "fn"}
_MOD_ZH = {
    "命令": "cmd", "命令键": "cmd", "cmd": "cmd", "command": "cmd", "⌘": "cmd",
    "shift": "shift", "shift键": "shift", "换档": "shift", "⇧": "shift",
    "选项": "option", "选项键": "option", "option": "option", "alt": "option", "⌥": "option",
    "控制": "control", "控制键": "control", "control": "control", "ctrl": "control", "⌃": "control",
    "fn": "fn",
}
_KEY_ZH = {
    "回车": "return", "回车键": "return", "enter": "return", "return": "return",
    "空格": "space", "空格键": "space", "space": "space",
    "删除": "delete", "删除键": "delete", "退格": "delete", "退格键": "delete",
    "delete": "delete", "backspace": "delete",
    "退出": "escape", "退出键": "escape", "esc": "escape", "escape": "escape",
    "制表": "tab", "制表键": "tab", "tab": "tab",
    "上": "up", "下": "down", "左": "left", "右": "right",
    "上箭头": "up", "下箭头": "down", "左箭头": "left", "右箭头": "right",
    "上方向键": "up", "下方向键": "down", "左方向键": "left", "右方向键": "right",
    "上键": "up", "下键": "down",
    "向上翻页": "pageup", "向下翻页": "pagedown", "上翻页": "pageup", "下翻页": "pagedown",
    "home": "home", "end": "end",
}
_ZH_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUM = r"[一二两三四五六七八九十\d]{1,3}"
# A phrase that reads like a task rather than a single action: never turned into an instant command.
_TASKY = re.compile(r"(并|和|然后|再|把|将|的|里|中|之后|以后|后|给|到|同时|以及|或者|但是|但|时候)")
# Sentence punctuation (ASCII "." stays allowed: it is part of "github.com" and "Safari.app").
_PUNCT = re.compile(r"[，,；;。！？\n]")

_SCROLL_DIR = {"down": r"(?:向下|往下|朝下|下)", "up": r"(?:向上|往上|朝上|上)"}
_SCROLL_VERB = r"(?:滚动?|滑动?|滑|滚)(?:动)?"


def _zh_num(s: str) -> int | None:
    s = s.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in _ZH_DIGITS:
        return _ZH_DIGITS[s]
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _ZH_DIGITS.get(left, 1) if left else 1
        ones = _ZH_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


def _chord(text: str) -> str | None:
    """`命令+T` / `cmd+t` / `回车` → a freefall/Génie combo string, or None."""
    t = text.strip().replace("＋", "+").replace("加", "+").replace(" ", "")
    if t.endswith("++"):  # "cmd++" is cmd and the "+" key
        parts = [p for p in t[:-2].split("+") if p] + ["+"]
    else:
        parts = [p for p in t.split("+") if p]
    if not parts:
        return None
    out: list[str] = []
    for p in parts:
        k = p.lower()
        if k in _MOD_ZH:
            out.append(_MOD_ZH[k])
        elif k in _KEY_ZH:
            out.append(_KEY_ZH[k])
        elif re.fullmatch(r"[a-z0-9]", k) or re.fullmatch(r"f(?:[1-9]|1[0-2])", k) or k in "-=[];',./\\`+":
            out.append(k)
        else:
            return None
    if all(k in _MODS for k in out):
        return None  # a modifier alone is not a key press
    chord = "+".join(out)
    return chord if parse_combo(chord) is not None else None


def _clean(text: str) -> str:
    t = text.strip()
    for _ in range(2):
        t2 = _POLITE_PREFIX.sub("", t)
        if t2 == t:
            break
        t = t2
    while True:
        t2 = _POLITE_SUFFIX.sub("", t).rstrip(_TRAIL)
        if t2 == t:
            break
        t = t2
    return t.strip(_TRAIL)


def to_english(text: str) -> str | None:
    """The English instant phrase for a Chinese instant command, or None (→ planner / Brain)."""
    if not isinstance(text, str) or "\n" in text:
        return None
    t = _clean(text)
    if not t or len(t) > 60:
        return None

    # --- repeat the last scroll ("again", "a little more")
    # Bare "继续" is NOT "again": after a pause or a question it means "carry on", so it goes to the planner /
    # Brain with the recent context instead of repeating the last scroll.
    if re.fullmatch(r"(?:再来一次|再来|再滚一次|再滚动一次|再滑一次|重复|重来|继续滚(?:动)?|继续滑(?:动)?)", t):
        return "again"
    if re.fullmatch(r"(?:再多?一点|再多?些|多来一点|多一点|再一点|再滚一点|再滚动一点|再滑一点|多滚一点)", t):
        return "a little more"

    # --- page scroll
    if re.fullmatch(r"(?:下一页|下一屏|往下翻(?:一)?页|向下翻(?:一)?页|翻到下一页|向下翻(?:一)?屏)", t):
        return "page down"
    if re.fullmatch(r"(?:上一页|上一屏|往上翻(?:一)?页|向上翻(?:一)?页|翻到上一页|向上翻(?:一)?屏)", t):
        return "page up"
    m = re.fullmatch(rf"{_SCROLL_DIR['down']}{_SCROLL_VERB}\s*(?:半|半张|半屏)\s*(?:页|屏)", t)
    if m:
        return "scroll down half a page"
    if re.fullmatch(rf"{_SCROLL_DIR['up']}{_SCROLL_VERB}\s*(?:半|半张|半屏)\s*(?:页|屏)", t):
        return "scroll up half a page"
    for word, name in (("down", _SCROLL_DIR["down"]), ("up", _SCROLL_DIR["up"])):
        m = re.fullmatch(rf"{name}{_SCROLL_VERB}\s*({_NUM})\s*(?:个)?(?:整的?)?(?:页|屏)", t)
        if m:
            n = _zh_num(m.group(1))
            if n is None or not 1 <= n <= 10:
                return None
            return f"scroll {word} {n} page{'s' if n != 1 else ''}"

    # --- scroll by a little / a lot
    m = re.fullmatch(rf"{_SCROLL_DIR['down']}{_SCROLL_VERB}\s*(?:一点点|一点|一小点|一小段)", t)
    if m:
        return "scroll down a bit"
    m = re.fullmatch(rf"{_SCROLL_DIR['up']}{_SCROLL_VERB}\s*(?:一点点|一点|一小点|一小段)", t)
    if m:
        return "scroll up a bit"
    m = re.fullmatch(rf"{_SCROLL_DIR['down']}{_SCROLL_VERB}\s*(?:很多|一大段|一大截|一大截子)", t)
    if m:
        return "scroll down a lot"
    m = re.fullmatch(rf"{_SCROLL_DIR['up']}{_SCROLL_VERB}\s*(?:很多|一大段|一大截|一大截子)", t)
    if m:
        return "scroll up a lot"

    # --- plain scroll [N]
    for word, name in (("down", _SCROLL_DIR["down"]), ("up", _SCROLL_DIR["up"])):
        m = re.fullmatch(rf"{name}{_SCROLL_VERB}\s*(?:({_NUM})\s*(?:格|下|次|行|步))?", t)
        if m:
            if not m.group(1):
                return f"scroll {word}"
            n = _zh_num(m.group(1))
            return f"scroll {word} {n}" if n and 1 <= n <= 30 else None

    # --- tabs
    if re.fullmatch(r"(?:下一个|下个|下一)(?:标签页|标签|页签)", t):
        return "next tab"
    if re.fullmatch(r"(?:上一个|上个|上一)(?:标签页|标签|页签)", t):
        return "previous tab"
    if re.fullmatch(r"(?:(?:打开|新建|新开|开)(?:一个)?)?新的?(?:标签页|标签|页签)", t):
        return "new tab"

    # --- view
    if re.fullmatch(r"放大(?:页面|网页|视图|一点|一下)?", t):
        return "zoom in"
    if re.fullmatch(r"缩小(?:页面|网页|视图|一点|一下)?", t):
        return "zoom out"

    # --- browser shortcuts (freefall's matcher gates them to a known browser; see BROWSER_ONLY)
    if re.fullmatch(r"刷新(?:页面|网页|一下)?|重新加载(?:页面)?", t):
        return "reload"
    if re.fullmatch(r"返回|后退|后退一页|返回上一页|回退(?:一页)?", t):
        return "back"
    if re.fullmatch(r"前进|前进一页|去下一页", t):
        return "go forward"
    if re.fullmatch(r"页内查找|页面内查找|页面查找|打开查找(?:栏|框)?|查找(?:页面|页内)?", t):
        return "find"
    if re.fullmatch(r"撤销(?:上一步|刚才的?操作)?|撤回(?:上一步)?", t):
        return "undo"

    # --- everyday editing shortcuts (press <chord>; none of them is in the gate's confirm set)
    _EDIT = {
        "复制": "press cmd+c", "拷贝": "press cmd+c",
        "粘贴": "press cmd+v",
        "剪切": "press cmd+x", "剪下": "press cmd+x",
        "全选": "press cmd+a",
        "保存": "press cmd+s", "保存文件": "press cmd+s",
        "全屏": "press cmd+control+f", "进入全屏": "press cmd+control+f", "退出全屏": "press cmd+control+f",
    }
    if t in _EDIT:
        return _EDIT[t]

    # --- pointer clicks at the pointer
    if re.fullmatch(r"双击(?:这里|这儿|它)?", t):
        return "double click"
    if re.fullmatch(r"(?:右键点击|右键单击|点击右键|单击右键|右键点|右击)(?:这里|这儿)?", t):
        return "right click"
    if re.fullmatch(r"(?:点击|单击|点一下|点)(?:这里|这儿|一下)*", t):
        return "click"

    # --- key chord ("按右键" / "按左键" is a mouse button, not the arrow key: leave it to the Brain)
    if t in {"按右键", "按下右键", "按左键", "按下左键", "按中键"}:
        return None
    m = re.fullmatch(r"按(?:下)?\s*(.+)", t)
    if m:
        rest = m.group(1).strip()
        chord = _chord(rest)
        if chord is None and rest.endswith("键"):
            chord = _chord(rest[:-1])
        return f"press {chord}" if chord else None

    # --- type text
    m = re.fullmatch(r"(?:输入|键入|打出|打字)\s*[\"“”'‘’](.+?)[\"“”'‘’]", t)
    if m:
        return "type " + quote(m.group(1))
    m = re.fullmatch(r"(?:输入|键入)\s*[:：]\s*(.+)", t)
    if m:
        return "type " + quote(m.group(1))
    m = re.fullmatch(r"(?:输入|键入)\s+([A-Za-z0-9_.@+\-]+)", t)
    if m:
        return "type " + quote(m.group(1))
    m = re.fullmatch(r"(?:输入|键入)([A-Za-z0-9_.@+\-]+)", t)
    if m:
        return "type " + quote(m.group(1))

    # --- open an app, folder or link (single phrase only: no task words, no punctuation)
    m = re.fullmatch(r"(?:打开|开启|启动|切换到|切到)\s*(.+)", t)
    if m:
        name = m.group(1).strip()
        if 1 <= len(name) <= 40 and not _PUNCT.search(name) and not _TASKY.search(name):
            return "open " + name
        return None
    return None


# ---------------------------------------------------------------------------------------------------------------
# Loose matching for O5's delegate_task: the duplex front rephrases the user's words into a full-sentence task
# ("在访达的下载目录窗口中向下滚动", "打开访达应用程序"). Exact whole-phrase matching above rejects those (的/中/应用程序…),
# so voice commands fell through to the planner. to_english_loose() accepts ONE action wrapped in context and
# still refuses anything that reads like several steps (然后 / 再 / 并 / a second action verb).
_LOOSE_SEQ = re.compile(r"(然后|接着|之后|以后|并且|同时|顺便|最后|再|并|告诉|看一下|看看|找一下|搜索|查一下)")
_OTHER_ACTION = re.compile(
    r"(打开|开启|启动|点击|单击|双击|输入|键入|按|关闭|关掉|切换|切到|退出|保存|复制|粘贴|删除|放大|缩小|刷新|滚动?|滑动?|滑|滚)")
# A negated sentence must never become the opposite action ("不要关闭窗口", "别打开 Safari", "先别向下滚动").
_NEG = re.compile(
    r"(?:^|[\s，,、])(?:请|麻烦|你|先|暂时|暂时先|千万|一定)?(?:不要|别|不用|不必|不需要|无需|甭|勿|不许|不能|不可|禁止)")
_LOOSE_AMT = {
    "一点点": "a bit", "一点": "a bit", "一些": "a bit", "一下": "a bit", "一滑": "a bit",
    "一小点": "a bit", "一小段": "a bit", "很多": "a lot", "一大段": "a lot", "一大截": "a lot",
}
_APP_ALIAS = {
    "访达": "Finder", "finder": "Finder", "safari": "Safari", "safari浏览器": "Safari",
    "备忘录": "Notes", "日历": "Calendar", "提醒事项": "Reminders", "计算器": "Calculator",
    "终端": "Terminal", "邮件": "Mail", "信息": "Messages", "地图": "Maps", "照片": "Photos",
    "音乐": "Music", "系统设置": "System Settings", "系统偏好设置": "System Settings",
    "预览": "Preview", "文本编辑": "TextEdit", "活动监视器": "Activity Monitor",
    "飞书": "Feishu", "feishu": "Feishu", "lark": "Feishu", "飞书客户端": "Feishu",
    "chrome": "Chrome", "google chrome": "Chrome", "浏览器": "Chrome", "谷歌浏览器": "Chrome",
}
_FOLDER_ALIAS = {
    "下载目录": "~/Downloads", "下载文件夹": "~/Downloads", "下载": "~/Downloads",
    "桌面": "~/Desktop", "文稿": "~/Documents", "文档": "~/Documents", "应用程序目录": "/Applications",
}


def to_english_loose(text: str) -> str | None:
    """One single action wrapped in context (O5's delegate_task wording) → English instant phrase, or None."""
    if not isinstance(text, str) or "\n" in text:
        return None
    if non_command(text) or re.search(r'[“”「」]', text):
        return None
    t = _clean(text)
    if not t or len(t) > 60:
        return None
    if _NEG.search(t) or _NOT_COMMAND.search(t) or wants_report(t):
        return None   # negated ("不要打开 Safari", "别关闭窗口"): planner / Brain decides, never the opposite action
    # O5 appends the screen context after a comma: "切换到下一个桌面，当前窗口是 Safari 浏览器".
    # Only a pure state description counts; a follow-up request ("…，然后告诉我 scrollY") stays multi-step.
    if "，" in t or "," in t:
        parts = re.split(r"[，,]", t, maxsplit=1)
        head, tail = parts[0].strip(), parts[1].strip()
        # A generic browser plus a visual description may refer to an existing window.
        # Do not silently select a different browser by discarding that description.
        if re.fullmatch(r"(?:打开|开启|启动|切到|切换到)\s*浏览器", head) and tail:
            return None
        if (head and re.match(r"^(?:当前窗口|当前|现在|目前|屏幕|窗口|浏览器|访达)", tail)
                and not re.search(r"(然后|告诉|再|并|请|帮|把|给|说|看|查|找|读|输入|打开|点|按|滚|滑|切|关)", tail)
                and not _LOOSE_SEQ.search(head)):
            t = head
    if _LOOSE_SEQ.search(t):
        return None
    # Common spoken variants; match the whole remaining command, never a second action.
    bare = re.sub(r"^(?:把|将|在)?(?:当前|这个|这张)?(?:页面|网页|浏览器|窗口|屏幕)?(?:里|中)?", "", t).strip()
    if re.fullmatch(r"(?:切换到|切换至|切到|换到|换至|转到)?[上下]一(?:个)?(?:标签页|标签|页签)", bare):
        return "previous tab" if "上" in bare else "next tab"
    if re.fullmatch(r"(?:新开|新建|开)(?:一个|个)?(?:新的?)?(?:标签页|标签|页签)", bare):
        return "new tab"
    if re.fullmatch(r"(?:回到|返回|退回|回退到)上一页", bare):
        return "back"
    if re.fullmatch(r"(?:刷新|重新加载)(?:一下)?(?:当前|这个)?(?:网页|页面)?", bare):
        return "reload"
    m = re.fullmatch(r"(?:滚动?|回|滑动?|拉|翻)到(?:页面|网页)?(?:最)?(顶|底)(?:部|端)?", bare)
    if m:
        return "press cmd+up" if m[1] == "顶" else "press cmd+down"
    m = re.fullmatch(r"(?:向|往)(上|下)翻(?:一点点?|一下|一些)", bare)
    if m:
        return "scroll up a bit" if m[1] == "上" else "scroll down a bit"
    m = re.fullmatch(r"按(?:一下|下)?\s*(.+?)(?:快捷键|组合键)?", bare)
    if m:
        chord = _chord(re.sub(r"(?i)(command|cmd|shift|control|option|ctrl)\s+(?=\w)", r"\1+", m[1].strip()))
        if chord:
            return f"press {chord}"
    # scroll at the end: "<context> 向下滚动 [一点 / 三下]"
    amt = rf"(一点点|一点|一些|一下|一滑|一小点|一小段|很多|一大段|一大截|({_NUM})\s*(?:格|下|次|行|步))?"
    for direction, names in (("down", _SCROLL_DIR["down"]), ("up", _SCROLL_DIR["up"])):
        m = re.search(rf"({names}{_SCROLL_VERB})(?:动)?\s*{amt}\s*(?:页面|网页|窗口|屏幕|视图|内容)?$", t)
        if m:
            if _OTHER_ACTION.search(t[: m.start()]):
                return None
            a = (m.group(2) or "").strip()
            if not a:
                return f"scroll {direction}"
            if m.group(3):
                n = _zh_num(m.group(3))
                return f"scroll {direction} {n}" if n and 1 <= n <= 30 else None
            word = _LOOSE_AMT.get(a)
            return f"scroll {direction} {word}" if word else None
    # page scroll / tabs / zoom / reload at the end
    if re.search(r"(下一页|下一屏|往下翻(?:一)?页|向下翻(?:一)?页|翻到下一页|向下翻(?:一)?屏)$", t) and not _OTHER_ACTION.search(t[:-2]):
        return "page down"
    if re.search(r"(上一页|上一屏|往上翻(?:一)?页|向上翻(?:一)?页|翻到上一页|向上翻(?:一)?屏)$", t) and not _OTHER_ACTION.search(t[:-2]):
        return "page up"
    m = re.search(r"(下一个|下个|下一)(标签页|标签|页签)$", t)
    if m and not _OTHER_ACTION.search(t[: m.start()]):
        return "next tab"
    m = re.search(r"(上一个|上个|上一)(标签页|标签|页签)$", t)
    if m and not _OTHER_ACTION.search(t[: m.start()]):
        return "previous tab"
    if re.fullmatch(r"(?:按(?:下)?\s*(?:cmd|command)\+t\s*)?(?:(?:打开|新建|新开|开)(?:一个)?)?新的?(?:标签页|标签|页签)", bare, re.I):
        return "new tab"
    m = re.search(r"(放大|缩小)(?:页面|网页|视图)?(?:一点|一下|一些)?$", t)
    if m and not _OTHER_ACTION.search(t[: m.start()]):
        return "zoom in" if m.group(1) == "放大" else "zoom out"
    if re.search(r"刷新(?:页面|网页|一下)?$|重新加载(?:页面)?$", t) and not _OTHER_ACTION.search(t.rsplit("刷新", 1)[0].rsplit("重新加载", 1)[0]):
        return "reload"
    # key chord: "按 cmd+t 快捷键" / "按下回车键"
    m = re.search(r"按(?:下)?\s*([^\s，,。.!！?？]{1,16})\s*(?:快捷键|组合键)?$", t)
    if m and not _OTHER_ACTION.search(t[: m.start()]):
        rest = m.group(1)
        chord = _chord(rest) or (_chord(rest[:-1]) if rest.endswith("键") else None)
        if chord:
            return f"press {chord}"
    # desktop (Mission Control spaces) at the end
    m = re.search(r"(下一个|下个|下一|右边(?:的)?)桌面$", t)
    if m and not _OTHER_ACTION.search(re.sub(r"^(?:切换到|切到|换到|去|到)", "", t[: m.start()])):
        return "press control+right"
    m = re.search(r"(上一个|上个|上一|左边(?:的)?)桌面$", t)
    if m and not _OTHER_ACTION.search(re.sub(r"^(?:切换到|切到|换到|去|到)", "", t[: m.start()])):
        return "press control+left"
    # close the front window / tab at the end: "关闭访达应用程序窗口" / "关闭当前标签页" / "关掉这个窗口" → cmd+w
    # (the same chord as typing 按 cmd+w; only the phrase ending in 窗口/标签页 is matched, never 关闭电脑 etc.)
    m = re.search(r"(?:关闭|关掉|关一下|关上)(?:当前|这个|现在的|目前的)?\s*[^，,。.!！?？]{0,16}?(?:窗口|标签页|标签)$", t)
    if m:
        if _OTHER_ACTION.search(t[: m.start()]):
            return None
        return "press cmd+w"
    # open an app or a folder at the end: "<context> 打开访达应用程序" / "打开下载目录"
    m = re.search(r"(?:打开|开启|启动|切到|切换到)\s*([^，,。.!！?？]{1,24}?)\s*(?:应用程序|应用|app|浏览器|软件)?$", t)
    if m:
        if _OTHER_ACTION.search(t[: m.start()]):
            return None
        name = m.group(1).strip()
        name = re.sub(r"\s*(浏览器|应用|软件)$", "", name).strip() or name
        if name in _FOLDER_ALIAS:
            return "open " + _FOLDER_ALIAS[name]
        key = name.lower()
        if key in _APP_ALIAS:
            return "open " + _APP_ALIAS[key]
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9 .\-]{0,24}", name) and not _TASKY.search(name):
            return "open " + name
        return None
    return None


# Voice only: don't treat a quoted instruction, a conditional, or an explanation as an imperative.
_NOT_COMMAND = re.compile(r'提醒我|记得|明天|稍后|一会儿|不要|不用|别|不许|不能|不必|无需|禁止|不想|不需要|怎么|如何|为什么|假如|如果|举例|解释|教我|能否|是否|吗$|(?<!什)么$|[？?]$')
_ACTION = re.compile(r'^(?:请你?|帮我|麻烦你?)*点(?![钟数名餐菜])|点(?:那个|这个|上面|下面|左边|右边)|点击|单击|双击|点一下|点开|点.{0,12}(?:按钮|链接|格子|图标|控件|位置)|滚动|[向往][上下](?:滑|翻|滚)|滑动|打开|关闭|新建|新开|启动|切换|切到|拖动|拖到|移动|移到|放大|缩小|刷新|输入|键入|按下|按一下|快捷键|复制|粘贴|选中|勾选|填入|选择|返回上一页|回到|scroll|click|\b(?:open|press|type|drag|move|switch|select|fill|go to)\b', re.I)
# Natural speech often puts the object before the action verb. Keep this separate from
# the short instant grammar so phrases such as “把窗口放到右半边” and
# “在日历里点六点到七点的格子” still enter the computer-operation route.
_MANIPULATION = re.compile(
    r'(?:点击|点一下|点开|点选|单击|双击|右键|点.{0,20}(?:按钮|链接|格子|图标|控件|位置)|'
    r'(?:在|对|把|将).{0,48}(?:点击|点一下|点开|点选|单击|双击|选中|选择|勾选|输入|填入)|'
    r'(?:移|挪|拖|放|摆).{0,24}(?:到|向|右|左|上|下|中间|半屏)|'
    r'(?:把|将).{0,48}(?:窗口|图片|图|文件|光标|鼠标|控件).{0,24}(?:移|挪|拖|放|摆)|'
    r'(?:屏幕|窗口|网页|页面|输入框|按钮|控件|图标|光标|鼠标).{0,20}(?:上|里|中|右|左|附近))', re.I)
_REPORT = re.compile(r'读一下|读取|念一下|返回(?:项目)?(?:编号|名称|内容|结果)|查看.{0,12}(?:文字|内容)|告诉|读出|念出|读给|念给|汇报|报告|说一下|说说|写的?是?什么|多少|是什么|\b(?:tell|read|report|what)\b', re.I)

_VISIBLE = re.compile(r'屏幕|画面|窗口|网页|页面|界面|标题|按钮|输入框|图标|指针|鼠标|左上角|右上角|中间|这个字')
_VISUAL_ASK = re.compile(r'什么|哪[个里边儿]|几[个行列种]|多少|颜色|位置|写[的着]|显示的?|读出|念出|念一下|读一下|识别|看清|看见|看到了?')
_NOT_VISUAL = re.compile(r'后台|https?://|搜索|查一下|查找|上网|访问|点进去|选一下|发送|提交|删除|支付|付款|下载|登录|翻页|拖拽|挪到|帮我找|点它|点开|点下|密码|验证码|私信', re.I)


def visual_question(text: str) -> bool:
    """A read-only question about the user's visible frame, not Genie's separate CDP page."""
    if not _VISIBLE.search(text) or not _VISUAL_ASK.search(text) or _NOT_VISUAL.search(text):
        return False
    if re.fullmatch(r'(?:读一下|读取|念一下)(?:这个|当前)?(?:页面|网页)(?:内容)?', _clean(text)):
        return False
    # 输入框 names a control; 输入 (without 框) instructs us to type. A mixed request
    # such as 打开网页再读一下标题 always stays on the verified action path.
    return not _ACTION.search(text.replace('输入框', '文本框'))


def non_command(text: str) -> bool:
    # “点一下，然后告诉我写的是什么？” is an action *and* a report, not a how-to question.
    if polite_open(text) and single_open(text):
        return False
    candidate = text.rstrip('？?') if wants_report(text) else text
    return bool(_NOT_COMMAND.search(candidate) or re.search(r"^(?:do not|don't|how (?:can|do|to)|if )", text, re.I))


def is_operation(text: str) -> bool:
    if polite_open(text):  # classify even ambiguous names, but never auto-launch them
        return True
    clean = text.replace('输入框', '文本框')
    if non_command(text) or re.search(r'^(?:总结|翻译|查记忆|记住|用工具)', text):
        return False
    return bool(
        web_search(text) or finder_folder(text) or notes_request(text)[1]
        or _ACTION.search(clean) or _MANIPULATION.search(clean)
    )


def cua_action_forbidden(text: str) -> bool:
    """Return whether a transcript contains work that must stay on delegate_task.

    The realtime schema cannot express conditional target rules. Keep this lexical guard
    in core so a mistaken structured call cannot turn a click, search, read or save request
    into an unrelated navigation action. A click on the browser plus button whose only
    stated purpose is opening a new tab is the same safe navigation action as new_tab.
    """
    clean = (text or '').strip()
    if re.fullmatch(r'(?:请|帮我|给我|然后|接着|再|在浏览器里|在网页上|\s|，|,|。|！|!)*'
                    r'(?:点击|点一下|单击)?[^，,。！？!?]{0,24}(?:加号|加号按钮|加号图标)'
                    r'[^，,。！？!?]{0,18}(?:开|打开|新建)(?:一个)?(?:新标签页|新页签|新页)'
                    r'[\s，,。！!]*', clean, re.I):
        return False
    return bool(re.search(
        r'点击|单击|双击|点开|点一下|输入|键入|搜索|搜一下|查找|查询|读取|读一下|阅读|告诉我|朗读|'
        r'按钮|控件|结果|保存|存到|备忘录|登录|发送|提交|下载|删除|跨应用',
        text or '', re.I))


def wants_report(text: str) -> bool:
    if finder_display(text) and not re.search(r'读一下|念一下|读出|念出|读给|告诉我|念给|说一下|说说|口播|朗读', text):
        return False
    return bool(_REPORT.search(text) or re.search(r'叫什么|有什么文件|有哪些文件|文件名是|列出.{0,10}文件|有几个|有几份|数一下', text))


_FILLER = re.compile(r'^(?:(?:嗯|呃|哎|那个|然后呢|我看一下啊)[，,、。\s]*)+')


def window_layout(text: str) -> tuple[str, bool] | None:
    """Whole, explicit front-window commands only. Never infer a window from an app name."""
    if non_command(text):
        return None
    m = re.fullmatch(r'(?:你)?(?:请|帮我|麻烦你|给我|先)*(?:把|将)?(?:当前的?|这个)?'
                     r'(访达|Finder)?的?窗口(?:(?:移动|移|放|挪)到(?:屏幕)?(?:的)?|靠(?=左对齐并占满左|右对齐并占满右)[左右]对齐并占满)(左半边|右半边|左半屏|右半屏|中央|中间)',
                     _clean(_FILLER.sub('', text)), re.I)
    if not m:
        return None
    return {'左': 'left', '右': 'right', '中': 'center'}[m[2][0]], bool(m[1])


CHROME = '打开 Chrome 浏览器'
BACKGROUND_CHROME = '在后台打开 Chrome 浏览器'
GOOGLE = '打开 Google 网页'
BACKGROUND_GOOGLE = '在后台打开 Google 网页'
FINDER = '打开 Finder'
BACKGROUND_FINDER = '在后台打开 Finder'
NOTES = '打开备忘录'
SAFARI = '打开 Safari'
_NAMED_BROWSERS = {'safari': 'Safari', 'saffari': 'Safari', 'firefox': 'Firefox', '火狐': 'Firefox',
                   'edge': 'Microsoft Edge', 'microsoft edge': 'Microsoft Edge', 'arc': 'Arc', 'brave': 'Brave Browser'}
_APP_TARGET = r'saff?ari|firefox|火狐|(?:microsoft\s+)?edge|arc|brave(?: browser)?|qq\s*(?:music|音乐)|飞书|feishu|lark|计算器|calculator|日历|calendar|文本编辑|textedit|预览|preview|邮件|mail|提醒事项|reminders|地图|maps|照片|photos|系统设置|system settings'
_APP_START = re.compile(r'^(?:(?:嗯|呃|那个|然后呢?|接着|再|先|请你?|你?帮我|麻烦你?|给我)[，,、。\s]*)*'
                        r'(?:打开|启动|开启|切换到|切到|open\s+)\s*(?:一下|一个)?\s*('
                        + _APP_TARGET + r')(?![a-z0-9])(?:\s*(?:浏览器|应用程序|应用|软件|app))?\s*(?:吧|啊)?\s*', re.I)


def app_name(name):
    key = ' '.join(name.casefold().split())
    if re.fullmatch('qq ?(?:music|音乐)', key):
        return 'QQMusic'
    return _NAMED_BROWSERS.get(key, _APP_ALIAS.get(key, name))


def named_browser(text):
    """A destination, never a search term or a quoted example."""
    if _UNSAFE_PREFIX.search(text):
        return None
    m = re.match(r'^(?:请你?|先|帮我|给我|你|可以|能不能|嗯|呃|那个|麻烦你?|然后|再|在?后台|[，,\s])*'
                 r'(?:打开|启动|开启|切换到|切到|在|用|使用|通过|open\s+)?\s*(?:一下|一个)?\s*'
                 r'(saff?ari|firefox|火狐|(?:microsoft\s+)?edge|arc|brave)(?![a-z0-9.])', text.strip(), re.I)
    if m and re.search(r'打开|启动|开启|切换到|切到|在|用|使用|通过|open\s+|搜|查找|访问|点击|滚动|输入|前往', text, re.I):
        return app_name(m[1])
    return None


def local_launch(text):
    if _UNSAFE_PREFIX.search(text) or _NOT_COMMAND.search(text):
        return None
    if m := _APP_START.fullmatch(text.strip().rstrip('。！!')):
        return app_name(m[1])
    return None


def web_search(text: str) -> bool:
    """Route intent only. Never infer what to type, click or navigate to from a partial."""
    t = _FILLER.sub('', text.strip())
    if _UNSAFE_PREFIX.search(t) or non_command(t):
        return False
    return bool(re.match(r'^(?:请你?|帮我|给我|麻烦你?|先|然后呢?|接着|再|在?后台|\s)*'
                         r'(?:(?:在|用|去|进入|进到|打开|访问)?\s*(?:google|谷歌|百度|必应|bing|浏览器|chrome|网页|上网)'
                         r'(?:浏览器|网页|首页|主页|网站)?\s*(?:上|里|中)?\s*(?:帮我)?\s*(?:查找|搜索|搜(?!索)(?:一下)?)|搜索|搜一下)'
                         r'(?!框|按钮|结果|栏)', t, re.I))


def polite_open(text: str) -> bool:
    # Classify the turn for audio suppression even if ASR mistranscribed the name. Never
    # use this as permission to launch the arbitrary word captured after 打开.
    return bool(re.fullmatch(r'(?:你)?(?:可以|能不能|能|可不可以)?(?:帮我|给我|麻烦你)(?:在后台)?打开(?:一下)?'
                             r'\s*(?:[a-zA-Z]{2,18}(?:\s*浏览器)?|访达|浏览器|谷歌浏览器)\s*(?:吗|么)[？?。]?',
                             _FILLER.sub('', text.strip())))


_OPEN = re.compile(
    r'^(?:(?:嗯|呃|哎|那个|然后呢?|接着|再|先|请你?|你?帮我|麻烦你?|给我|在?后台)[，,、。\s]*)*'
    r'(?:(?:打开|启动|开启|open)\s*(?:一下|一个)?\s*'
    r'(?:(?P<chrome>(?:google\s*)?(?:chrome|crome|chorme|chrom)(?:\s*浏览器)?|(?:谷歌)?浏览器)|'
    r'(?P<finder>finder|finderr|finnder|finer|findr|访达)(?:应用程序)?)'
    r'|(?:(?:打开|启动|开启|open)\s*(?:一下|一个)?\s*'
    r'(?P<notes>(?:本机的?|本地的?|电脑上的?|苹果)?(?:备忘录|notes)(?:\s*(?:app|应用程序|应用))?))'
    r'|(?:打开|访问|进入|进到|open)\s*(?:一下|一个)?\s*'
    r'(?P<google>(?:google|谷歌)\s*(?:网页|网站|首页|主页)?))'
    r'\s*(?:吧|啊|嗯+|呃+)?\s*', re.I)
_BOUNDARY = re.compile(r'(?:[，,。！!；;、]\s*|然后呢?|接着|并且?(?=进入|进到|切到|前往)|再(?=打开|帮我|找|查|搜)|(?=搜索|搜一下|查找|找一下|帮我找|进入|进到|切到|前往|[往向][上下]滚))')
_UNSAFE_PREFIX = re.compile(r'[“”"「」]|转述|念一遍|假设|说的是|举例|如果|假如|先别|不要|不用|取消|算了|等一下|改口|不是让|别开|别执行|提醒我|教我|解释|^(?:请|帮我)*(?:输入|键入|翻译)')

# Navigation labels, never paths. Only consume a complete destination, not a prefix of a filename.
FINDER_FOLDERS = {'下载': 'Downloads', '文稿': 'Documents', '桌面': 'Desktop', '图片': 'Pictures',
                  '最近使用': 'Recents', '实用工具': 'Utilities'}
_FOLDER = re.compile(r'^(?:(?:然后呢?|接着|再|呃|嗯|请你?|帮我|先)[，,、。\s]*)*'
                     r'(?:进入|进到|切到|前往|转到|打开)\s*(' + '|'.join((*FINDER_FOLDERS, *FINDER_FOLDERS.values())) +
                     r')\s*(?:目录|文件夹)?\s*', re.I)


def folder_prefix(text: str, *, final: bool) -> tuple[str, str]:
    match = _FOLDER.match(text)
    if not match or _UNSAFE_PREFIX.search(text) or non_command(text):
        return '', text
    rest = text[match.end():]
    boundary = _BOUNDARY.match(rest)
    if not boundary and (rest or not final):
        return '', text
    folder = next(zh for zh, en in FINDER_FOLDERS.items() if match[1].casefold() in (zh, en.casefold()))
    return folder, rest[boundary.end():].lstrip() if boundary else ''


def finder_folder(text: str) -> str:
    folder, rest = folder_prefix(text.strip(), final=True)
    return folder if not rest else ''


def finder_display(text: str) -> bool:
    return bool(re.search(r'展示|显示.{0,6}(?:结果|统计|清单)|做.{0,5}卡片', text) and not _UNSAFE_PREFIX.search(text))


def finder_gesture(text: str) -> bool:
    """An instruction on the Finder UI itself, requiring a live frame or an exact layout."""
    return bool(window_layout(text) or (not non_command(text) and re.search(
        r'双击|点开|点击|点一下|选中|选择|滚动|往[上下]滑|向[上下]滑|切换.{0,8}视图|展开|收起|按下|打开.{1,32}文件夹', text)))


def chrome_navigation(text: str, *, final: bool) -> tuple[list[str], str]:
    """Only the caller with an already selected, visible Chrome may dispatch these gestures."""
    if _UNSAFE_PREFIX.search(text) or _NOT_COMMAND.search(text):
        return [], text
    m = re.match(r'^(?:(?:嗯|呃|那个|请你?|帮我|先)[，,、\s]*)*(?:在|把)?(?:当前|这个)?\s*'
                 r'(?:Chrome(?:\s*浏览器)?|浏览器)\s*(?:中|里|上)?[，,、\s]*', text.strip(), re.I)
    if m:
        actions, rest = _web_navigation(text.strip()[m.end():], final)
        if actions:
            return actions, rest
    return [], text


def _web_navigation(rest, final):
    """Consume only complete native CDP gestures. Keep the user's remaining words intact."""
    actions = []
    if _NOT_COMMAND.search(rest):
        return actions, rest
    while rest:
        m = re.match(r'^(?:(?:然后呢?|接着|再|呃|嗯|请|帮我|把|网页|页面)[，,、\s]*)*'
                     r'((?:[往向]?[上下](?:滚动?|滑动?|翻)(?:一(?:点点?|下|些|屏|页|滑))?|[上下]一(?:页|屏)|'
                     r'(?:切换到|切到|切回)?[上下]一(?:个)?标签页|(?:新开|新建|打开)(?:一个)?新?标签页|'
                     r'(?:返回|回到|退回)上一页|(?:前进|后退)一页|(?:刷新|重新加载)(?:一下)?(?:当前|这个)?(?:网页|页面)))\s*', rest)
        if not m:
            break
        tail = rest[m.end():]
        boundary = _BOUNDARY.match(tail)
        if not boundary and (tail or not final):
            break
        action = to_english_loose(m[1]) or to_english(m[1])
        if not action or not action.startswith(('scroll ', 'page ', 'next tab', 'previous tab', 'new tab',
                                               'reload', 'back', 'go forward')):
            break
        actions.append(action)
        rest = tail[boundary.end():].lstrip() if boundary else ''
    return actions, rest


def opening_prefix(text: str, *, final: bool) -> tuple[list[str], str]:
    """Peel only explicit, sealed navigation; preserve the exact unparsed tail for delegation."""
    rest = text.strip()
    actions = []
    if final and polite_open(rest):
        # Weak ASR app aliases stay deferred in a yes/no question. A phrase such
        # as “可以帮我打开 finer 吗” is ambiguous, while a clear imperative
        # partial such as “帮我打开 finer” remains eligible for alias matching.
        if re.search(r'(?:打开|启动|开启)\s*(?:finer|findr|finnder)\s*(?:吗|么)[？?。]?$', rest, re.I):
            return [], rest
        rest = re.sub(r'^(?:你)?(?:可以|能不能|能|可不可以)?', '', _FILLER.sub('', rest))
        rest = re.sub(r'(?:吗|么)[？?。]?$', '', rest)
    if _UNSAFE_PREFIX.search(rest):
        return [], rest
    if app := _APP_START.match(rest):
        tail = rest[app.end():]
        boundary = _BOUNDARY.match(tail)
        if not tail or boundary:
            after = tail[boundary.end():].lstrip() if boundary else ''
            if not _NOT_COMMAND.search(rest) and not re.match(r'(吗|怎么|如何|为什么|是不是|的意思)', after):
                name = app_name(app[1])
                return [CHROME if name == 'Chrome' else '打开 ' + name], after
        return [], text
    while m := _OPEN.match(rest):
        tail = rest[m.end():]
        boundary = _BOUNDARY.match(tail)
        if tail and not boundary:
            break
        if not boundary and not final and m.lastgroup not in ('chrome', 'finder', 'google', 'notes'):
            break
        # A bare “浏览器” is ambiguous in a partial transcript. Wait for EOS so a
        # later word can identify the requested app, while explicit Chrome/谷歌浏览器
        # remains immediately actionable.
        if not final and m.lastgroup == 'chrome' and (m.group('chrome') or '').strip().casefold() in ('浏览器',):
            return [], text
        after = tail[boundary.end():].lstrip() if boundary else ''
        if re.match(r'^(?:吗|能不能|可以吗|怎么|如何|为什么|会不会|的意思|这个说法|是不是|这句话)', after):
            break
        finder = BACKGROUND_FINDER if '后台' in m[0] else FINDER
        chrome = BACKGROUND_CHROME if '后台' in m[0] else CHROME
        google = BACKGROUND_GOOGLE if '后台' in m[0] else GOOGLE
        actions.append({'chrome': chrome, 'google': google, 'finder': finder, 'notes': NOTES}[m.lastgroup])
        rest = after
        if actions[-1] in (FINDER, BACKGROUND_FINDER):
            if actions[-1] == FINDER:
                folder, rest = folder_prefix(rest, final=final)
                if folder:
                    actions.append('进入' + folder + '目录')
            break
    if actions and actions[-1] in (CHROME, GOOGLE):
        more, rest = _web_navigation(rest, final)
        actions.extend(more)
    return actions, rest


def single_open(text: str) -> str | None:
    actions, rest = opening_prefix(text, final=True)
    return actions[0] if len(actions) == 1 and not rest else None


def split_web_finder(text: str) -> tuple[str, str] | None:
    """Only split an explicit second instruction. Never infer one from a web page or a search term."""
    if _UNSAFE_PREFIX.search(text) or not re.search(r'浏览器|网页|chrome|google|谷歌|https?://', text, re.I):
        return None
    m = re.search(r'(?:[。；;，,？！]|然后|接着)\s*(?:然后|接着)?\s*(?:再|请|帮我|给我|另外|还要|你)*\s*'
                  r'(?P<local>(?:打开|启动|在|去|用)\s*(?:访达|finder)(?![a-z]).*)$', text, re.I)
    if not m or not re.search(r'浏览器|网页|chrome|google|谷歌|https?://', text[:m.start()], re.I):
        return None
    return text[:m.start()].strip(), m['local']


def early_commands(text: str, *, final: bool, complete: bool = False) -> list[str]:
    """Cumulative ASR snapshots. Only complete, low-risk navigation clauses; no free-form payloads."""
    opens, rest = opening_prefix(text, final=final)
    if opens:
        if (opens[0] == FINDER and rest and window_layout(rest)
                and (final or rest.endswith(('。', '！', '!')))):
            return [*opens, rest]
        # Once the full app name is present, a clear open request is safe to dispatch
        # from a partial transcript. Waiting for EOS here made the first visible action
        # trail the user's speech by the entire remaining clause. `opening_prefix` has
        # already rejected unfinished names and questions, and `consumed` prevents replay
        # when a later cumulative ASR snapshot contains the same prefix.
        return [] if complete and rest else opens
    if _NOT_COMMAND.search(text) or re.search(r'[“”"「」]|输入|转述|念一遍|假设|说的是', text):
        return []
    # ASR may concatenate adjacent verbs without punctuation. Only split at a new direction + verb.
    text = re.sub(r'(?<=滚动)(?=[往向][上下](?:滚|滑))', '，', text)
    parts = re.split(r'[，,。！!；;、]|然后呢?|接着|再(?=往|向|打开|上|下)', text)
    out = []
    for i, part in enumerate(parts):
        part = _FILLER.sub('', part.strip())
        if window_layout(part):
            if i != len(parts)-1 or final:
                out.append(part)
            continue
        t = re.sub(r'^(?:先|再|请你?|你?帮我|还是|麻烦你?|给我|把|将|当前的?|这个|页面|网页|屏幕|窗口|浏览器|\s)+', '', part).removesuffix('吧')
        if not t:
            continue
        if not re.fullmatch(r'(?:[往向]?[上下](?:滚动?|滑动?|翻)(?:一(?:点点?|下|些|屏|页|滑))?|[上下]一(?:页|屏)|(?:切换到|切到|切回)?[上下]一(?:个)?标签页|(?:新开|新建|打开新|打开一个新)(?:一个)?标签页|放大(?:一点)?|缩小(?:一点)?)', t):
            if complete:
                return []
            break
        # Without a break "往下滚…" may still acquire a distance or an object.
        if i == len(parts)-1 and not final:
            break
        en = to_english_loose(t) or to_english(t)
        if not en or not en.startswith(('scroll ', 'page ', 'zoom ', 'next tab', 'previous tab', 'new tab')):
            if complete:
                return []
            break
        out.append(en)
    return out


# These strings are shared by the voice front and scheduler. No free-form key,
# coordinate, script, URL or tool name is accepted on the compact wire.
SAVE_NOTES = '保存到备忘录'
_ATOMS = {'@开 chrome': CHROME, '@开 google': GOOGLE, '@开 finder': FINDER, '@开 safari': SAFARI,
          '@开 访达': FINDER, '@开 备忘录': NOTES, '@存 备忘录': SAVE_NOTES,
          '@下': '向下滚动', '@上': '向上滚动', '@返回': '返回上一页', '@刷新': '刷新页面',
          '@新页': '新建标签页', '@上一页': '上一页', '@下一页': '下一页', '@下个标签': '下一个标签页'}
_BAD_ARG = re.compile(r'然后|接着|并|再(?:点|搜|打开|输入|发送|保存|删除)|按下|执行|输入|启动|打开|'
                      r'验证码|密码|口令|密钥|身份证|银行卡|令牌|手机号|token|password|secret|\d{7}|别搜|不搜', re.I)


def safe_argument(s: str) -> bool:
    return bool(re.fullmatch(r'[\w +.-]{1,48}', s) and s.strip(' .-+') and not _UNSAFE_PREFIX.search(s)
                and not _BAD_ARG.search(s) and not re.search(r'\.[a-z]{2,}\b', s, re.I))


def atomic(text: str) -> str | None:
    """None = ordinary task, empty string = invalid short code (never delegate it)."""
    t = text.strip()
    if not t.startswith('@'):
        return None
    if t.casefold() in _ATOMS:
        return _ATOMS[t.casefold()]
    m = re.fullmatch(r'@([搜点筛]) (.+)', t)
    if not m or not safe_argument(m[2]) or (m[1] == '搜' and not search_query('搜索' + m[2])):
        return ''
    return {'搜': '搜索', '点': '点击', '筛': '筛选结果 '}[m[1]] + m[2].strip()


_QUERY = re.compile(r'^(?:(?:然后呢?|接着|请你?|帮我|再|先|嗯|呃|给我)[，,\s]*)*'
                    r'(?:(?:在|用|去)?\s*(?:Google|谷歌)(?:网页)?\s*(?:上|里)?\s*)?'
                    r'搜(?:索)?+(?:一下|一搜)?+\s*+(?!框|按钮|结果|栏)(.+)$', re.I)


def search_query(text: str) -> str:
    m = _QUERY.fullmatch(text.strip().rstrip('。，！!'))
    return m[1].strip() if m and safe_argument(m[1]) else ''


def sealed_search(text: str, *, visible=False) -> str:
    """Only a lexical continuation seals a spoken query. ASR punctuation alone never does."""
    if _UNSAFE_PREFIX.search(text) or re.search(r'后台|别搜|不搜|怎么搜|改成|改为|等会|不对|等等|不要|先不', text):
        return ''
    prefix, rest = opening_prefix(text, final=False)
    if prefix and (prefix[-1] != GOOGLE or any(x not in (CHROME, GOOGLE) for x in prefix)):
        return ''
    if not prefix and not visible and not re.match(r'^(?:帮我|请)?(?:在|用)?\s*(?:Google|谷歌)', rest, re.I):
        return ''
    rest = re.sub(r'^然后呢?', '', rest)
    boundary = re.search(
        r'然后|接着|最后(?=\s*(?:再\s*)?(?:保存|存|筛选|找|查|读|告诉))|'
        r'再(?=帮我|找|查|打开)|并且?(?=保存|存|筛选|找|查|读|告诉)|'
        r'[，,](?=\s*(?:保存|存|筛选|找|查|读|告诉))', rest)
    return search_query(rest[:boundary.start()]) if boundary else ''


_NOTE_DEST = r'(?:电脑上?的?|本机的?|本地的?|mac上?的?)?(?:苹果)?(?:备忘录|Notes)\s*(?:app|应用)?(?:里面|里|中)?'
_NOTE_END = re.compile(r'(?:[，,；;。]\s*)?(?:然后|接着|最后|再|并且|并|也|帮我|请|把它|将它|把结果|将结果|把它们|可以|嗯|呃|让我想想|\s)*'
                       r'(?:保存|存|放|写|记)(?:一下)?(?:到|入|进|在)\s*' + _NOTE_DEST + r'(?:吗)?[？?。！!]*$', re.I)


def notes_request(text: str) -> tuple[str, bool]:
    """Peel an explicit local destination, not a search term or quoted instruction."""
    if _UNSAFE_PREFIX.search(text) or re.search(r'icloud|网页版|网站|别存|不存|不要|怎么|如何|能否|不保存|不写|不放', text, re.I):
        return text, False
    text = text.strip()
    m = _NOTE_END.search(text)
    if m:
        head = text[:m.start()].strip()
        if not head or re.match(r'[，,；;。]|^(?:然后|接着|再|并|也)', m[0].lstrip()):
            return head, True
    return text, False


def split_native(text: str):
    """At an explicit instruction boundary, a new app takes precedence over the old tab."""
    if _UNSAFE_PREFIX.search(text) or re.search(r'不想|别|禁止|如何|怎么|输入|键入|转述|写下|念出', text):
        return None
    for m in re.finditer(r'(?:[，,；;。]\s*|然后|接着|再(?=打开))', text):
        head, tail = text[:m.start()].strip(), text[m.end():].strip()
        if head and explicit_native(tail) and (web_search(head) or opening_prefix(head, final=True)[0]):
            return head, tail
    return None


def local_notes(text: str) -> bool:
    return bool(re.fullmatch(r'(?:帮我|请|给我|然后|再)*(?:打开|启动|切换到|切到)\s*' + _NOTE_DEST + r'[。！!]*',
                             text.strip(), re.I))


def explicit_native(text: str) -> bool:
    return bool(local_notes(text) or re.match(r'^(?:帮我|请|给我|然后|再)*(?:打开|启动|切换到|切到|在|用)\s*'
                r'(?:本地的?|电脑的?)?(?:备忘录|Notes|日历|计算器|文本编辑|预览|邮件|提醒事项|QQ音乐|'
                r'Calendar|Calculator|TextEdit|Mail)(?:\s*(?:app|应用))?(?:[里中上，,。\s]|$)', text, re.I))
