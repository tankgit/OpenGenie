"""Skydive fast lane for Genie: instant commands and streamed line commands on Genie's existing Hands.

Two tiers, both from freefall's design (MIT; the pure-Python grammar is vendored in `_freefall/`):

1. instant — a local grammar that needs no model: `scroll down`, `next tab`, `zoom in`, `press cmd+t`,
   `type ...`, `click`, `open Safari`, `again` … (plus Chinese aliases in zh.py). Planned into line commands,
   run through the gate and checked against the target state. No planner network call.
2. planner (optional, off unless enabled) — a model sees a screenshot of the display under the pointer, the
   front window's accessibility table and the latest turn's result; it streams one command per line and each
   line runs as soon as its newline arrives (LineParser). After a turn it gets a fresh screenshot and
   continues until `done`, a stop state, or the turn limit (docs/12).

Anything that is not handled here returns handled=False, and the caller (Conductor) continues to the O5 front
/ Brain exactly as before. Commands that need confirmation are never executed by the lane: it stops and
leaves the decision to the Brain's ask_user / L2 flow.

Cancellation: `cancel()` bumps a generation counter; a run whose generation is no longer current stops at the
next chunk or line. The Conductor calls it on user.cancel / cancel words / hands.interrupted.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

from ._freefall import instant
from ._freefall.commands import VERBS, VERB_ALIASES, Command, LineParser, Rejected, parse_line
from . import metrics, zh, verify
from .executor import Executor, FrameInfo, Step, frame_from_status
from .planner import AxTable, ax_prompt_lines, parse_ax_table, shot_frame
from .fast import fast_mode_on

log = logging.getLogger('genie.skydive')

# Scoped to a single coroutine and its observation/stream workers, never shared across requests.
_finder_target = ContextVar('skydive_finder_target', default=None)


class LLMStream(Protocol):
    async def stream_text(self, system: str, messages: list[dict], on_delta: Callable[[str], Any]) -> str: ...


def _cmd_kind(cmd: Any) -> str:
    """Coarse action class used by the safe-batch rules (docs/12)."""
    v = getattr(cmd, "verb", "")
    if v in ("say", "done", "wait", "move", "scroll", "open", "drag"):
        return v
    if v in ("type", "el_type"):
        return "typing"
    if v == "press":
        return "keys"
    if v in ("click", "double", "el_press", "el_focus"):
        return "click"
    return "other"


def batch_violation(prev: list, cmd: Any) -> str | None:
    """Deterministic safe-batch rule: why `cmd` may NOT run right after the actions in `prev` without a fresh look.

    None = it may: it is independent of any UI change the earlier lines could cause. This is deliberately
    conservative — a wrong "cut" only costs one screenshot, a wrong "allow" clicks the wrong thing. The safe
    patterns it allows are: a click / press #N / focus #N followed only by typing or keys; shortcuts followed by
    more shortcuts or typing (press cmd+l -> type -> press return); repeated scrolls; moves anywhere; and any
    first action of a turn. Everything else is a boundary: the turn ends, the screen is looked at, then the next
    action is decided from the new screenshot.
    """
    k = _cmd_kind(cmd)
    if k in ("say", "done", "move"):
        return None
    last = None
    for p in prev:
        pk = _cmd_kind(p)
        if pk in ("say", "move"):
            continue
        last = pk
    if last is None:
        return None
    if k == "wait":
        return None  # a local pause; whatever follows it is a boundary
    if last in ("open", "wait", "drag", "other"):
        return f"the line before it ({last}) changes the screen or waits for a state"
    if last == "scroll":
        if k == "scroll":
            return None
        return "scrolling changes what is on screen"
    if last == "typing":
        if k in ("typing", "keys"):
            return None
        return "after typing, only keys or more text can follow without looking"
    if last == "keys":
        if k in ("keys", "typing"):
            return None
        return "a shortcut can change the window; look before clicking or scrolling"
    if last == "click":
        if k in ("typing", "keys"):
            return None
        return "a click can change the screen; look before the next click or scroll"
    return "uncertain"


_GLUED_WORD = re.compile(r"[A-Za-z_]+")
_GLUED_WORDS = frozenset(set(VERBS) | set(VERB_ALIASES) | {"batch", "end"})


def split_glued_line(line: str, *, width: int | None, height: int | None, elements: Any = None,
                     limit: int = 6) -> list[str] | None:
    """Recover commands the model glued on one line without a newline (docs/12 §14.10).

    Real streams sometimes produce `click 372 157click 372 157` or `scroll 640 300 0 -765scroll 640 300 0 -765`.
    Parsed as one line they are Rejected and the turn would look empty; here we cut the line where the text
    before is a valid Command and the rest splits the same way. Returns the part strings, or None when the line
    is not a clean sequence of valid commands (it is then left untouched).
    """
    s = line.strip()
    if not s:
        return None

    def parse(text: str) -> Any:
        return parse_line(text, width=width, height=height, index=0, elements=elements)

    def walk(text: str, depth: int) -> list[str] | None:
        if isinstance(parse(text), Command):
            return [text]
        if depth <= 0:
            return None
        i, n, quote = 1, len(text), False
        while i < n:
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    quote = False
                i += 1
                continue
            if ch == '"':
                quote = True
                i += 1
                continue
            prev = text[i - 1]
            if prev.isalpha() or prev == "_":
                i += 1
                continue
            m = _GLUED_WORD.match(text, i)
            if m and m.group(0).lower() in _GLUED_WORDS:
                head, tail = text[:i].strip(), text[i:].strip()
                if isinstance(parse(head), Command):
                    rest = walk(tail, depth - 1)
                    if rest is not None:
                        return [head] + rest
            i += 1
        return None

    parts = walk(s, limit - 1)
    if parts is None or len(parts) < 2:
        return None
    return parts


@dataclass
class Outcome:
    handled: bool
    status: str = "unhandled"  # unhandled | done | partial | needs_confirmation | denied | failed | cancelled | paused
    say: str = ""
    lines: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


def _has_image(content: Any) -> list[dict]:
    return [b for b in content if isinstance(b, dict) and b.get("type") == "image"] if isinstance(content, list) else []


def _strip_images(messages: list[dict]) -> None:
    """Older turns keep their text but drop their screenshots: one fresh screenshot is enough per turn."""
    for m in messages[:-1]:
        c = m.get("content")
        if isinstance(c, list) and _has_image(c):
            m["content"] = [b for b in c if not (isinstance(b, dict) and b.get("type") == "image")]


class FastLane:
    """Instant commands (always) + multi-turn streamed planner (only when `planner` and an `llm` are given)."""

    def __init__(
        self,
        bridge,
        *,
        dry_run: bool = False,
        platform: str = "macos",
        llm: LLMStream | None = None,
        planner: bool = False,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        scroll_scale: float = 1.0,
        settle_ms: int = 0,
        click_lead_ms: int | None = None,
        batch_gap_ms: int = 0,
        planner_turns: int = 5,
        planner_max_dim: int = 1280,
        planner_ax: bool = True,
        record_metrics: bool = True,
        native: bool = False,
        browser=None,
        foreground_cua: bool = False,
    ):
        self.bridge = bridge
        self.dry_run = dry_run
        self.platform = platform
        self.llm = llm
        self.planner = planner
        self.sleep = sleep
        # Scroll amount multiplier (1.0 = freefall's 3-notch default, ~360 px), an optional pause after each
        # act.* call so the screen can settle before the next line, and Hands' click preview lead (lead_ms).
        self.scroll_scale = scroll_scale
        self.settle_ms = settle_ms
        self.click_lead_ms = click_lead_ms
        # A small local gap lets a stable keyboard batch reach the app in order
        # without paying for a screenshot/model turn between every key.
        self.batch_gap_ms = max(0, min(int(batch_gap_ms), 500))
        # Planner: turns = model rounds per request; max_dim = screenshot long edge; ax = send the AX table.
        self.planner_turns = max(1, int(planner_turns))
        self.planner_max_dim = int(planner_max_dim)
        self.planner_ax = planner_ax
        self.record_metrics = record_metrics
        self._last_scroll: tuple[float, int, int] | None = None
        self._lines: list[str] = []
        self.native = native
        self.browser = browser
        # Production uses one native CUA path for every visible app, including
        # browser windows. Tests can leave this off to exercise the isolated
        # backend browser adapter independently.
        self.foreground_cua = bool(foreground_cua)
        self._use_display = fast_mode_on()
        self._native_selected = False
        self.progress = None  # owned only while Conductor holds the voice lane lock
        self.background = False
        self._gen = 0
        self._active_gen = 0
        self._recent: list[str] = []
        self._prewarm_sig: str | None = None
        self._prewarm_task: asyncio.Task | None = None
        self._prewarm_look: dict | None = None
        self._prewarm_at = 0.0
        self.livepilot_engine = None

    @staticmethod
    def _batch_fast_safe(cmds: list[Command]) -> bool:
        """Allow the low-gap path only for stable keyboard/input sequences."""
        if not cmds:
            return False
        kinds = [_cmd_kind(c) for c in cmds]
        if any(k not in ('keys', 'typing') for k in kinds):
            return False
        # A text input can be followed by keys, but a shortcut that may open a
        # new surface still needs the normal per-action observation.
        for cmd in cmds:
            if getattr(cmd, 'verb', '') == 'press':
                keys = [str(k).lower() for k in cmd.args.get('keys', [])]
                if any(k in {'cmd', 'control', 'option', 'fn'} for k in keys):
                    return False
        return True

    # ------------------------------------------------------------------ control
    @property
    def busy(self) -> bool:
        return self._active_gen == self._gen and self._active_gen != 0

    def enable_livepilot(self, cfg) -> None:
        """Use the LivePilot-derived observation/action loop for non-instant CUA tasks."""
        from .livepilot_engine import LivePilotEngine
        if self.livepilot_engine is None:
            self.livepilot_engine = LivePilotEngine(self, cfg)
        self.foreground_cua = True
        log.info("skydive planner engine=livepilot")

    def livepilot_active(self) -> bool:
        """The LivePilot engine has no fast lane. When it is selected, every operation is a planner task."""
        return self.livepilot_engine is not None

    def cancel(self) -> None:
        """Stop the running planner (if any) at its next chunk or line; instant runs are a few ms."""
        self._gen += 1
        if self.livepilot_engine is not None:
            self.livepilot_engine.cancel()
        self._prewarm_look = None
        self._prewarm_at = 0.0
        if self.browser and callable(getattr(self.browser, 'cancel', None)):
            self.browser.cancel()

    @staticmethod
    def hidden_web(text):
        return bool(re.match(r'^(?:请|帮我|给我|在|用|打开|让|Genie|精灵|\s)*(?:后台|不切前台|不要显示)', text, re.I))

    def web_target(self, text=''):
        """Resolve once per task. Only an explicit window launch opts into the visible profile."""
        if not self.browser or not self._use_display or self.hidden_web(text):
            return self.browser
        return getattr(self.browser, 'display', None)

    @property
    def visible_chrome(self) -> bool:
        return bool(self.native and self.browser and not self._native_selected and self._use_display and getattr(self.browser, 'display', None))

    @property
    def owned_tab_selected(self) -> bool:
        # Only the optional isolated adapter can bind navigation to an existing tab.
        # LivePilot observes the frontmost app directly and never takes this route.
        if self.foreground_cua or not self.browser or self._native_selected:
            return False
        return bool(getattr(self.web_target(), 'current', None))

    def select_native(self):
        self._native_selected = True

    async def web(self, action, *, target=None, **params):
        if self.dry_run or not self.browser:
            raise ValueError('后台浏览器未启用。')
        status = await self.bridge.call('sys.status')
        if status.get('hands') is not True:
            raise ValueError('操作权限已关闭。')
        if status.get('locked'):
            raise ValueError('屏幕已锁定。')
        return await (target or self.browser).call(action.removeprefix('browser.'), **params)

    # ------------------------------------------------------------------ bridge helpers
    async def frame(self) -> FrameInfo:
        status = await self.bridge.call("sys.status")
        return frame_from_status(status or {})

    async def front_app(self) -> str | None:
        try:
            r = await self.bridge.call("see.frontmost")
        except Exception:  # noqa: BLE001 — unknown app just disables browser-only instant commands
            return None
        if isinstance(r, dict):
            app = r.get("app")
            if isinstance(app, str) and app:
                return app
        return None

    # ------------------------------------------------------------------ entry point
    def looks_instant(self, text: str, *, loose: bool = True) -> bool:
        """Cheap sync check (no bridge): does `text` look like a single instant action? Used by the voice front to
        decide whether the O5 preamble for this delegate_task can be muted."""
        try:
            t = (text or "").strip()
            if not t or zh.non_command(t):
                return False
            if self.native and (zh.window_layout(t) or zh.single_open(t) or zh.finder_folder(t)):
                return True
            if instant.match(t, platform=self.platform, app='Safari') is not None:
                return True
            if zh.to_english(t):
                return True
            return bool(loose and zh.to_english_loose(t))
        except Exception:  # noqa: BLE001 — a peek must never break anything
            return False

    def browser_task(self, text):
        # The owned browser is a backend only for explicit background requests.
        # Foreground browser windows are ordinary desktop surfaces and must use
        # the same screenshot/AX/Hands CUA path as Finder and other apps.
        return bool(self.browser and self._web_route(text.strip()))

    def _web_route(self, text):
        from ._freefall.open_links import instant_link
        if self.foreground_cua and not self.hidden_web(text) and self.native:
            return None
        if zh.named_browser(text) or zh.local_launch(text):
            return None
        opening = zh.single_open(text)
        if opening in (zh.CHROME, zh.BACKGROUND_CHROME):
            if opening == zh.CHROME and self._native_selected and self._use_display and not self.web_target():
                return None
            return 'tab', {'tab': 'new'}
        if opening in (zh.GOOGLE, zh.BACKGROUND_GOOGLE):
            return 'open', {'url': 'https://www.google.com/'}
        if zh.visual_question(text) or zh.explicit_native(text) or zh.notes_request(text)[1]:
            return None
        if opening in (zh.FINDER, zh.BACKGROUND_FINDER) or zh.finder_folder(text) or zh.window_layout(text) or (re.search(r'访达|(?<![a-z])Finder(?![a-z])', text, re.I) and not re.search('网页|浏览器|https?://', text)):
            return None
        if zh.web_search(text):
            return 'brain', {}
        url = re.fullmatch(r'(?:请|帮我|请帮我)?(?:在后台|后台)?(?:打开|访问|open)\s*([^\s，。；]+)[。！]?', text, re.I)
        if url and not re.search('然后|接着|再点|并|之后', url[1]) and (link := instant_link(url[1])) and link.startswith(('https://', 'http://')):
            return 'open', {'url': link}
        # No opening an installed browser or sending its shortcut to whichever app happens to be frontmost.
        if not zh.non_command(text):
            en = zh.to_english_loose(text) or zh.to_english(text) or text
            if re.fullmatch(r'open (?:(?:Google )?Chrome|浏览器|谷歌浏览器)(?:浏览器)?', en, re.I):
                return 'tab', {'tab': 'new'}
            if en.lower() == 'new tab':
                return 'tab', {'tab': 'new'}
        target = self.web_target(text)
        named = re.match(r'^(?:帮我|请|在|把|当前|这个|\s)*(?:Chrome|浏览器)(?:中|里|上|\s|，|,)', text, re.I)
        current = bool(target is not None and
                       (getattr(target, 'current', None) or target is not self.browser) and
                       (not self._native_selected or named))
        if re.search(r'(?:进入|打开|访问|去).{1,25}(?:主页|首页)|(?:进入|打开|访问)小红书', text):
            return None if zh.non_command(text) else ('brain', {})
        if re.search(r'https?://|上网|网页|网站|网址|(?:在|用|去|进到|进入)\s*(?:浏览器|百度|谷歌|Google|Bing|Chrome)|'
                     r'(?:打开|访问|搜索)(?:百度|谷歌|必应|淘宝|京东|知乎)|\b(?:website|web page|browse the web)\b', text, re.I):
            if not current or zh.non_command(text):
                return 'brain', {}
        if zh.non_command(text):
            return None
        explicit = re.match(r'^(?:在)?(?:Genie|精灵)?后台(?:浏览器|Chrome|网页|页面)?[里中，, ]*', text, re.I)
        if current and re.match(r'^(?:帮我|请)?(?:打开|启动|切到|切换到|open)\s*(?:访达|备忘录|终端|日历|计算器|系统设置|提醒事项|文本编辑|预览|邮件|Finder|Notes|Terminal|Calculator|Calendar|System Settings|TextEdit|Mail)$', text, re.I):
            return None
        if explicit or (current and not re.search(r'Safari|桌面', text, re.I)
                        and ('鼠标' not in text or (target is not self.browser and re.search(r'点击|点一下|单击|滚动|滑动', text)))
                        and (target is not self.browser or not re.search(r'前台|当前窗口', text))):
            cmd = text[explicit.end():] if explicit else text
            cmd = re.sub(r'^(?:请|帮我)?(?:在|把)?(?:当前|这个)?\s*(?:Chrome|浏览器)\s*(?:中|里|上)?[，, ]*', '', cmd, flags=re.I)
            en = zh.to_english_loose(cmd) or zh.to_english(cmd) or cmd
            intent = instant.match(en, platform=self.platform, app='Chrome')
            if intent and intent.kind == 'scroll':
                return 'scroll', {'dy': intent.dy or round(intent.pages * 680)}
            tabs = {('cmd','t'):'new', ('control','tab'):'next', ('control','shift','tab'):'previous'}
            if intent and intent.keys in tabs:
                return 'tab', {'tab': tabs[intent.keys]}
            navigation = {('cmd', 'r'): 'reload', ('cmd', '['): 'back', ('cmd', ']'): 'forward'}
            if intent and intent.keys in navigation:
                return navigation[intent.keys], {}
            if re.fullmatch(r'(?:读一下|读取|念一下)(?:这个|当前)?(?:页面|网页)(?:内容)?', cmd):
                return 'read', {}
            if explicit or intent or zh.is_operation(text) or re.search(r'网页|页面|链接|按钮|输入框|标签页|点击|点一下|滚动|浏览器|输入|按键|选项|搜索|搜一下|下拉|^(?:请|帮我)?点|标签|表单|\b(?:page|website|button|link|tab)\b', text, re.I):
                return 'brain', {}
        if re.search(r'https?://|(?:打开|open |访问).*[.][a-z]{2,}|(?:网页|网站|网址|浏览器).*(?:打开|搜索|查找|访问)|(?:打开|访问|搜索).*(?:网站|网页|网址)', text, re.I):
            return 'brain', {}
        return None

    async def try_text(self, text: str, *, app: str | None = None, frame: FrameInfo | None = None,
                       loose: bool = False, instant_only: bool = False, finder_window=None) -> Outcome:
        text = (text or "").strip()
        # An explicit read-only lookup ("查找目录中是否有…") is not a
        # hypothetical. Keep other non-command and negative guards intact.
        check = text
        if self.livepilot_engine is not None and re.match(r'^(?:查找|检查|查看|确认|找一下).{0,60}是否有', text):
            check = text.replace('是否有', '有没有', 1)
        if not text or zh.visual_question(text) or (loose and zh.non_command(check) and not re.match(r'^(?:type |输入|键入|打开 https?://|open https?://)', text, re.I)):
            return Outcome(False)
        self._gen += 1
        my_gen = self._gen
        self._active_gen = my_gen
        t0 = time.perf_counter()
        status: dict | None = None
        front: dict | None = None
        pin = _finder_target.set(finder_window)
        try:
            if self.livepilot_engine is not None:
                # The LivePilot backend has no fast lane: no local launch, browser route,
                # Finder shortcut, window layout or instant matcher. Every operation goes
                # through the observe → act → reobserve loop.
                if self.progress:
                    self.progress.stage("正在观察当前界面")
                out = await self.livepilot_engine.run(text)
                out.meta["tier"] = "livepilot"
                self._record(text, app, out, t0, turns=out.meta.get("turns", 0))
                return out
            opening = zh.single_open(text)
            local = zh.local_launch(opening or text)
            if (self.foreground_cua and self.native and not finder_window
                    and opening == zh.CHROME):
                local = 'Google Chrome'
            if self.native and not finder_window and local:
                from ..tools import ToolError
                from .native import launch
                self.background = False
                if self.progress:
                    self.progress.stage('打开 ' + local)
                if self.dry_run:
                    return Outcome(True, 'dry_run')
                try:
                    receipt = await launch(self.bridge, local, lambda: self._gen != my_gen)
                except ToolError as exc:
                    return Outcome(True, 'failed', exc.message)
                self.select_native()
                ms = (time.perf_counter() - t0)*1000
                step = Step('open app', 'open', 'done', call=('act.open', {'app': local}), verified=True,
                            done_ms=ms, ms=ms, dispatch_ms=0.)
                out = Outcome(True, 'done', steps=[step], meta={'tier':'instant', 'app_window': receipt})
                self._record('open app', local, out, t0, turns=0)
                return out
            if self.native and zh.named_browser(text) and self.hidden_web(text):
                return Outcome(False)  # Backend browser requests stay isolated from the desktop.
            if self.browser and not finder_window:
                route = self._web_route(text)
                if route is not None:
                    self.background = True
                    action, params = route
                    if action == 'brain':
                        return Outcome(False, meta={'why': 'browser tool'})
                    from .browser import BrowserError, SiteChallenge, wait_for_user
                    target = self.web_target(text)
                    show = self.native and (
                        zh.single_open(text) == zh.CHROME
                        or (self._use_display and not self.hidden_web(text) and target is None)
                    )
                    visible = show or target is not self.browser
                    self.background = not (visible and action in ('click', 'type', 'scroll'))
                    if self.progress:
                        self.progress.web_visible = visible
                        if show:
                            self.progress.stage('显示独立 Chrome 窗口')
                        else:
                            self.progress.tool('browser', {'action': action})
                    try:
                        if show and not self.dry_run:
                            st = await self.bridge.call('sys.status')
                            if not st.get('hands') or st.get('locked') or my_gen != self._gen:
                                if st.get('locked'):
                                    raise ValueError('屏幕已锁定，无法显示独立 Chrome 窗口。')
                                raise ValueError('操作权限已关闭，无法显示独立 Chrome 窗口。')
                            shown = await self.browser.show_window(self.bridge)
                            # A headed launch is only the setup step. For a URL or
                            # another browser action, continue on the visible owned
                            # profile instead of returning with a blank window.
                            if action == 'tab' and params.get('tab') == 'new':
                                result = shown
                            else:
                                target = self.browser.display
                                result = shown if self.dry_run else await self.web(action, target=target, **params)
                        else:
                            try:
                                result = {} if self.dry_run else await self.web(action, target=target, **params)
                            except SiteChallenge:
                                page = await wait_for_user(self, target, target.current, self.progress)
                                if action == 'read':
                                    result = page
                                elif action == 'open' and page['url'].split('?')[0] == params['url']:
                                    result = {'verified': True}
                                else:
                                    raise BrowserError('验证完成，未核实目标页面。')
                        if self._gen != my_gen:
                            return Outcome(True, 'cancelled')
                        say = result.get('text', '')[:240].strip() if action == 'read' else ''
                        if not self.dry_run and ((action == 'read' and not say) or (action != 'read' and not result.get('verified'))):
                            raise ValueError('missing browser evidence')
                        if not self.dry_run:
                            self._native_selected = False
                            if zh.single_open(text) in (zh.CHROME, zh.BACKGROUND_CHROME):
                                self._use_display = bool(show and getattr(self.browser, 'display', None))
                        elapsed = round((time.perf_counter()-t0)*1000, 1)
                        step = Step('browser.'+action, action, 'dry_run' if self.dry_run else 'done',
                                    call=('browser.'+action, params), ms=elapsed, done_ms=elapsed,
                                    verified=result.get('verified'), dispatch_ms=0.0)
                        out = Outcome(True, 'done', say, [step.raw], [step])
                    except Exception as exc:
                        msg = '没看到独立 Chrome 窗口。' if show else '网页操作未生效。'
                        if isinstance(exc, BrowserError):
                            msg = str(exc)
                        if self.progress and isinstance(exc, SiteChallenge):
                            self.progress.failure = '网站要求人机验证，已停止'
                        out = Outcome(True, 'cancelled' if self._gen != my_gen else 'failed', msg)
                    out.meta['tier'] = 'browser'
                    self._record('browser.'+action, 'Chrome (visible)' if visible else 'Chrome (headless)', out, t0, turns=0)
                    return out
            if self.native and (folder := zh.finder_folder(text)):
                from .native import go_folder, FINDER_KEYS
                self.background = True
                if self.progress:
                    self.progress.stage('访达 · 前往' + folder)
                step = Step('Finder Go', 'press', 'dry_run')
                window = None
                if not self.dry_run:
                    try:
                        st = await self.bridge.call('sys.status')
                        if st.get('hands') and not st.get('locked') and self._gen == my_gen:
                            step.dispatch_ms = (time.perf_counter()-t0)*1000
                            window = await go_folder(self.bridge, folder, finder_window, lambda: self._gen != my_gen)
                            step.done_ms = (time.perf_counter()-t0)*1000
                            step.ms = step.done_ms - step.dispatch_ms
                            if window and (not finder_window or finder_window != window):
                                step.call = (('act.skydive.pictures', {'pid': window[0], 'win': window[1]}) if folder == '图片'
                                             else ('act.skydive.key', {'pid': window[0], 'combo': FINDER_KEYS[folder]}))
                    except Exception:
                        window = None
                    if self._gen != my_gen:
                        return Outcome(True, 'cancelled')
                    step.status, step.verified = ('done', True) if window else ('failed', False)
                out = Outcome(True, step.status, '未能核实访达的目标目录。' if step.verified is False else '',
                              steps=[step], meta={'tier':'instant', 'finder_window': window})
                self._record('Finder Go', 'Finder', out, t0, turns=0)
                return out
            if self.native and (opening := zh.single_open(text)) in (zh.FINDER, zh.BACKGROUND_FINDER):
                window = None
                # Never use AppFinder's fuzzy display-name fallback for a speculative launch.
                self.background = opening == zh.BACKGROUND_FINDER
                if self.progress:
                    self.progress.stage('后台启动访达' if self.background else '显示访达窗口')
                params = {'app': 'com.apple.finder'}
                step = Step('open Finder', 'open', 'dry_run', call=('act.open', params))
                if not self.dry_run:
                    try:
                        st = await self.bridge.call('sys.status')
                        if self._gen != my_gen:
                            return Outcome(True, 'cancelled')
                        if not st.get('hands') or st.get('locked'):
                            if st.get('locked'):
                                raise ValueError('屏幕已锁定，无法显示访达窗口。')
                            raise ValueError('操作权限已关闭，无法显示访达窗口。')
                        step.dispatch_ms = (time.perf_counter()-t0)*1000
                        if self.background:
                            await self.checked_native('act.open', params)
                        else:
                            from .native import show_finder
                            window = await show_finder(self.bridge, lambda: self._gen != my_gen)
                            if not window:
                                raise ValueError('no visible Finder window')
                        step.done_ms = (time.perf_counter()-t0)*1000
                        step.ms = step.done_ms - step.dispatch_ms
                        step.status, step.verified = 'done', True
                    except Exception as exc:
                        step.detail = str(exc)[:180]
                        log.warning('Finder open failed detail=%s', step.detail)
                        step.status, step.verified = 'failed', False
                if step.verified and not self.background:
                    self.select_native()
                out = Outcome(True, 'cancelled' if my_gen != self._gen else step.status,
                              step.detail or ('没有看到访达窗口。' if step.verified is False else ''), steps=[step],
                              meta={'tier': 'instant', 'finder_window': window})
                self._record('open Finder', 'Finder', out, t0, turns=0)
                return out
            if app is None:
                # One round trip for both: frontmost app (instant gating / planner prompt) and sys.status (frame).
                fm, st = await asyncio.gather(
                    self.bridge.call("see.frontmost"), self.bridge.call("sys.status"), return_exceptions=True)
                if isinstance(fm, dict):
                    front = fm
                    if isinstance(fm.get("app"), str):
                        app = fm.get("app") or None
                if isinstance(st, dict):
                    status = st
            if my_gen != self._gen:
                return Outcome(True, 'cancelled')
            if finder_window:
                from .native import finder_window as identify_finder
                if identify_finder(front or {}) != finder_window or not (status or {}).get('hands') or status.get('locked'):
                    return Outcome(True, 'failed', '目标访达窗口或目录已改变。')
            if self.native and (layout := zh.window_layout(text)):
                if self.progress:
                    self.progress.stage('调整窗口')
                out = await self._window_layout(layout, front, status, my_gen)
                out.meta['tier'] = 'instant'
                self._record(text, app, out, t0, turns=0)
                return out
            # In unified CUA mode, complex visible-app work goes through the LivePilot
            # observe → streaming act → reobserve loop. Keep the small local launcher
            # commands above for app opening, and leave explicit hidden-web requests to
            # the existing backend browser route.
            if self.livepilot_engine is not None and not instant_only:
                if self.progress:
                    self.progress.stage("正在观察当前界面")
                out = await self.livepilot_engine.run(text)
                out.meta["tier"] = "livepilot"
                self._record(text, app, out, t0, turns=out.meta.get("turns", 0))
                return out

            now = time.time()
            intent = instant.match(
                text, last_scroll=self._last_scroll, now=now, platform=self.platform, app=app
            )
            if intent is None:
                # Chinese aliases (docs/12): map to the English instant phrasing freefall's matcher understands.
                via_zh = (zh.to_english_loose(text) if loose else None) or zh.to_english(text)
                if via_zh:
                    intent = instant.match(
                        via_zh, last_scroll=self._last_scroll, now=now, platform=self.platform, app=app
                    )
            # Browsers are ordinary foreground apps. Their visible windows use the
            # same native CUA path as every other app. Backend browser work was
            # handled above by the explicit hidden_web route.
            if intent is not None:
                if (self.browser and self.native and not self.foreground_cua and not finder_window
                        and not self._native_selected and not self.owned_tab_selected
                        and intent.kind == 'scroll' and app in ('Safari', 'Google Chrome', 'Chrome')):
                    return Outcome(True, 'failed', '没有定位到目标标签页。')
                if finder_window and intent.kind == 'scroll':
                    x, y, w, h = front['window']['frame']
                    frame = FrameInfo(int(w), int(h), (x, y), (round(w*.65), round(h*.55)))
                if frame is None:
                    frame = frame_from_status(status) if status else await self.frame()
                try:
                    lines = instant.plan(intent, frame.width, frame.height, pointer=frame.pointer)
                except instant.InstantError as e:
                    out = Outcome(True, "failed", say=str(e), meta={"tier": "instant"})
                    self._record(text, app, out, t0, turns=0)
                    return out
                before = None
                if not self.dry_run:
                    before = await self._look(status=status, front=front, app=app,
                                              shot_rect=self._display_rect_for_front(front, status))
                if my_gen != self._gen:
                    return Outcome(True, 'cancelled')
                out = await self.run_lines(lines, frame=frame, started=t0, before=before, gen=my_gen)
                out.meta["tier"] = "instant"
                self._after(text, app, out)
                self._record(text, app, out, t0, turns=0)
                return out
            if not instant_only and self.planner and self.llm is not None:
                if self.progress:
                    self.progress.stage('正在等待界面规划')
                out = await self._run_planner(text, app=app, frame=frame, gen=my_gen, t0=t0, status=status, front=front)
                out.meta["tier"] = "planner"
                self._after(text, app, out)
                self._record(text, app, out, t0, turns=out.meta.get("turns", 0))
                return out
            return Outcome(False)
        finally:
            _finder_target.reset(pin)
            if self._active_gen == my_gen:
                self._active_gen = 0
                self.background = False

    async def _window_layout(self, layout, front, status, gen):
        name, finder_only = layout
        front, status = front or {}, status or {}
        win = (front.get('window') or {}).get('win')
        if (not win or not front.get('pid') or status.get('locked') or not status.get('hands')
                or (finder_only and front.get('bundle') != 'com.apple.finder')):
            return Outcome(True, 'failed', '请先把目标窗口切到前台。')
        if self.dry_run:
            return Outcome(True, 'dry_run')
        params = {'win': win, 'layout': name, 'skydive': True}
        step = Step('window '+name, 'window', 'error', call=('act.window_frame', params))
        try:
            current = await self.bridge.call('see.frontmost')
            if self._gen != gen or (current.get('window') or {}).get('win') != win or current.get('pid') != front['pid']:
                return Outcome(True, 'cancelled')
            self.background = True
            start = time.perf_counter()
            r = await self.bridge.call('act.window_frame', **params)
            step.ms = round((time.perf_counter() - start) * 1000, 1)
            observed = await self.bridge.call('see.window', win=win)
            screen = self._display_rect_for_front(front, status)
            visible = next(d['visible'] for d in status['displays'] if d['frame'] == screen)
            step.verified = (r.get('verified') is True and observed.get('pid') == front['pid']
                             and observed.get('win') == win and verify.layout(name, visible, observed.get('frame')))
        except Exception:
            step.verified = False
        if self._gen != gen:
            return Outcome(True, 'cancelled', steps=[step])
        if step.verified:
            step.status = 'done'
            return Outcome(True, 'done', steps=[step])
        return Outcome(True, 'failed', '窗口没有移到指定位置或大小。', steps=[step])

    # ------------------------------------------------------------------ line execution
    async def run_lines(self, lines: list[str], *, frame: FrameInfo, started: float | None = None,
                        elements: dict[int, dict] | None = None, before=None, gen=None) -> Outcome:
        async def dispatch(method, **params):
            return await self._dispatch(before, gen)(method, **params)

        ex = Executor(dispatch, frame=frame, dry_run=self.dry_run, platform=self.platform, sleep=self.sleep,
                      scroll_scale=self.scroll_scale, settle_ms=self.settle_ms,
                      click_lead_ms=self.click_lead_ms, elements=elements, native=self.native, started=started)
        self._lines = [line for line in lines if line.strip()]
        for line in self._lines:
            parsed = parse_line(line, width=frame.width, height=frame.height, index=len(ex.steps), elements=elements)
            if parsed is None:
                continue
            step = await ex.execute(parsed)
            if step.call and step.status == 'done':
                if gen is not None and gen != self._gen:
                    return Outcome(True, 'cancelled', steps=ex.steps)
                after = None if step.verified else await self._observe_after(before, step)
                step.verified = verify.effect(before, after, step)
                if not step.verified:
                    return Outcome(True, 'failed', say='没能确认操作生效。', lines=lines, steps=ex.steps)
                metrics.verified_action('instant')
                before = after
            self._track_scroll(parsed, step)
            if ex.stopped:
                break
        return self._outcome(ex)

    async def handle_stream(self, chunks: AsyncIterator[str], *, frame: FrameInfo, started: float | None = None,
                            elements: dict[int, dict] | None = None, gen: int | None = None) -> Outcome:
        """Feed a model's text stream; each complete line runs the moment its newline arrives."""
        before = None if self.dry_run else await self._look()

        async def checked(step):
            nonlocal before
            after = await self._observe_after(before, step)
            ok = verify.effect(before, after, step)
            before = after
            return ok

        async def dispatch(method, **params):
            return await self._dispatch(before, gen)(method, **params)

        out, _, _ = await self._stream_turn(chunks, frame=frame, started=started, elements=elements, gen=gen,
                                             on_effect=checked, dispatch=dispatch)
        return out

    async def _stream_turn(self, chunks: AsyncIterator[str], *, frame: FrameInfo, started: float | None = None,
                           elements: dict[int, dict] | None = None, gen: int | None = None,
                           on_effect: Callable[[Step], Awaitable[bool]] | None = None,
                           dispatch=None, blocked: str = '', report: bool = False) -> tuple[Outcome, str, bool]:
        """One streamed turn: parse + execute lines as they arrive. Returns (outcome, raw_text, cancelled).

        Safe batches (docs/12): the model may wrap consecutive independent actions in `batch` … `end` (control
        lines). The boundary rules are enforced for every line, inside a batch or not: an action that may depend
        on what the previous action just changed is NOT run — it is cut, the turn ends, and the next turn starts
        from a fresh screenshot. Each action is checked before any subsequent line executes, including inside batches.
        """
        ex = Executor(dispatch or self._bridge_call, frame=frame, dry_run=self.dry_run, platform=self.platform, sleep=self.sleep,
                      scroll_scale=self.scroll_scale, settle_ms=self.settle_ms,
                      click_lead_ms=self.click_lead_ms, elements=elements, native=self.native, started=started,
                      should_stop=(lambda: self._gen != gen) if gen is not None else None)
        parser = LineParser(width=frame.width, height=frame.height, elements=elements)
        self._lines = []
        stopped = False
        cancelled = False
        raw: list[str] = []
        buf = ""
        in_batch = False
        batch_cmds: list[Command] = []
        batch_steps: list[Step] = []
        batch_actions = 0
        batches = 0
        batch_actions_total = 0
        max_batch = 0
        single_actions = 0
        cut: str | None = None
        cut_reason = ""
        done_rejected = False
        last_verify: dict | None = None
        post_barrier = False
        turn_prev: list[Command] = []

        async def close_batch() -> bool:
            nonlocal in_batch, batch_actions, batches, batch_actions_total, max_batch, last_verify, post_barrier
            nonlocal done_rejected, stopped
            if not in_batch:
                return True
            # The safe keyboard batch is deliberately optimistic while it is
            # being dispatched. Observe once at the boundary instead of
            # taking a screenshot after every digit/key.
            fast_batch = self.batch_gap_ms > 0 and self._batch_fast_safe(batch_cmds)
            if fast_batch and batch_steps and on_effect:
                ok = await on_effect(batch_steps[-1])
                last_verify = {'changed': ok}
                batch_steps.clear()
                if not ok:
                    done_rejected = stopped = True
            in_batch = False
            if batch_actions > 0:
                batches += 1
                batch_actions_total += batch_actions
                max_batch = max(max_batch, batch_actions)
                post_barrier = True  # after a batch the result is checked before any further action
            batch_actions = 0
            batch_cmds.clear()
            batch_steps.clear()
            return not stopped

        async def handle_line(line: str, _depth: int = 0) -> None:
            nonlocal stopped, cancelled, in_batch, batch_actions, cut, cut_reason, done_rejected, single_actions, last_verify
            ctl = line.strip().lower().rstrip(":：")
            if ctl in ("batch", "begin batch", "batch begin"):
                if not in_batch:
                    in_batch = True
                    batch_actions = 0
                    batch_cmds.clear()
                return
            if ctl in ("end", "end batch", "batch end"):
                await close_batch()
                return
            parsed_items = parser.feed(line + "\n")
            if _depth < 3 and any(isinstance(p, Rejected) for p in parsed_items):
                parts = split_glued_line(line, width=frame.width, height=frame.height, elements=elements)
                if parts:
                    for part in parts:
                        if stopped or cancelled:
                            return
                        await handle_line(part, _depth + 1)
                    return
            for parsed in parsed_items:
                if isinstance(parsed, Command) and parsed.verb == "done":
                    if in_batch:
                        await close_batch()
                        if stopped:
                            return
                    if report and turn_prev:
                        stopped = True  # cannot read the post-action value from the pre-action screenshot
                        return
                    if last_verify is not None and not last_verify.get("changed", True):
                        # The batch left screenshot and AX table unchanged: do not accept "done"; look and fix first.
                        done_rejected = True
                        stopped = True
                        return
                    self._lines.append(getattr(parsed, "raw", ""))
                    await ex.execute(parsed)
                    if ex.stopped:
                        stopped = True
                    return
                kind = _cmd_kind(parsed)
                if isinstance(parsed, Command) and kind != "say":
                    why = batch_violation(batch_cmds, parsed) if in_batch else batch_violation(turn_prev, parsed)
                    if why is None and post_barrier:
                        why = "the batch before it ended; its result has to be checked first"
                    if why is not None:
                        cut, cut_reason, stopped = getattr(parsed, "raw", ""), why, True
                        return
                candidate_fast_batch = (
                    in_batch and isinstance(parsed, Command) and self.batch_gap_ms > 0
                    and self._batch_fast_safe(batch_cmds + [parsed])
                )
                self._lines.append(getattr(parsed, "raw", ""))
                if blocked and isinstance(parsed, Command) and (
                        parsed.raw == blocked or kind in ('move', 'wait') or
                        (blocked.startswith(('click ', 'double ', 'press #')) and kind not in ('click', 'keys', 'say'))):
                    done_rejected = stopped = True
                    last_verify = {'changed': False}
                    return
                if gen is not None and self._gen != gen:
                    cancelled = stopped = True
                    return
                step = await ex.execute(parsed)
                self._track_scroll(parsed, step)
                if isinstance(parsed, Command) and kind not in ("say", "done") and step.status in ("done", "dry_run"):
                    turn_prev.append(parsed)
                    if in_batch:
                        batch_cmds.append(parsed)
                        batch_steps.append(step)
                        if kind != "wait":
                            batch_actions += 1
                    elif kind != "wait":
                        single_actions += 1
                if (candidate_fast_batch and step.call and step.status in ('done', 'dry_run')
                        and self.batch_gap_ms > 0 and not self.dry_run):
                    await self.sleep(self.batch_gap_ms / 1000.0)
                if (on_effect and step.call and step.status == 'done'
                        and (not in_batch or not candidate_fast_batch)):
                    step.verified = await on_effect(step)
                    last_verify = {'changed': step.verified}
                    if not step.verified:
                        done_rejected = stopped = True  # never type into a field after a missed click
                        return
                    metrics.verified_action('planner')
                if ex.stopped:
                    stopped = True
                    return
                if gen is not None and self._gen != gen:
                    cancelled = True
                    stopped = True
                    return

        async def feed_text(text: str, final: bool = False) -> None:
            nonlocal buf, stopped, cancelled
            buf += text
            lines: list[str] = []
            while "\n" in buf:
                ln, buf = buf.split("\n", 1)
                lines.append(ln)
            if final and buf:
                lines.append(buf)
                buf = ""
            for ln in lines:
                if stopped or cancelled:
                    return
                await handle_line(ln)

        async for chunk in chunks:
            if gen is not None and self._gen != gen:
                cancelled = True
                break
            raw.append(chunk)
            await feed_text(chunk)
            if stopped or cancelled:
                break
        if not cancelled and not stopped and gen is not None and self._gen != gen:
            cancelled = True   # the stream wait was woken by a cancel while the model had not replied yet
        if not stopped and not cancelled:
            await feed_text("", final=True)
        if in_batch:
            await close_batch()
        meta: dict[str, Any] = {
            "executor_stopped": ex.stopped, "batches": batches, "batch_actions": batch_actions_total,
            "max_batch": max_batch, "single_actions": single_actions, "cut": 1 if cut is not None else 0,
        }
        if last_verify is not None:
            meta["batch_changed"] = bool(last_verify.get("changed", True))
        if cut is not None:
            meta["cut_line"] = cut
            meta["cut_reason"] = cut_reason
        if done_rejected:
            meta["done_rejected"] = True
        out = self._outcome(ex)
        if (cut is not None or done_rejected) and ex.stopped is None:
            spoken = [s.speech for s in ex.steps if s.speech]
            out = Outcome(True, "partial", say=spoken[-1] if spoken else "", lines=list(self._lines), steps=ex.steps)
        if cancelled:
            out = Outcome(True, "cancelled", say="好，停下了。", lines=list(self._lines), steps=ex.steps)
        out.meta.update(meta)
        return out, "".join(raw), cancelled

    async def _crop(self, pt):
        try:
            r = await self.bridge.call('see.screenshot', target={'rect': [pt[0]-60, pt[1]-32, 120, 64]},
                                       max_dim=240, skydive_hide_cursor=True)
            # Older apps always capture the pointer. A glide into blank space changes that JPEG.
            if self.native and r.get('cursor_hidden') is not True:
                return None
            return r.get('jpeg_b64')
        except Exception:
            return None

    async def _observe_after(self, before, step):
        lk = await self._look(shot_rect=(before or {}).get('rect'))
        if lk and before and 'crop' in before:
            lk['crop'] = await self._crop(before['crop_point'])
        return lk

    def _dispatch(self, before, gen):
        async def call(method, **params):
            if pin := _finder_target.get():
                from .native import finder_window, GLOBAL_KEYS
                current = await self.bridge.call('see.frontmost')
                window = current.get('window') or {}
                observed = (before or {}).get('front', {})
                identity = finder_window(current)
                if (not before or not identity or identity[:2] != pin[:2]
                        or (method == 'act.scroll' and identity != pin)
                        or identity != finder_window(observed)
                        or window.get('frame') != (observed.get('window') or {}).get('frame')
                        or method in ('act.open', 'act.drag', 'act.move') or params.get('combo') in GLOBAL_KEYS):
                    raise ValueError('Finder window changed or unsupported operation')
                if point := (params.get('target') or {}).get('point'):
                    x, y, w, h = window['frame']
                    hit = await self.bridge.call('see.element_at', point=point)
                    if not (x <= point[0] < x+w and y <= point[1] < y+h and (hit.get('window') or {}).get('win') == pin[1]):
                        raise ValueError('outside the pinned Finder window')
                if method == 'act.key':
                    params['win'] = pin[1]
            if self.native and not before and method != 'act.open':
                raise ValueError('missing observation')
            if before:
                before.pop('crop', None)
                pt = (params.get('target') or {}).get('point')
                if self.native:
                    from .gate import RISKY_NAME
                    target = verify._target(before, params) or {}
                    if method in ('act.click', 'act.scroll', 'act.drag', 'act.move'):
                        current = await self.bridge.call('see.frontmost')
                        if (current.get('pid') != before['front'].get('pid') or
                                (current.get('window') or {}).get('win') != (before['front'].get('window') or {}).get('win')):
                            raise ValueError('front window changed')
                    if method == 'act.click' and pt:
                        hit = await self.bridge.call('see.element_at', point=pt)
                        if hit.get('pid') and hit['pid'] != before['front'].get('pid'):
                            raise ValueError('different target app')
                        if RISKY_NAME.search(str(hit.get('label') or '') + ' ' + target.get('name', '')):
                            raise ValueError('risky coordinate; use named element and confirmation')
                    if method == 'act.key' and params.get('combo') in ('return', 'space', 'enter'):
                        focused = before['front'].get('focused') or {}
                        labels = [e['name'] for e in before['table'].elements.values() if e['focused']]
                        if RISKY_NAME.search(' '.join(labels + [str(focused.get('label') or '')])):
                            raise ValueError('risky focus; confirmation required')
                if method == 'act.click' and pt and not verify._target(before, params):
                    before['crop_point'] = pt
                    before['crop'] = await self._crop(pt)
            if gen is not None and self._gen != gen:
                raise RuntimeError('cancelled')
            if method == 'act.open' and params.get('url'):
                raise ValueError('backend web navigation must use the browser tool')
            if self.progress:
                self.progress.tool(method.replace('.', '_'), params)
            if self.native:
                from .native import background, dispatch, scroll_finder
                self.background = background(method, params)
                if pin and method == 'act.scroll':
                    # The proposed point has passed the window hit test. The file area, not
                    # the guessed point, determines which Finder scrollbar is allowed to move.
                    if finder_window(current) != pin:
                        raise ValueError('Finder directory changed')
                    return await scroll_finder(self.bridge, current, {**params, 'target': {'win': pin[1]}})
                return await dispatch(self.bridge, method, params, (before or {}).get('front'))
            return await self._bridge_call(method, **params)
        return call

    async def checked_native(self, method, params):
        """The Brain uses the same evidence rule as the planner, including on older bridges."""
        from .native import dispatch
        before = None if method == 'act.open' else await self._look()
        if not before and method != 'act.open':
            raise ValueError('没有可核验的界面。')
        if method == 'act.click' and (params.get('target') or {}).get('point'):
            before['crop_point'] = params['target']['point']
            before['crop'] = await self._crop(before['crop_point'])
        result = await dispatch(self.bridge, method, params, (before or {}).get('front'))
        if result.get('ok') is False or result.get('verified') is False:
            raise ValueError('操作未生效。')
        if result.get('verified') is not True:
            step = Step(method, method, 'done', call=(method, params))
            after = await self._observe_after(before, step)
            if not verify.effect(before, after, step):
                if method in ('act.click', 'act.press', 'act.scroll'):
                    # Delayed UI updates get one more observation, never a second dispatch.
                    await self.sleep(.16)
                    after = await self._observe_after(before, step)
                if not verify.effect(before, after, step):
                    if method == 'act.scroll':
                        raise ValueError('已发滚轮，未核实目标内容沿预期方向移动。不能据此判断已到底。')
                    raise ValueError('无法确认目标状态变化。')
        return {**result, 'verified': True}

    async def _bridge_call(self, method: str, **params: Any) -> dict:
        return await self.bridge.call(method, **params)

    def _track_scroll(self, parsed: Any, step: Step) -> None:
        if isinstance(parsed, Command) and parsed.verb == "scroll" and step.status in ("done", "dry_run"):
            self._last_scroll = (time.time(), int(parsed.args.get("dx") or 0), int(parsed.args.get("dy") or 0))

    def _outcome(self, ex: Executor) -> Outcome:
        steps = ex.steps
        executed = [s for s in steps if s.status in ("done", "dry_run", "would_ask")]
        spoken = [s.speech for s in steps if s.speech]
        stop = ex.stopped
        if stop == "done":
            say = next((s.speech for s in reversed(steps) if s.verb == "done"), "")
            return Outcome(True, "done", say=say or (spoken[-1] if spoken else ""), lines=list(self._lines), steps=steps)
        if stop == "denied":
            return Outcome(True, "denied", say="这个操作我不能做。", lines=list(self._lines), steps=steps)
        if stop == "needs_confirmation":
            if not executed:
                return Outcome(False, lines=list(self._lines), steps=steps)  # let the Brain ask in its own L2 flow
            return Outcome(True, "needs_confirmation", say="这一步需要你确认，我先停在这里。", lines=list(self._lines),
                           steps=steps)
        if stop == "error":
            if steps and steps[-1].reobserve:
                return Outcome(True, 'failed', say=steps[-1].detail.removeprefix('reobserve '), lines=list(self._lines), steps=steps)
            detail = next((s.detail for s in steps if s.status == "error"), "")
            if "interrupted" in detail or "halted" in detail:
                return Outcome(True, "paused", say="已暂停。要继续就说「继续」，或直接再说一次。", lines=list(self._lines), steps=steps)
            return Outcome(True, 'failed', say='操作失败，已停下。', lines=list(self._lines), steps=steps)
        if stop in ("rejected", "unsupported"):
            if not executed:
                return Outcome(False, lines=list(self._lines), steps=steps)
            return Outcome(True, "partial", say=spoken[-1] if spoken else "", lines=list(self._lines), steps=steps)
        if not steps:
            # Nothing complete ever arrived (empty stream, or the model call failed): leave it to the Brain.
            return Outcome(False, lines=list(self._lines), steps=steps)
        # Every line ran.
        return Outcome(True, "done", say=spoken[-1] if spoken else "", lines=list(self._lines), steps=steps)

    # ------------------------------------------------------------------ context / metrics helpers
    def _after(self, text: str, app: str | None, out: Outcome) -> None:
        if not out.handled:
            return
        if any(s.verb in ('type', 'el_type') for s in out.steps):
            return  # don't carry input values to another task
        summary = "; ".join(out.lines)[:140]
        line = f"用户：{text[:60]} → 执行：{summary}" + (f"（{app}）" if app else "")
        self._recent.append(line)
        del self._recent[:-6]

    def _record(self, text: str, app: str | None, out: Outcome, t0: float, *, turns: int) -> None:
        if out.status == 'done' and any(s.call and s.verified is True and s.verb not in ('read', 'screenshot')
                                        for s in out.steps):
            metrics.verified_action(out.meta.get('tier', 'instant'))
        if not self.record_metrics or not out.handled:
            return
        acts = [s for s in out.steps if s.call is not None and s.status in ("done", "dry_run", "would_ask")]
        ok = sum(1 for s in acts if s.verified is not False)
        err = sum(1 for s in out.steps if s.verified is False or s.status in ("error", "rejected", "denied", "unsupported"))
        first = next((s for s in out.steps if s.call is not None and s.status == "done" and s.done_ms is not None), None)
        metrics.record({
            "tier": out.meta.get("tier", "instant"),
            "text": "[input]" if any(s.verb in ('type', 'el_type') for s in out.steps) else text[:80],
            "app": app or "",
            "status": out.status,
            "lines": len(out.lines),
            "actions": len(acts),
            "ok": ok,
            "errors": err,
            "acts_ms": round(sum(s.ms for s in out.steps if s.ms), 1),
            'dispatch_ms': first.dispatch_ms if first else None,
            'first_line_ms': out.meta.get('first_line_ms'),
            'verified': sum(s.verified is True for s in out.steps),
            "first_action_ms": round(first.done_ms, 1) if first is not None else None,
            "total_ms": round((time.perf_counter() - t0) * 1000, 1),
            "turns": turns,
            "cancelled": out.status == "cancelled",
            "batches": int(out.meta.get("batches") or 0),
            "batch_actions": int(out.meta.get("batch_actions") or 0),
            "max_batch": int(out.meta.get("max_batch") or 0),
            "single_actions": int(out.meta.get("single_actions") or 0),
            "cut": int(out.meta.get("cut") or 0),
            "look_ms": out.meta.get("look_ms"),
            "llm_first_ms": out.meta.get("llm_first_ms"),
            "llm_ms": out.meta.get("llm_ms"),
        })

    # ------------------------------------------------------------------ planner tier
    @staticmethod
    def _display_rect_for_front(front: dict | None, status: dict | None) -> list[float] | None:
        """The display frame (global points) holding the frontmost window's centre.

        The planner's screenshot should show the app the user is talking about, which is the front window — not
        necessarily the display under the pointer (multi-display: pointer on the laptop screen, Safari on the
        external one). None when unknown: `see.screenshot` then falls back to the display under the pointer."""
        try:
            win = (front or {}).get("window")
            f = win.get("frame") if isinstance(win, dict) else None
            if not (isinstance(f, (list, tuple)) and len(f) >= 4 and f[2] > 0 and f[3] > 0):
                return None
            cx, cy = float(f[0]) + float(f[2]) / 2.0, float(f[1]) + float(f[3]) / 2.0
            for d in (status or {}).get("displays") or []:
                fr = d.get("frame") or []
                if len(fr) >= 4 and fr[0] <= cx < fr[0] + fr[2] and fr[1] <= cy < fr[1] + fr[3]:
                    return [float(fr[0]), float(fr[1]), float(fr[2]), float(fr[3])]
        except Exception:  # noqa: BLE001 — odd status payload: just use the pointer's display
            pass
        return None

    async def _gather(self, status: dict | None = None, front: dict | None = None,
                      rect: list[float] | None = None) -> dict:
        """Fetch screenshot + frontmost + AX tree concurrently (plus sys.status unless already known).

        `rect` (global points) is the display to screenshot; without it, the display under the pointer."""
        shot_params: dict[str, Any] = {"max_dim": self.planner_max_dim}
        if self.native:
            shot_params['skydive_hide_cursor'] = True
        if rect is not None:
            shot_params["target"] = {"rect": list(rect)}
        ax_params = {'max': 220}
        if self.native:
            ax_params['skydive_visible'] = True
        if pin := _finder_target.get():
            from .native import finder_window
            front = await self.bridge.call('see.frontmost')
            current = finder_window(front)
            if not current or current[:2] != pin[:2]:
                raise ValueError('Finder window changed')
            ax_params['target'] = shot_params['target'] = {'win': pin[1]}
        calls = [
            self.bridge.call("see.screenshot", **shot_params),
            _val(status) if status is not None else self.bridge.call("sys.status"),
            _val(front) if front is not None else self.bridge.call("see.frontmost"),
            self.bridge.call("see.ax_tree", **ax_params) if self.planner_ax else _none(),
        ]
        res = await asyncio.gather(*calls, return_exceptions=True)
        shot, status, front, axr = res
        if pin and finder_window(await self.bridge.call('see.frontmost')) != current:
            raise ValueError('Finder changed during observation')
        return {
            "shot": None if isinstance(shot, Exception) else shot,
            "shot_error": str(shot) if isinstance(shot, Exception) else None,
            "status": None if isinstance(status, Exception) else status,
            "front": None if isinstance(front, Exception) else front,
            "ax": None if isinstance(axr, Exception) else axr,
        }

    async def _look(self, *, status: dict | None = None, front: dict | None = None,
                    shot_rect: list[float] | None = None, app: str | None = None) -> dict | None:
        """One observation: screenshot + AX table + frontmost, with the frame and the change signature.

        Screenshots the display that holds the front window (follows it when it moved to another display).
        None when there is no screenshot (permission off, capture failed)."""
        t_look = time.perf_counter()
        ctx = await self._gather(status, front, shot_rect)
        if ctx["shot"] is None:   # a transient capture hiccup must not drop the whole request to the Brain
            await self.sleep(0.15)
            ctx = await self._gather(status, front, shot_rect)
        if not _finder_target.get() and ctx["shot"] is not None and ctx["front"] is not None and ctx["status"] is not None:
            want = self._display_rect_for_front(ctx["front"], ctx["status"])
            if want is not None and want != shot_rect:
                ctx = await self._gather(ctx["status"], ctx["front"], want)
                shot_rect = want
        shot = ctx["shot"]
        if not shot or not shot.get("jpeg_b64"):
            return None
        st = ctx["status"] or {}
        fr = shot_frame(shot, st)
        fm = ctx["front"] or {}
        table = AxTable()
        if self.planner_ax and isinstance(ctx["ax"], dict):
            table = parse_ax_table(ctx["ax"].get("lines") or [])
        ax_lines = ax_prompt_lines(table, fr) if len(table) else None
        # The screen "changed" when either the screenshot or the AX table did (a text field can change without
        # repainting the window, and a repaint can hide an AX-only change).
        sig = hashlib.sha1((shot["jpeg_b64"] + "\n" + (ax_lines or "")).encode("utf-8")).hexdigest()
        win = fm.get("window")
        return {"shot": shot, "status": st, "front": fm, "fr": fr, "table": table, "ax_lines": ax_lines, "sig": sig, "ax_ok": ctx["ax"] is not None,
                "native": self.native, "rows": (ctx['ax'] or {}).get('lines', []),
                "app": fm.get("app") or app, "title": win.get("title") if isinstance(win, dict) else None,
                "rect": shot_rect, "ms": round((time.perf_counter() - t_look) * 1000, 1)}

    async def prewarm_planner(self) -> None:
        """Prefetch the current screen and prime the active planner prefix."""
        if self.livepilot_engine is not None:
            await self.livepilot_engine.prewarm()
            return
        if not self.planner or self.llm is None:
            return
        prewarm = getattr(self.llm, 'prewarm', None)
        if prewarm is None:
            return
        task = self._prewarm_task
        if task is not None and not task.done():
            return

        async def run() -> None:
            try:
                look = await self._look()
                if not look:
                    return
                self._prewarm_look = look
                self._prewarm_at = time.monotonic()
                same_view = look.get('sig') == self._prewarm_sig
                self._prewarm_sig = look.get('sig')
                if same_view:
                    # Keep the fresh observation for the next planner turn, but
                    # skip the network prefix warmup. This avoids a duplicate
                    # model request without throwing away the screen cache.
                    return
                from .prompt import system_prompt, user_text
                fr: FrameInfo = look['fr']
                content = [
                    {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': look['shot']['jpeg_b64']}},
                    {'type': 'text', 'text': user_text('', frame=fr, app=look.get('app'), title=look.get('title'),
                                                        ax_lines=look.get('ax_lines'), turn=0, recent=self._recent)},
                ]
                await prewarm(system_prompt(), [{'role': 'user', 'content': content}])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.info('planner prewarm skipped error=%s', type(exc).__name__)

        self._prewarm_task = asyncio.create_task(run(), name='skydive_planner_prewarm')

    def _take_prewarm_look(self, front: dict | None = None, status: dict | None = None) -> dict | None:
        """Use a very recent speech-start observation for the first planner turn.

        The cache is intentionally short-lived. A front-window identity check and
        the Finder pin guard prevent a prefetched display frame from being reused
        after the user changed applications or selected a different native window.
        """
        look = self._prewarm_look
        self._prewarm_look = None
        if look is None or _finder_target.get() or not isinstance(front, dict):
            return None
        try:
            ttl = max(0.3, min(float(os.environ.get('SKYDIVE_PLANNER_PREWARM_TTL_MS') or 2000) / 1000, 5000.0))
        except (TypeError, ValueError):
            ttl = 2.0
        age = time.monotonic() - self._prewarm_at
        if age < 0 or age > ttl:
            return None
        cached_status = look.get('status') or {}
        if cached_status.get('locked') or cached_status.get('hands') is not True:
            return None
        if isinstance(status, dict):
            if (cached_status.get('locked') != status.get('locked') or
                    cached_status.get('hands') != status.get('hands')):
                return None
            cached_displays = [d.get('frame') for d in cached_status.get('displays') or [] if isinstance(d, dict)]
            current_displays = [d.get('frame') for d in status.get('displays') or [] if isinstance(d, dict)]
            if cached_displays != current_displays:
                return None
        if isinstance(front, dict):
            old = look.get('front') or {}
            old_win, new_win = old.get('window') or {}, front.get('window') or {}
            if ((old.get('pid'), old_win.get('win'), old.get('bundle'), old.get('app')) !=
                    (front.get('pid'), new_win.get('win'), front.get('bundle'), front.get('app'))):
                return None
            if old_win.get('frame') != new_win.get('frame'):
                return None
        log.info('planner prewarm reused age_ms=%.1f', age * 1000)
        return look

    async def _run_planner(self, text: str, *, app: str | None, frame: FrameInfo | None, gen: int, t0: float,
                           status: dict | None = None, front: dict | None = None) -> Outcome:
        from .prompt import system_prompt, user_text

        system = system_prompt()
        messages: list[dict] = []
        all_steps: list[Step] = []
        lines_all: list[str] = []
        turn = 0
        feedback: tuple[str, int] | None = None  # (lines that ran, number of actions) of the previous turn
        prev_reply = ""
        prev_sig: str | None = None
        last_outcome: Outcome | None = None
        no_streak = 0        # consecutive turns whose actions left screenshot + AX unchanged
        shot_rect: list[float] | None = self._display_rect_for_front(front, status) if turn == 0 else None
        cached: dict | None = None   # a look already taken after the previous turn's batch (this turn's screen)
        fb_text: str | None = None
        fb_cut: tuple[str, str] | None = None
        fb_note: str | None = None   # one-off correction note for the next turn (prose / rejected reply)
        verify_look: dict | None = None
        batch_meta = {"batches": 0, "batch_actions": 0, "max_batch": 0, "single_actions": 0, "cut": 0}
        # Latency breakdown (docs/12): observation time (screenshot + AX), model time to first streamed chunk, and
        # total model stream time — so first_action_ms can be explained instead of guessed.
        blocked = ""
        missed = None
        lat = {"first_line_ms": None, "look_ms": 0.0, "llm_first_ms": None, "llm_ms": 0.0}

        def _meta(extra: dict | None = None) -> dict:
            m: dict = {"turns": turn, **batch_meta, "first_line_ms": lat["first_line_ms"],
                       "look_ms": round(lat["look_ms"], 1), "llm_ms": round(lat["llm_ms"], 1),
                       "llm_first_ms": round(lat["llm_first_ms"], 1) if lat["llm_first_ms"] is not None else None}
            if extra:
                m.update(extra)
            return m

        while turn < self.planner_turns:
            if self._gen != gen:
                return Outcome(True, "cancelled", say="好，停下了。", lines=lines_all, steps=all_steps, meta=_meta())
            if cached is not None:
                look, cached = cached, None
                changed: bool | None = None  # the batch verify already accounted for the previous turn's effect
            else:
                look = (self._take_prewarm_look(front=front if turn == 0 else None,
                                                 status=status if turn == 0 else None)
                        if turn == 0 else None)
                if look is None:
                    look = await self._look(status=status if turn == 0 else None, front=front if turn == 0 else None,
                                            shot_rect=shot_rect, app=app)
                if look is None:
                    if any(s.call for s in all_steps):
                        return Outcome(True, 'failed', '无法复核操作结果。', lines_all, all_steps, _meta())
                    # No screenshot before the first action: the Brain can handle it.
                    return Outcome(False, meta=_meta({"why": "no screenshot"}))
                lat["look_ms"] += look.get("ms") or 0.0
                shot_rect = look["rect"]
                changed = None if prev_sig is None else look["sig"] != prev_sig
                if changed is False:
                    no_streak += 1
                    if no_streak >= 2:
                        # Fix-once already had its turn: the screen still has not changed, so stop instead of looping.
                        say = next((s.speech for s in reversed(all_steps) if s.speech), "") or "操作好像没有生效，我先停在这里。"
                        return Outcome(True, "partial", say=say, lines=lines_all, steps=all_steps,
                                       meta=_meta({"why": "no change"}))
                elif changed is True:
                    no_streak = 0
                fb_text = None
                if turn > 0 and feedback is not None and changed is not None:
                    ran, n_ran = feedback
                    if changed:
                        fb_text = (f"You wrote: {ran}\n{n_ran} action(s) ran; screen changed: yes. "
                                   f"Check the new screenshot and table, then continue or finish with done.")
                    else:
                        fb_text = (f"You wrote: {ran}\n{n_ran} action(s) ran; screen changed: no. The last action had no "
                                   f"visible effect: do not repeat it — try a different approach once (press #N from the "
                                   f"table, a keyboard shortcut, wait, scroll), or say what went wrong and stop.")
                if fb_cut is not None:
                    note = (f"Your line `{fb_cut[0]}` was NOT run: {fb_cut[1]}. Look at the new screenshot, "
                            f"then continue from there.")
                    fb_text = f"{fb_text}\n{note}" if fb_text else note
                    fb_cut = None
                if fb_note is not None:
                    fb_text = f"{fb_text}\n{fb_note}" if fb_text else fb_note
                    fb_note = None
            fr: FrameInfo = look["fr"]
            table: AxTable = look["table"]
            ax_lines = look["ax_lines"]
            jpeg_b64 = look["shot"]["jpeg_b64"]
            sig = look["sig"]
            body = user_text(text, frame=fr, app=look["app"], title=look["title"], ax_lines=ax_lines, turn=turn,
                             feedback=fb_text, recent=self._recent)
            content = [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": jpeg_b64}},
                {"type": "text", "text": body},
            ]
            if turn == 0:
                messages = [{"role": "user", "content": content}]
            else:
                messages.append({"role": "assistant", "content": prev_reply or "(no lines)"})
                messages.append({"role": "user", "content": content})
            _strip_images(messages)

            queue: asyncio.Queue[str | None] = asyncio.Queue()

            def on_delta(chunk: str) -> None:
                queue.put_nowait(chunk)

            async def run_llm() -> None:
                try:
                    await self.llm.stream_text(system, messages, on_delta)  # type: ignore[union-attr]
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 — a failed model call ends the stream; the outcome decides
                    pass
                finally:
                    lat["llm_ms"] += (time.perf_counter() - t_llm) * 1000.0
                    queue.put_nowait(None)

            async def on_effect(step: Step) -> bool:
                nonlocal verify_look, shot_rect
                before = verify_look or look
                lk = await self._observe_after(before, step)
                if lk:
                    lat['look_ms'] += lk['ms']
                    shot_rect = lk['rect']
                    verify_look = lk
                return verify.effect(before, lk, step)

            async def dispatch(method, **params):
                if lat['first_line_ms'] is None:
                    lat['first_line_ms'] = round((time.perf_counter() - t_llm) * 1000, 1)
                if missed is not None:
                    from .targeting import aim_key
                    if aim_key(method, params) == missed:
                        raise ValueError('same missed target')
                return await self._dispatch(verify_look or look, gen)(method, **params)

            t_llm = time.perf_counter()
            task = asyncio.create_task(run_llm())

            async def chunks() -> AsyncIterator[str]:
                while True:
                    try:
                        c = await asyncio.wait_for(queue.get(), timeout=0.05)
                    except asyncio.TimeoutError:
                        if self._gen != gen:
                            return   # stopped while the model is still thinking: wake the turn loop now
                        continue
                    if c is None:
                        return
                    if lat["llm_first_ms"] is None:
                        lat["llm_first_ms"] = (time.perf_counter() - t_llm) * 1000.0
                    yield c

            try:
                out, raw, cancelled = await self._stream_turn(chunks(), frame=fr, started=t0,
                                                               elements=table.elements if len(table) else None,
                                                               gen=gen, on_effect=on_effect, dispatch=dispatch,
                                                               blocked=blocked, report=zh.wants_report(text))
            finally:
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            turn += 1
            all_steps.extend(out.steps)
            lines_all.extend([ln for ln in out.lines])
            last_outcome = out
            prev_reply = raw or ""
            stop = out.meta.get("executor_stopped")
            for k in batch_meta:
                batch_meta[k] += int(out.meta.get(k) or 0)
            if verify_look is not None:
                cached, prev_sig, verify_look = verify_look, verify_look["sig"], None
            else:
                prev_sig = sig
            reply_head = raw.strip().lower()
            if self._gen != gen or cancelled or out.status == 'cancelled':
                return Outcome(True, 'cancelled', lines=lines_all, steps=all_steps, meta=_meta())
            if (self.native and missed is None and turn < self.planner_turns and out.steps
                    and out.steps[-1].reobserve and len([s for s in all_steps if s.call]) == 1):
                from .targeting import aim_key
                missed = aim_key(*out.steps[-1].call)
                fb_note = ('The action was NOT sent. ' + out.say +
                           ' Use this fresh view to find a different target or stop. Do not report success yet.')
                cached = prev_sig = feedback = None
                continue
            if missed is not None and not any(s.verified is True for s in all_steps):
                return Outcome(True, 'failed', '未能重新定位目标。', lines_all, all_steps, _meta())
            if self.native and any(s.call and s.call[0] == 'act.open' for s in out.steps):
                if stop != 'done' or zh.wants_report(text):
                    return Outcome(True, 'failed', '未能核验后台窗口中的后续操作。', lines_all, all_steps, _meta())
            if out.meta.get('batch_changed') is False:
                blocked = next((s.raw for s in reversed(out.steps) if s.call), blocked)
                if self.native and any(s.call and s.verified is False for s in out.steps):
                    return Outcome(True, 'failed', '未能核验目标状态，未重复执行。', lines_all, all_steps, _meta())
            elif out.meta.get('batch_changed') is True:
                blocked = ''
            elif blocked:
                return Outcome(True, 'partial', '操作没有生效。', lines_all, all_steps, _meta({'why': 'no change'}))
            if not out.steps and (reply_head.startswith("fallback") or reply_head.rstrip(".") == "no"):
                if any(s.call for s in all_steps):
                    return Outcome(True, 'partial', '无法确认任务完成。', lines_all, all_steps, _meta())
                # The planner declined: not a computer-action request → O5 / Brain handles it as usual.
                return Outcome(False, meta=_meta({"why": "planner fallback"}))
            if stop == "done":
                if zh.wants_report(text) and not self.dry_run and (not out.say or re.search(r'接下来|稍后|我会|我将|再看看|^(?:已完成|好了)[！。!]*$', out.say)):
                    return Outcome(True, 'failed', '没有读到要求的内容。', lines_all, all_steps, _meta())
                if zh.is_operation(text) and not any(s.call for s in all_steps) and not self.dry_run:
                    return Outcome(True, 'failed', '没有执行操作。', lines_all, all_steps, _meta())
                out.lines, out.steps = lines_all, all_steps
                out.meta.update(_meta())
                return out
            if stop in ("needs_confirmation", "denied", "error", "rejected", "unsupported"):
                if stop == "rejected" and not out.handled and turn == 1 and turn < self.planner_turns:
                    rej = next((s for s in out.steps if s.status == "rejected"), None)
                    if rej is not None:
                        # The model wrote an invalid line (bad coordinates, unknown element...): tell it why once
                        # and let it try again instead of dropping the whole request to the Brain.
                        fb_note = (f"Your line `{rej.raw}` was not valid: {rej.detail}. Write a valid command line "
                                   f"(see the list above), or exactly: fallback")
                        continue
                out.lines, out.steps = lines_all, all_steps
                out.meta.update(_meta())
                if out.handled:
                    return out
                if any(s.call for s in all_steps):
                    return Outcome(True, 'failed', '未完成后续操作。', lines_all, all_steps, _meta())
                return Outcome(False, meta=_meta())
            if not out.steps and blocked:
                return Outcome(True, 'partial', '操作没有生效。', lines_all, all_steps, _meta({'why': 'no change'}))
            if not out.steps:
                # The model wrote nothing actionable this turn.
                if turn == 1 and raw.strip() and turn < self.planner_turns:
                    # Prose instead of command lines (not an explicit fallback): one corrective retry.
                    fb_note = ("Your last reply had no command line. Reply with command lines only — one command "
                               "per line, as listed above — or exactly: fallback")
                    continue
                if turn == 1:
                    return Outcome(False, meta=_meta())
                break
            acted = any(s.call is not None and s.status == "done" for s in out.steps)
            waited = any(s.verb == "wait" and s.status == "done" for s in out.steps)
            if not acted and not waited:
                # Only `say` lines: the model is telling the user something and stopping (a question, a refusal,
                # a report). Finish here instead of asking it again for the same screen.
                said = next((s.speech for s in reversed(out.steps) if s.speech), "")
                if said and zh.is_operation(text):
                    if re.search(r'[?？]|请确认|需要确认', said):
                        return Outcome(True, 'needs_confirmation', said, lines_all, all_steps, _meta())
                    return Outcome(True, 'failed', '未能确认操作完成。', lines_all, all_steps, _meta())
                if said:
                    return Outcome(True, "done", say=said, lines=lines_all, steps=all_steps, meta=_meta())
            # --- end of turn: this turn's actions either ran a verified batch (effect known now) or need the next
            # look to judge. Decide the feedback for the next turn, continue, or stop.
            n_acts = sum(1 for s in out.steps if s.call is not None and s.status == "done")
            ran = "; ".join(out.lines)[:300]
            bc = out.meta.get("batch_changed")
            if bc is not None:
                if bc:
                    no_streak = 0
                else:
                    no_streak += 1
                    if no_streak >= 2:
                        say = "操作没有生效，已停下。"
                        return Outcome(True, "partial", say=say, lines=lines_all, steps=all_steps,
                                       meta=_meta({"why": "no change"}))
                if out.meta.get("done_rejected"):
                    fb_text = ("You wrote done after your action(s), but screen changed: no — the task may not have worked. "
                               "Do not repeat the same action(s): check the new screenshot and try a different approach once "
                               "(press #N, another shortcut, wait, scroll), or say what went wrong and stop.")
                elif bc:
                    fb_text = (f"You wrote: {ran}\n{n_acts} action(s) ran; screen changed: yes. "
                               f"Check the new screenshot and table, then continue or finish with done.")
                else:
                    fb_text = (f"You wrote: {ran}\n{n_acts} action(s) ran; screen changed: no. The batch had no visible "
                               f"effect: do not repeat it — try a different approach once (press #N from the table, a "
                               f"keyboard shortcut, wait, scroll), or say what went wrong and stop.")
                if out.meta.get("cut_line"):
                    fb_text += (f"\nYour line `{out.meta['cut_line']}` was NOT run: {out.meta.get('cut_reason', '')}. "
                                f"Look at the new screenshot, then continue from there.")
            elif out.meta.get("cut_line"):
                fb_cut = (out.meta["cut_line"], out.meta.get("cut_reason", ""))
            feedback = (ran, n_acts)
        # Turn limit reached (or nothing more to do): report what happened.
        if last_outcome is None or not all_steps:
            return Outcome(False, meta=_meta())
        say = next((s.speech for s in reversed(all_steps) if s.speech), "")
        return Outcome(True, "partial", say=say, lines=lines_all, steps=all_steps, meta=_meta({"why": "turns limit"}))


async def _none():
    return None


async def _val(v):
    return v


__all__ = ["FastLane", "Outcome", "LLMStream"]
