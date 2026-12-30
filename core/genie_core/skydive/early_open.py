"""A conservative first-clause fallback for LivePilot. Never interpret a free-form target."""
from __future__ import annotations

import re

from . import zh

# A transition seals only the app name. Do not guess a destination or execute
# the rest of the ASR text. Punctuation alone is common on clipped audio.
_JOIN = r'(?:然后呢?|接着|并且|接下来|之后)'
_GAP = r'[，,、。；;！!…\s]'
_FILL = rf'(?:{_GAP}|帮我|给我|请|先|嗯|呃|额)*+'
_ACTION = r'进入|进到|前往|切到|点击|点一下|输入|搜索|查找|找一下|打开|新建|查看|按下|滚动'
# Require a real sequence marker for less distinctive verbs. In particular,
# “打开预览看看.pdf” must not be interpreted as a request to launch Preview.
_NEXT = re.compile(rf'{_FILL}(?:(?:再|并){_FILL})?(?={_ACTION})')
_TRANSITION = re.compile(rf'{_FILL}(?:{_JOIN}{_FILL}(?:再{_FILL})?|再{_FILL})'
                         rf'(?={_ACTION}|看看|计算(?!器)|把|将|给|在|用|到|去|向|往|移|拖|调整|切换|浏览|读|列出|总结|统计|播放|写|保存|算(?!了))')
_CLIPPED = re.compile(rf'{_GAP}*{_JOIN}(?:{_GAP}|嗯|呃|额)*$')
_OPEN = re.compile(r'^(?:(?:嗯|呃|哎|那个|然后呢?|先|请你?|你?帮我|麻烦你?|给我)[，,、。\s]*)*'
                   r'(?:打开|启动|开启|open\s+)\s*(?:一下|一个)?\s*', re.I)
_UNSAFE = re.compile(r'后台|不对|算了|等一下|停下|停一下|停止|取消|暂停|换成|改成|改为|改口|先等|不是让|举例|转述|说的是|'
                     r'假设|比如|是不是|这句话|什么意思|指令|[“”"「」‘’？?]')
_LEADING_ACTION = re.compile(r'^(?:(?:请你?|帮我|给我|麻烦你?|先|嗯|呃|额)[，,、。\s]*)*'
                             r'(?:点击|点一下|双击|选中|切换|滚动|向[上下]|往[上下]|把|将|移动|拖动|调整|关闭|新建|进入)')


def first_operation(text: str) -> tuple[str, bool]:
    """For timing hints only. Neither the text nor its target goes to the queue or O5."""
    text = text.strip().rstrip('。！!')
    if not _LEADING_ACTION.match(text) or zh.non_command(text) or _UNSAFE.search(text):
        return '', False
    parts = re.split(_JOIN, text, maxsplit=1)
    head = parts[0].rstrip('，,、。；;！!… ')
    if not zh.is_operation(head) or zh.visual_question(head):
        return '', False
    tail = re.sub(rf'^{_FILL}(?:再{_FILL})?', '', parts[1]) if len(parts) == 2 else ''
    return re.sub(r'\s+', '', head).casefold(), bool(tail)


def split_open(text: str, *, probe: bool = False) -> tuple[str, str]:
    """Return an allowlisted app and the untouched rest, or no match at all."""
    text = text.strip().rstrip('。！!')
    if not (start := _OPEN.match(text)) or zh.non_command(text) or _UNSAFE.search(text):
        return '', text
    # A clipped “then, um…” can corroborate an app name, but is neither
    # the start of a second step nor a standalone command for offline execution.
    if probe:
        text = _CLIPPED.sub('', text)
    # Use the existing app vocabulary, never match a filename, URL or app-name prefix.
    for end in range(start.end() + 1, min(len(text), start.end() + 32) + 1):
        boundary = _NEXT.match(text, end) or _TRANSITION.match(text, end)
        if end != len(text) and not boundary:
            continue
        name = text[start.end():end].strip()
        if not re.fullmatch(r'[\w ]+', name):
            continue
        rest = text[boundary.end():] if boundary else ''
        name = re.sub(r'(?:\s*(?:应用程序|应用|软件)|\s+app)$', '', name, flags=re.I)
        if not name or name == '浏览器':
            continue
        # Weak phonetic aliases need a corroborating navigation clause.
        if re.fullmatch('finer|findr|finnder|访答', name, re.I):
            if not re.match(r'(?:进入|进到|前往).+(?:目录|文件夹)', rest):
                continue
            name = 'Finder'
        single = zh.single_open('打开 ' + name)
        if not single or single in (zh.GOOGLE, zh.BACKGROUND_GOOGLE):
            continue
        app = {zh.FINDER: 'Finder', zh.CHROME: 'Google Chrome', zh.NOTES: 'Notes'}.get(single) or zh.local_launch(single)
        if app and not re.search(r'(?:然后|接着|点击|搜索|进入|查找|打开|启动|输入)', name):
            return app, rest
    return '', text
