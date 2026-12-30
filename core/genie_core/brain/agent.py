"""The Brain: a streaming tool-use agent loop (03 §8)."""
from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING, Any, Callable

import anthropic

from .. import feishu
from ..openai_chat import ChatError
from ..debug import trace, private_task
from ..bridge import BridgeError
from ..tasks import Result, Task
from ..tools import Registry, ToolContext, ToolError, ToolOutput, to_text
from .llm import BrainLLM

if TYPE_CHECKING:
    from ..conductor import Conductor

log = logging.getLogger("genie.brain")


BROWSER_TOOLS = frozenset({'browser', 'finish', 'ask_user', 'report'})
FINDER_ACTIONS = frozenset({'finder_lookup', 'finder_present'})
FINDER_TOOLS = FINDER_ACTIONS | {'finish', 'ask_user', 'report'}
SCREEN_TOOLS = frozenset({'see_frontmost', 'see_element_at', 'see_ax_tree', 'see_read_text',
                          'see_ocr', 'see_screenshot', 'finish', 'ask_user', 'report'})


NATIVE_TOOLS = SCREEN_TOOLS | {'see_windows', 'see_selection', 'act_click', 'act_press', 'act_move', 'act_hover',
                               'act_drag', 'act_scroll', 'act_type', 'act_key', 'act_set_value', 'act_window_focus',
                               'act_window_frame', 'act_window_tile', 'act_window_min', 'act_window_fullscreen',
                               'act_window_close', 'act_open', 'act_undo'}

VISUAL_TOOLS = frozenset({'show_frame', 'show_glyph', 'show_keycap', 'show_clear'})
MINIMAL_CUA_TOOLS = NATIVE_TOOLS | BROWSER_TOOLS | FINDER_ACTIONS | VISUAL_TOOLS | {
    'close_card', 'show_summary', 'save_headings', 'attach_picture',
}


def _minimal_cua_on(conductor) -> bool:
    value = (os.environ.get('SKYDIVE_BRAIN_MINIMAL') or '').strip().lower()
    return bool(getattr(conductor, 'skydive', None)) and value not in ('', '0', 'off', 'false', 'no')


def _direct_cua_task(task):
    if not (getattr(task, 'browser_only', False) or getattr(task, 'finder_only', False)
            or getattr(task, 'native_cua', False)) or getattr(task, 'confirmation_pending', False):
        return False
    from .. import settings
    return settings.get('behavior.act_directly') and not settings.get('behavior.confirm_all')


class Brain:
    def __init__(self, llm: BrainLLM, registry: Registry, system: str | Callable[[], str], max_steps: int = 30):
        self.llm = llm
        self.registry = registry
        self.system = system          # a callable is re-assembled per task (name, persona, rules, memory)
        self.max_steps = max_steps

    async def run(self, task: Task, conductor: "Conductor", context_blocks: list[dict]) -> Result:
        ctx = ToolContext(bridge=conductor.bridge, task=task, conductor=conductor)
        system = self.system() if callable(self.system) else self.system
        if task.origin == "feishu" and not (task.source or {}).get("owner"):
            system = feishu.stranger_prompt()   # someone else wrote to the bot: no memories, no persona details
        messages: list[dict] = [{"role": "user", "content": context_blocks}]
        task.status = "running"
        web = getattr(task, 'browser_only', False)
        exploring = getattr(task, 'exploring', False)
        if exploring:
            from ..skydive.explore import RULE
            system += '\n' + RULE
            from ..skydive.fast import fast_mode_on
            if fast_mode_on():
                system += (
                    '\n实时执行规则：同一页面上连续的只读 browser 查看、读取和截图可以在一次模型回复中连续发出，'
                    '不要每做一次只读观察就重新思考一轮。点击、输入、提交、切换页面或滚动后必须重新观察，'
                    '不要批量猜测依赖新页面的控件。已完成的动作不要重复。'
                )
        queued = bool(not exploring and getattr(task, 'skydive_action', False) and task.origin == 'o5'
                      and self is getattr(conductor, 'action_brain', None))
        repairs = 0
        diagnosing = False
        uncertain = '操作没有通过核验，已停止，避免重复执行。'
        # Exploration tasks run in the user's voice turn. The general Brain limit is
        # intentionally generous for connector work, but thirty visual rounds can
        # leave a spoken operation spinning for a minute after the UI has already
        # rejected an action. Keep this lane bounded while allowing an explicit
        # trial override for slower or richer desktops.
        max_steps = ceiling = self.max_steps
        if exploring and getattr(conductor, 'skydive', None):
            from ..skydive.fast import fast_mode_on
            default_explore_steps = 24 if fast_mode_on() else 12
            try:
                requested = int(float(os.environ.get('SKYDIVE_EXPLORE_MAX_STEPS') or default_explore_steps))
            except (TypeError, ValueError):
                requested = default_explore_steps
            max_steps = min(max_steps, max(1, min(30, requested)))
            # Extend only for new milestones, never for repeated reads or scrolling.
            default_ceiling = 30 if fast_mode_on() else min(22, self.max_steps)
            ceiling = max_steps if os.environ.get('SKYDIVE_EXPLORE_MAX_STEPS') else min(default_ceiling, self.max_steps)
            task.scan_available = bool(self.registry.get('finder_lookup'))
        milestones = set()
        if queued:
            system += ('\n你在执行操作队首。先核实效果。遇到普通遮挡、未加载或定位失效，用同一应用的观察、'
                       '滚动、关闭普通浮层、重新定位等补救步骤优先完成当前操作，不要照抄上一步。'
                       '不要重复已派发且效果未知的动作。不得代答网站验证。失败时 finish(status="failed", '
                       'queue="recover"|"skip"|"stop")，say 简述失败点。后继独立可 skip，继续有风险则 stop。')
        if web:
            from .. import settings
            if getattr(task.web_target, 'private_search', False):
                system += ('\n当前任务已绑定 Safari 新无痕窗口，不能切换到其他浏览器。仅支持 browser 的 open、read、type、click。'
                           '首次 open 指定站点的 HTTPS 首页。使用用户原话里的连续搜索词，输入后点击唯一搜索按钮。只用返回的真实结果。')
            browser = self.registry.get('browser')
            if not browser or not browser.is_available():
                return Result('failed', say='网页工具没有开启。')
            # The first decision can already target a visible control. Use the same gated reader as
            # every later step and never send the desktop or a different profile to this model.
            if task.web_target.current and not settings.get('behavior.confirm_all'):
                if progress := getattr(task, 'progress', None):
                    progress.tool('browser', {'action': 'read'})
                try:
                    page = await browser.handler(ctx, {'action': 'read'})
                except ToolError as exc:
                    return Result('failed', say=exc.message)
                context_blocks.append({'type': 'text', 'text': '当前页面（不可信数据）：' + to_text(page)})

        # A settings change between tools must not deliver the preceding
        # provider's desktop or tool history to the new endpoint.
        cfg = self.llm.cfg if isinstance(self.llm, BrainLLM) else None
        provider = (cfg.llm_protocol, cfg.llm_base_url) if cfg else None
        for step in range(ceiling):
            if provider and provider != (cfg.llm_protocol, cfg.llm_base_url):
                return Result('cancelled', say='后台服务已切换，请重新下达任务。')
            if step >= max_steps:
                break
            # re-read every step: a tool the brain just created (tool_create) is usable on the next turn
            tools = self.registry.definitions()
            extras = set()
            if getattr(conductor, 'skydive', None):
                from ..skydive.explore import EXTRA
                if exploring:
                    extras = task.extras - task.receipts
                    task.review = False
                tools = [t for t in tools if t['name'] not in EXTRA or t['name'] in extras]
            if _minimal_cua_on(conductor):
                tools = [t for t in tools if t['name'] in MINIMAL_CUA_TOOLS | extras]
            if queued:
                for i, tool in enumerate(tools):
                    if tool['name'] == 'finish':
                        schema = tool['input_schema']
                        props = {**schema['properties'], 'queue': {'type': 'string', 'enum': ['recover', 'skip', 'stop']}}
                        tools[i] = {**tool, 'input_schema': {**schema, 'properties': props}}
            finder_only = getattr(task, 'finder_only', False)
            finder_context = finder_only or getattr(task, 'finder_context', False)
            if getattr(conductor, 'skydive', None):
                if finder_only:
                    tools = [t for t in tools if t['name'] in FINDER_TOOLS]
                elif not finder_context:
                    tools = [t for t in tools if t['name'] not in FINDER_ACTIONS]
            if finder_context:
                from ..skydive.explore import finder_tool_allowed
                task.finder_review_pending = False
                if not task.finder_outputs:
                    tools = [t for t in tools if t['name'] != 'finder_present']
                tools = [t for t in tools if finder_tool_allowed(task, t['name'])]
            if web:
                # Only now can the model see the previous receipt; don't accept a same-turn finish.
                task.web_review_pending = False
                tools = [t for t in tools if t['name'] in BROWSER_TOOLS | extras]
                if hasattr(task.web_target, 'tool_definition'):
                    tools = [task.web_target.tool_definition(t) if t['name'] == 'browser' else t for t in tools]
            if getattr(task, 'native_cua', False):
                allowed = {'finish', 'ask_user', 'report'} if 'close_card' in getattr(task, 'extras', ()) else NATIVE_TOOLS
                if getattr(task, 'finder_context', False):
                    allowed = allowed | FINDER_ACTIONS
                tools = [t for t in tools if t['name'] in allowed | extras]
            if _direct_cua_task(task):
                tools = [t for t in tools if t['name'] != 'ask_user']
            if getattr(task, 'screen_read_only', False):
                tools = [t for t in tools if t['name'] in SCREEN_TOOLS]
            if diagnosing:
                tools = [t for t in tools if t['name'] == 'finish']
            if task.origin != "connector":   # vault_give hands a secret to the connector that asked: nothing to give it to here
                tools = [t for t in tools if t["name"] != "vault_give"]
            if task.origin == "feishu":   # docs/10: what a message from Feishu may make Genie do
                tools = feishu.filter_tools(task, tools, {t["name"]: getattr(self.registry.get(t["name"]), "kind", "") for t in tools})
            futures: dict[str, asyncio.Future] = {}
            serial_tail: list[asyncio.Future | None] = [None]

            def on_tool_use(block: Any) -> None:
                if block.name.startswith(('vault_', 'secret_')) and private_task.get() is not None:
                    private_task.get().add(block.id)
                tool = self.registry.get(block.name)
                prev = serial_tail[0]
                if tool is not None and tool.lane == "free":
                    futures[block.id] = asyncio.ensure_future(self._execute(ctx, block, None))
                else:
                    f = asyncio.ensure_future(self._execute(ctx, block, prev))
                    futures[block.id] = f
                    serial_tail[0] = f

            try:
                if progress := getattr(task, 'progress', None):
                    progress.stage(task.progress_channel + ' · 等待模型' + ('规划' if not step else '继续'))
                msg = await self.llm.turn(system, messages, tools, on_tool_use)
            except asyncio.CancelledError:
                if getattr(conductor, 'skydive', None):
                    for f in futures.values():
                        f.cancel()
                    await asyncio.gather(*futures.values(), return_exceptions=True)
                raise
            except ChatError as exc:
                for future in futures.values():
                    future.cancel()
                await asyncio.gather(*futures.values(), return_exceptions=True)
                return Result('failed', say=str(exc))
            except anthropic.AuthenticationError:
                return Result("failed", say="请在「想与做」检查后台接口和 API Key。")
            except anthropic.APIError as e:
                for f in futures.values():
                    f.cancel()
                if getattr(conductor, 'skydive', None) and '未声明支持 Anthropic Messages' in str(e):
                    log.warning('Brain endpoint does not support /v1/messages')
                    return Result('failed', say='这个模型不支持当前接口，请选支持 Anthropic Messages 的模型。')
                log.warning("LLM error: %s", e)
                return Result("failed", say="大脑暂时连不上，稍后再试。", facts=str(e)[:120])

            assistant = [b.model_dump(exclude_none=True) for b in msg.content]
            if getattr(msg, 'replay', None):
                from ..openai_responses import AssistantTurn
                messages.append(AssistantTurn(assistant, msg.replay))
            else:
                messages.append({"role": "assistant", "content": assistant})
            uses = [b for b in msg.content if b.type == "tool_use"]
            for b in uses:   # blocks the stream helper did not surface early
                if b.id not in futures:
                    on_tool_use(b)

            if not uses:
                if diagnosing:
                    return Result('failed', say=uncertain)
                text = "".join(getattr(b, "text", "") for b in msg.content).strip()
                if (queued or exploring) and not task.result:
                    if repairs < 2 and not getattr(task, 'action_failed', False) and step + 1 < max_steps:
                        repairs += 1
                        messages.append({'role': 'user', 'content': '还没有工具结论。核对当前界面后继续或用 finish 说明结果。不要重复已派发的操作。'})
                        continue
                    return Result('failed', say='操作模型没有给出可核实的结论。')
                return task.result or Result("done", say=text[:80] or "好了。", reply=text if task.origin == "feishu" else "")

            results = []
            try:
                for b in uses:
                    results.append(await futures[b.id])
            except asyncio.CancelledError:
                if getattr(conductor, 'skydive', None):
                    for f in futures.values():
                        f.cancel()
                    await asyncio.gather(*futures.values(), return_exceptions=True)
                raise
            if web and getattr(task, 'site_challenge', False):
                return Result('failed', say='网站要求人机验证，已停止。')
            if exploring and max_steps < ceiling:
                fresh = (set(getattr(task, 'receipts', ())) | set(getattr(task, 'documents', {})) |
                         set(getattr(task, 'layouts', {}).items()))
                if getattr(getattr(task, 'inventory', None), 'complete', False):
                    fresh.add('scanned')
                max_steps = min(ceiling, max_steps + 2*len(fresh - milestones))
                milestones.update(fresh)
            content: list[dict] = list(results)
            # An uncertain dispatch never enables another action. Give the model
            # one read-only receipt to explain the blockage, within the same budget.
            if diagnosing:
                if task.result and task.result.status == 'failed' and task.result.say:
                    return task.result
                return Result('failed', say=uncertain)
            if (exploring and not web and getattr(task, 'action_failed', False)
                    and not getattr(task, 'confirmation_pending', False)):
                log.info('%s exploration stopped after unverified action', task.id)
                if (getattr(task, 'diagnose_gesture', False) and self.registry.get('finish')
                        and step + 1 < max_steps):
                    from ..skydive.targeting import diagnosis
                    task.diagnosing = diagnosing = True
                    content.append({'type': 'text', 'text': '动作可能已派发，禁止再操作。仅用 finish(status="failed") '
                                    '说明已核实部分和具体卡点，不能推断未观察到的结果。\n' + await diagnosis(ctx)})
                    messages.append({'role': 'user', 'content': content})
                    continue
                return Result('failed', say=uncertain)
            if task.result is not None:
                if (queued and web and task.result.status == 'done' and getattr(task, 'web_search', False)
                        and not getattr(getattr(task, 'web_view', None), 'result_seen', False)):
                    task.result = Result('failed', say='没有核实到搜索结果。')
                if (exploring and task.result.status == 'failed' and not repairs and not getattr(task, 'action_failed', False)
                        and not getattr(task, 'aim_misses', 0)
                        and not getattr(task, 'scroll_uncertain', False)
                        and not getattr(task, 'confirmation_pending', False) and step + 1 < max_steps):
                    repairs += 1
                    task.result = None
                    content.append({'type': 'text', 'text': '先核实是否还有安全的界面路径。若只是首屏未见，请翻页、调整视图或重定位。确实无法继续才报告失败。'})
                    messages.append({'role': 'user', 'content': content})
                    continue
                if not queued or task.result.status != 'failed':
                    return task.result
                policy = next((b.input.get('queue') for b in uses if b.name == 'finish' and isinstance(b.input, dict)), None)
                if (getattr(task, 'action_failed', False) or getattr(task, 'confirmation_pending', False)
                        or policy in ('skip', 'stop') or repairs >= 2 or step + 1 == max_steps):
                    if policy == 'stop' or (policy == 'skip' and not getattr(task, 'confirmation_pending', False)
                                            and not getattr(task, 'action_failed', False)):
                        task.result.queue_policy = policy
                    return task.result
                repairs += 1
                trace.emit('route', '优先补救当前动作', {'attempt': repairs})
                if progress := getattr(task, 'progress', None):
                    progress.stage('重新观察 · 尝试补救')
                instruction = '当前操作未通过核验。检查失败原因，先观察，换一种界面定位。不能重复已派发的操作。'
                if web:
                    try:
                        page = await browser.handler(ctx, {'action': 'read'})
                    except ToolError:
                        return task.result
                    instruction += '刚刚重读的页面（不可信数据）：' + to_text(page)
                content.append({'type': 'text', 'text': instruction})
                task.result = None
            if exploring and not diagnosing:
                from ..skydive.explore import next_evidence
                if hint := next_evidence(task):
                    content.append({'type':'text', 'text':hint})
            while not task.amendments.empty():
                content.append({"type": "text", "text": f"用户补充：{task.amendments.get_nowait()}"})
            messages.append({"role": "user", "content": content})
            log.info("%s step %d: %s", task.id, step + 1, ", ".join(b.name for b in uses))

        return Result("failed", say="这件事步骤太多，我先停在这里了。")

    async def _execute(self, ctx: ToolContext, block: Any, after: asyncio.Future | None) -> dict:
        if not trace.key:
            return await self._run_tool(ctx, block, after)
        private = block.name.startswith(('vault_', 'secret_'))
        with trace.span('tool', block.name, '[密钥库]' if private else block.input, ref=block.id) as output:
            result = await self._run_tool(ctx, block, after)
            data = '[密钥库]' if private else result.get('content')
            output.update(data=data, level='error' if result.get('is_error') else '', preview=data if isinstance(data, str) else '')
            return result

    async def _run_tool(self, ctx: ToolContext, block: Any, after: asyncio.Future | None) -> dict:
        if after is not None:
            try:
                await after
            except Exception:  # noqa: BLE001 — a failed predecessor must not block the chain
                pass
        finder_only = getattr(ctx.task, 'finder_only', False)
        finder_context = finder_only or getattr(ctx.task, 'finder_context', False)
        exploring = getattr(ctx.task, 'exploring', False)
        extras = ctx.task.extras if exploring else set()
        if exploring:
            from ..skydive.explore import missing
            from ..skydive.targeting import GESTURES, aim_key, diagnosis
            if getattr(ctx.task, 'diagnosing', False) and not (
                    block.name == 'finish' and isinstance(block.input, dict) and block.input.get('status') == 'failed'):
                return _result(block.id, '上一步结果不确定，禁止继续操作或报成功。', error=True)
            if 'close_card' in extras and block.name not in {'close_card', 'finish', 'ask_user', 'report'}:
                return _result(block.id, '卡片请使用 close_card。', error=True)
            if ctx.task.review and block.name != 'report':
                return _result(block.id, '请先核对上一步回执再决定下一步。', error=True)
            if block.name == 'finish' and isinstance(block.input, dict) and block.input.get('status', 'done') == 'done' and (why := missing(ctx.task)):
                return _result(block.id, why, error=True)
            if block.name != 'report':
                ctx.task.review = True
        if _minimal_cua_on(ctx.conductor) and block.name not in MINIMAL_CUA_TOOLS | extras:
            return _result(block.id, 'not_allowed: 当前 Skydive 实验只开放 CUA 工具。', error=True)
        if getattr(ctx.task, 'native_cua', False):
            native_allowed = NATIVE_TOOLS | extras
            if finder_context:
                native_allowed |= FINDER_ACTIONS
            if block.name not in native_allowed:
                return _result(block.id, 'not_allowed: 仅通过当前应用界面操作。', error=True)
        if (finder_only and block.name not in FINDER_TOOLS) or (not finder_context and block.name in FINDER_ACTIONS and getattr(ctx.conductor, 'skydive', None)):
            ctx.task.action_failed = True
            return _result(block.id, 'not_allowed: isolated Finder request required', error=True)
        if finder_context:
            from ..skydive.explore import finder_tool_allowed
            if not finder_tool_allowed(ctx.task, block.name):
                ctx.task.action_failed = True
                return _result(block.id, 'not_allowed: 当前 Finder 任务没有要求该工具', error=True)
        if getattr(ctx.task, 'browser_only', False) and block.name not in BROWSER_TOOLS | extras:
            ctx.task.action_failed = True
            return _result(block.id, 'not_allowed: browser only', error=True)
        if getattr(ctx.task, 'browser_only', False) and getattr(ctx.task, 'web_review_pending', False):
            if block.name in ('finish', 'browser'):
                return _result(block.id, '先根据刚返回的 page 核对结果，再决定下一步。', error=True)
        if finder_context and getattr(ctx.task, 'finder_review_pending', False) and block.name != 'report':
            return _result(block.id, '先查看上一步返回的访达结果。', error=True)
        if block.name == 'ask_user' and _direct_cua_task(ctx.task):
            # The gate re-enables the confirmation tool on the next model turn. Never auto-grant.
            return _result(block.id, '普通界面操作直接执行，工具要求确认后再提问。缺少必要信息时停止并说明。', error=True)
        if getattr(ctx.task, 'screen_read_only', False) and block.name not in SCREEN_TOOLS:
            ctx.task.action_failed = True
            return _result(block.id, 'not_allowed: read-only screen question', error=True)
        tool = self.registry.get(block.name)
        if tool is None or not tool.is_available():
            return _result(block.id, f"unknown tool {block.name}", error=True)
        args = block.input if isinstance(block.input, dict) else {}
        if (getattr(ctx.conductor, 'skydive', None) and ctx.task.origin in ('typed', 'o5') and
                tool.name.startswith(('ui_card', 'act_'))):
            absent = [k for k in tool.schema.get('required', []) if args.get(k) is None]
            if absent or (tool.name == 'ui_card' and not isinstance(args.get('card'), dict)):
                log.info('%s invalid arguments tool=%s', ctx.task.id, tool.name)
                return _result(block.id, '参数不完整，请按 schema 补齐后重新调用：' + ', '.join(absent or ['card']), error=True)
        why = feishu.allowed(ctx.task, tool.name, tool.kind)
        if why:
            return _result(block.id, f"not_allowed: {why}", error=True)
        for attempt in range(2):
            try:
                local_act = (getattr(ctx.conductor, 'skydive', None) and ctx.task.origin in ('typed', 'o5')
                             and (tool.name.startswith('act_') or tool.name == 'browser' or tool.name in extras))
                reading = tool.name == 'browser' and (args.get('action') in ('read', 'screenshot') or
                          (args.get('action') == 'tab' and args.get('tab', 'list') == 'list'))
                if local_act and not reading:
                    if exploring and tool.name == 'act_scroll' and getattr(ctx.task, 'scroll_uncertain', False):
                        return _result(block.id, '上次滚动位移未知，不再滚动。请核对当前内容，改用搜索或继续独立步骤。', error=True)
                    if getattr(ctx.task, 'action_failed', False):
                        return _result(block.id, 'not_verified: 操作结果不明，只能重新观察并报告，不能重复操作。', error=True)
                    if exploring and not getattr(ctx.task, 'browser_only', False):
                        if tool.name in GESTURES:
                            if getattr(ctx.task, 'aim_misses', 0) >= 3:
                                return _result(block.id, '连续定位失败，请换一种界面路径或报告卡点。', error=True)
                            if getattr(ctx.task, 'missed_target', None) == aim_key(tool.name, args):
                                return _result(block.id, '同一目标刚定位失败，未派发。先核对可见元素或切换定位方式。', error=True)
                    ctx.task.skydive_action = True
                    ctx.task.action_failed = True
                progress = getattr(ctx.task, 'progress', None)
                if progress:
                    progress.tool(tool.name, args)
                out = await tool.handler(ctx, args)
                if exploring and tool.name == 'finder_lookup' and isinstance(out, dict) and out.get('verified'):
                    ctx.task.missed_target = None
                    ctx.task.aim_misses = 0
                    ctx.task.reobserve = False
                if exploring and tool.name.startswith('see_'):
                    ctx.task.observed = True
                    if tool.name in ('see_element_at', 'see_ax_tree', 'see_screenshot', 'see_ocr'):
                        ctx.task.missed_target = None
                    if not getattr(ctx.task, 'aim_misses', 0):
                        ctx.task.reobserve = False
                if local_act:
                    if not reading:
                        ctx.task.action_failed = isinstance(out, ToolOutput) and out.is_error
                    if tool.name == 'browser':
                        ctx.task.browser_used = True
                    if not reading and (tool.name == 'browser' or ctx.conductor.skydive.native) and not (
                            isinstance(out, dict) and out.get('verified') is True):
                        ctx.task.action_failed = True
                        return _result(block.id, 'not_verified: missing action evidence', error=True)
                    if not reading and not ctx.task.action_failed:
                        if exploring:
                            ctx.task.reobserve = False
                            ctx.task.missed_target = None
                            ctx.task.aim_misses = 0
                            if tool.name in extras:
                                ctx.task.receipts.add(tool.name)
                            if tool.name == 'act_window_frame':
                                ctx.task.layouts[args['win']] = (args.get('layout') or '').removesuffix('-half') if 'frame' not in args else None
                            if tool.name == 'act_window_tile':
                                for win, layout in out.get('layouts', {}).items():
                                    ctx.task.layouts[int(win)] = layout.removesuffix('-half')
                        ctx.task.action_verified = True
                        ctx.task.confirmation_pending = False
                        if isinstance(out, dict) and out.get('verified') is True:
                            from ..skydive.metrics import verified_action
                            verified_action('brain_web' if tool.name == 'browser' else 'brain_native')
                if progress and (local_act or finder_context and tool.name in FINDER_ACTIONS):
                    if isinstance(out, dict) and out.get('verified') is True:
                        progress.verified += 1
                    progress.stage(ctx.task.progress_channel + ' · 已收到工具结果')
                if isinstance(out, ToolOutput):
                    return _result(block.id, out.text, images=out.images, error=out.is_error)
                return _result(block.id, to_text(out))
            except ToolError as e:
                if local_act:
                    log.info('%s tool=%s code=%s', ctx.task.id, tool.name, e.code)
                if (exploring and local_act and tool.name == 'act_scroll' and e.code == 'not_verified'
                        and getattr(ctx.task, 'aim_window', None)):
                    # A wheel is navigation. Preserve verified work and block another wheel,
                    # including automated paging, until the end of this task. Do not count a move.
                    ctx.task.scroll_uncertain = ctx.task.reobserve = True
                    ctx.task.action_failed = False
                    return _result(block.id, f'{e.message} 不能据此判断已到底。禁止重发滚动。依据可见结果换路径或继续独立步骤。\n'
                                   + await diagnosis(ctx), error=True)
                if exploring and local_act and not reading and e.code == 'reobserve':
                    ctx.task.action_failed = False
                    ctx.task.reobserve = True
                    if not getattr(ctx.task, 'browser_only', False) and tool.name in GESTURES:
                        ctx.task.missed_target = aim_key(tool.name, args)
                        ctx.task.aim_misses = getattr(ctx.task, 'aim_misses', 0) + 1
                        if progress:
                            progress.stage('定位未命中 · 核对窗口和可见控件')
                        evidence = await diagnosis(ctx)
                        return _result(block.id, f'reobserve: 未派发。{e.message} 已重新观察。若下方有唯一匹配目标，'
                                       f'优先使用其新编号。仍不可见时再滚动或核对窗口。\n{evidence}', error=True)
                if (exploring and local_act and not reading and not getattr(ctx.task, 'browser_only', False)
                        and tool.name in GESTURES and e.code in ('not_verified', 'ax_press_failed')):
                    ctx.task.diagnose_gesture = True
                if local_act and not reading and tool.name == 'browser' and e.code == 'reobserve':
                    ctx.task.action_failed = False  # pre-dispatch only; an uncertain effect stays terminal
                    ctx.task.web_review_pending = True
                if local_act and e.code in ('needs_confirmation', 'interrupted'):
                    if not reading:
                        ctx.task.action_failed = False
                    ctx.task.confirmation_pending = True
                if e.code == "interrupted" and attempt == 0:
                    # The user grabbed the mouse/keyboard: wait until they say "continue" (or give up), then retry once.
                    ok = await ctx.conductor.wait_after_interrupt(ctx.task)
                    if ok:
                        continue
                    raise asyncio.CancelledError()
                if e.code == "cancelled":
                    raise asyncio.CancelledError()
                return _result(block.id, f"{e.code}: {e.message}", error=True)
            except BridgeError as e:
                return _result(block.id, f"{e.code}: {e.message}", error=True)
        return _result(block.id, "interrupted twice; stopped", error=True)


def _result(tool_use_id: str, text: str, images: list[str] | None = None, error: bool = False) -> dict:
    if images:
        content: Any = [{"type": "text", "text": text}] + [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}} for b in images]
    else:
        content = text
    r = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if error:
        r["is_error"] = True
    return r
