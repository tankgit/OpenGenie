"""Native target recovery without a desktop. --live-model uses synthetic observations only."""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core import settings
from genie_core.brain import Brain, BrainLLM
from genie_core.bridge import BridgeError
from genie_core.skydive import FastLane, explore, targeting, verify
from genie_core.skydive.executor import Step, frame_from_status
from genie_core.skydive.planner import ax_prompt_lines, parse_ax_table, shot_frame
from genie_core.tasks import Task
from genie_core.tools import Registry, ToolError, coord, desktop


DISPLAYS = [{'frame': [0, 0, 1512, 982], 'scale': 2}, {'frame': [-507, -1440, 2560, 1440], 'scale': 1}]
CLICK = {'target': {'el': 'el_7'}}
RELOCATED = {'target': {'el': 'el_9'}}


class ListBridge:
    """The initial row scrolls out before click. A different row now has the same function."""
    def __init__(self, scenario='relocate'):
        self.scenario = scenario
        self.window = {'win': 42, 'frame': [-459, -1376, 920, 464], 'title': '课程列表'}
        self.status = {'pointer': [412, 192], 'displays': DISPLAYS, 'hands': True}
        self.acts, self.reads = [], 0
        self.dispatched = False
        self.expected = [-85, -1210]
        self.lines = ['[el_7] AXButton "展开课程大纲" (-210,-1300 250×40)']

    def fire(self, *args, **kwargs):
        pass

    async def call(self, method, **params):
        if method == 'sys.status':
            return self.status
        if method == 'see.frontmost':
            return {'app': '课程', 'pid': 77, 'window': self.window}
        if method == 'see.windows':
            return {'windows': [dict(self.window, app='课程')]}
        if method == 'see.ax_tree':
            assert params.get('skydive_visible') is True
            self.reads += 1
            if self.reads > 1:
                self.lines = ['[el_9] AXButton "展开课程大纲" (-210,-1230 250×40)']
            if self.dispatched and self.scenario == 'delayed' and self.reads >= 4:
                self.lines = ['[el_9] AXButton "折叠课程大纲" (-210,-1230 250×40)']
            return {'lines': self.lines, 'count': len(self.lines)}
        if method == 'see.screenshot':
            return dict(jpeg_b64=f'changed-{self.reads}', rect=DISPLAYS[1]['frame'], pixels=[1280, 720], cursor_hidden=True)
        if method == 'see.describe':
            el = params['target']['el']
            return {'pid': 77, 'el': el, 'role': 'AXButton', 'label': '展开课程大纲',
                    'frame': [-210, -1520 if el == 'el_7' else -1230, 250, 40], 'viewport': [-300, -1340, 600, 350]}
        if method == 'see.element_at':
            point = params.get('point') or self.status['pointer']
            valid = -210 <= point[0] < 40 and -1230 <= point[1] < -1190
            return {'pid': 77, 'el': 'el_9', 'window': {'win': 42 if valid and self.scenario != 'covered' else 98},
                    'label': '展开课程大纲', 'role': 'AXButton', 'point': point}
        if method in ('act.click', 'act.skydive.press', 'act.scroll'):
            self.acts.append((method, params))
            if method == 'act.skydive.press':
                if self.scenario == 'unsupported':
                    raise BridgeError('ax_press_unsupported', 'No action')
                if self.scenario == 'press_failed':
                    raise BridgeError('ax_press_failed', 'Effect unknown')
            if self.scenario == 'moved':
                raise BridgeError('stale', 'target_moved not found')
            self.dispatched = True
            if method == 'act.scroll' or self.scenario in ('uncertain', 'delayed'):
                return {'ok': True}
            assert params.get('expected_win') == 42 or method == 'act.skydive.press'
            assert params['target'] == RELOCATED['target'] or params.get('expected_point') == self.expected
            return {'ok': True, 'verified': True, 'observed': {'label': '折叠课程大纲'}}
        raise BridgeError('unavailable', '模拟环境不支持此工具')


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.outputs = []

    async def turn(self, system, messages, tools, on_tool_use):
        self.outputs.append((messages[-1]['content'], {tool['name'] for tool in tools}))
        name, args = self.steps.pop(0)
        data = dict(type='tool_use', name=name, input=args, id=str(len(self.outputs)))
        item = SimpleNamespace(**data, model_dump=lambda **_: data)
        on_tool_use(item)
        return SimpleNamespace(content=[item])


async def run_case(bridge, llm):
    available = Registry()
    desktop.register(available)
    coord.register(available)
    # No connectors, real desktop, external actions or private prompt material in this replay.
    registry = Registry()
    for name in ('act_press', 'act_click', 'act_scroll', 'see_windows', 'see_frontmost', 'see_element_at', 'see_ax_tree', 'finish'):
        registry.add(available.get(name))
    c = SimpleNamespace(bridge=bridge, skydive=FastLane(bridge, native=True, record_metrics=False))
    text = ('展开课程大纲' if bridge.scenario in ('unsupported', 'press_failed') else
            '请用鼠标点击当前窗口的“展开课程大纲”按钮。')
    task = Task('target', text, origin='o5')
    task.exploring = task.native_cua = task.skydive_action = task.skydive_mutation = True
    task.browser_only = task.finder_context = False
    explore.prepare(task, None)
    with patch.object(settings, 'get', side_effect=lambda k: k == 'behavior.act_directly'):
        return await Brain(llm, registry, '你是桌面助手，只使用提供的工具。', max_steps=7).run(
            task, c, await explore.initial_view(bridge, task))


class TargetTests(unittest.IsolatedAsyncioTestCase):
    async def test_stale_target_new_evidence_single_dispatch(self):
        b = ListBridge()
        model = Script(('act_click', CLICK), ('act_click', CLICK), ('act_click', RELOCATED), ('finish', {'status':'done'}))
        result = await run_case(b, model)
        self.assertEqual(result.status, 'done')
        self.assertEqual(len(b.acts), 1)
        self.assertEqual(b.acts[0][1]['expected_point'], b.expected)
        feedback = model.outputs[1][0][0]['content']
        for s in ('上方', '未派发', 'el_9', 'pointer', '-1440'):
            self.assertIn(s, feedback)
        self.assertIn('同一目标', model.outputs[2][0][0]['content'])

    async def test_miss_then_unrelated_read_does_not_prove_success(self):
        b = ListBridge('covered')
        model = Script(('act_click', RELOCATED), ('see_frontmost', {}), ('finish', {'status':'done'}),
                       ('finish', {'status':'failed','say':'另一个窗口遮挡了目标。'}))
        result = await run_case(b, model)
        self.assertEqual(result.status, 'failed')
        self.assertIn('实际命中窗口 98', model.outputs[1][0][0]['content'])
        self.assertFalse(b.acts)

    async def test_unknown_effect_cannot_repeat_or_claim_success(self):
        for next_step in [('act_click', RELOCATED), ('finish', {'status':'done'}), ('finish', {'status':'failed','say':'未能确认展开。'})]:
            b = ListBridge('uncertain')
            model = Script(('act_click', RELOCATED), next_step)
            result = await run_case(b, model)
            self.assertEqual(result.status, 'failed')
            self.assertEqual(len(b.acts), 1)
            self.assertEqual(model.outputs[1][1], {'finish'})
            self.assertIn('禁止再操作', str(model.outputs[1][0]))

    async def test_delayed_response_verified_by_read_not_retry(self):
        b = ListBridge('delayed')
        model = Script(('act_click', RELOCATED), ('finish', {'status':'done'}))
        self.assertEqual((await run_case(b, model)).status, 'done')
        self.assertEqual(len(b.acts), 1)
        self.assertEqual(b.reads, 4)

    async def test_scroll_unrelated_change_is_not_evidence(self):
        b = ListBridge()
        model = Script(('act_scroll', {**RELOCATED, 'dy': -300}), ('finish', {'status':'failed','say':'未能核实滚动。'}))
        self.assertEqual((await run_case(b, model)).status, 'failed')
        self.assertIn('不能据此判断已到底', str(model.outputs[1][0]))
        self.assertEqual(len(b.acts), 1)
        self.assertEqual(b.acts[0][1]['expected_win'], 42)

    async def test_reject_stale_point_before_glide(self):
        b = ListBridge()
        front = {'pid': 77, 'window': {'win': 42, 'frame': [48,97,920,464]}}
        for point in ([413.5,-114.5], [float('nan'), 110], [968,300], [1], [-20,4]):
            with self.assertRaises(ToolError) as err:
                await targeting.locate(b, front, 'act.click', {'target':{'point': point}})
            self.assertEqual(err.exception.code, 'reobserve')
        self.assertFalse(b.acts)

    async def test_stale_during_preview_not_sent(self):
        b = ListBridge('moved')
        model = Script(('act_click', RELOCATED), ('finish', {'status':'failed','say':'窗口已移动。'}))
        self.assertEqual((await run_case(b, model)).status, 'failed')
        self.assertIn('预览期间', str(model.outputs[1][0]))
        self.assertFalse(b.dispatched)

    async def test_stale_during_readback_never_allows_a_second_click(self):
        b = ListBridge('uncertain')
        original = b.call
        async def simulate(method, **params):
            if method == 'see.frontmost' and b.dispatched:
                raise BridgeError('stale', 'window disappeared')
            return await original(method, **params)
        b.call = simulate
        model = Script(('act_click', RELOCATED), ('act_click', RELOCATED))
        self.assertEqual((await run_case(b, model)).status, 'failed')
        self.assertEqual(len(b.acts), 1)

    async def test_change_method_only_when_press_was_not_issued(self):
        b = ListBridge('unsupported')
        model = Script(('act_press', RELOCATED), ('act_click', RELOCATED), ('finish', {'status':'done'}))
        self.assertEqual((await run_case(b, model)).status, 'done')
        self.assertIn('不支持辅助功能按下', str(model.outputs[1][0]))
        self.assertEqual([m for m, _ in b.acts], ['act.skydive.press','act.click'])
        b = ListBridge('press_failed')
        model = Script(('act_press', RELOCATED), ('act_click', RELOCATED))
        self.assertEqual((await run_case(b, model)).status, 'failed')
        self.assertEqual([m for m, _ in b.acts], ['act.skydive.press'])

    async def test_offscreen_row_with_a_valid_coordinate_on_other_display(self):
        b = ListBridge()
        front = {'pid':77, 'window':{'win':42,'frame':[48,97,920,464]}}
        for y in (-124.5, 110):  # other display, then clipped by the toolbar inside the window
            async def describe(method, **kw):
                self.assertEqual(method, 'see.describe')
                return {'pid':77,'frame':[268,y,291,20],'viewport':[242,149,726,384]}
            b.call = describe
            with self.assertRaisesRegex(ToolError, '上方'):
                await targeting.locate(b, front, 'act.click', CLICK)
        self.assertFalse(b.acts)

    async def test_planner_corrects_only_pre_dispatch_miss(self):
        from skydive_mvp_test import FakeBridge, FakeLLM
        for code, second, expected in [('stale', 'click 250 100', 'done'), ('stale', 'click 100 100', 'failed'),
                                       ('stale', '', 'failed'), ('not_verified', 'click 250 100', 'failed')]:
            b = FakeBridge(app='课程')
            original = b.call
            async def simulate(method, **params):
                if method == 'see.frontmost':
                    return {'app':'课程', 'pid':77, 'window':{'win':42, 'frame':[0,0,1440,900]}}
                if method == 'see.element_at':
                    return {'pid':77, 'window':{'win':42}}
                if method == 'act.click':
                    b.calls.append((method,params))
                    if len(b.acts()) == 1:
                        raise BridgeError(code, 'target_moved')
                    return {'ok':True, 'verified':True}
                return await original(method,**params)
            b.call = simulate
            model = FakeLLM(['click 100 100\ndone ""\n']).turn([second+'\ndone ""\n'])
            lane = FastLane(b, native=True, planner=True, llm=model, record_metrics=False)
            out = await lane.try_text('点击蓝色按钮')
            self.assertEqual(out.status, expected, (code,second,out))
            self.assertEqual(len(b.acts()), 2 if expected=='done' else 1)
            self.assertEqual(len(model.seen), 2 if code=='stale' else 1)
            if code=='stale':
                self.assertIn('NOT sent', str(model.seen[1][1][-1]))

    async def test_screenshot_pixel_point_maps_to_global_window_point(self):
        b = ListBridge()
        task = Task('pixel', '点击截图里的按钮', origin='o5')
        task._last_screenshot_frame = {'rect': [-507, -1440, 2560, 1440], 'pixels': [1280, 720]}
        ctx = SimpleNamespace(task=task, bridge=b)
        # Global target [-85,-1210] is image pixel [211,115].
        params = {'target': {'point': [211, 115]}}
        await targeting.normalize_screenshot_point(ctx, params)
        self.assertEqual(params['target']['point'], [-85.0, -1210.0])

    async def test_window_crop_pixels_are_not_mistaken_for_global_points(self):
        class CropBridge:
            async def call(self, method, **params):
                if method == 'see.frontmost':
                    return {'app': 'Feishu', 'pid': 77,
                            'window': {'win': 42, 'frame': [138, 84, 1316, 749]}}
                if method == 'see.element_at':
                    point = params['point']
                    return {'pid': 77, 'window': {'win': 42}, 'point': point}
                raise AssertionError(method)

        task = Task('crop', '点击窗口里的按钮', origin='o5')
        task.exploring = True
        task._last_screenshot_frame = {'rect': [138, 84, 1316, 749], 'pixels': [1280, 729]}
        ctx = SimpleNamespace(task=task, bridge=CropBridge())
        params = {'target': {'point': [200, 200]}}
        await targeting.normalize_screenshot_point(ctx, params)
        self.assertAlmostEqual(params['target']['point'][0], 343.625, places=2)
        self.assertAlmostEqual(params['target']['point'][1], 289.487, places=2)

    async def test_known_global_point_is_not_remapped_as_image_pixel(self):
        b = ListBridge()
        task = Task('global', '核对当前落点', origin='o5')
        task._last_screenshot_frame = {'rect': [0, 0, 1512, 982], 'pixels': [1280, 831]}
        task._known_global_points = [(211.0, 115.0)]
        ctx = SimpleNamespace(task=task, bridge=b)
        params = {'target': {'point': [211, 115]}}
        await targeting.normalize_screenshot_point(ctx, params)
        self.assertEqual(params['target']['point'], [211, 115])

    def test_negative_origin_and_independent_scaling(self):
        shot = {'rect':[-507,-1440,2560,1440], 'pixels':[1280,720]}
        fr = shot_frame(shot, {'pointer':[-93,-1280]})
        self.assertEqual(fr.pointer, (207,80))
        self.assertEqual(fr.px_to_point(*fr.pointer), [-93,-1280])
        table = parse_ax_table(['[el_50] AXButton "展开" (-113,-1290 40×20)'])
        self.assertIn('center=(207,80)', ax_prompt_lines(table,fr))
        self.assertEqual(frame_from_status({'displays':DISPLAYS[::-1], 'pointer':[10,0]}).origin, (0,0))
        self.assertEqual(FastLane._display_rect_for_front({'window':{'frame':[-459,-1376,920,464]}},
                                                         {'displays':DISPLAYS}), shot['rect'])
        rounded = shot_frame({'rect':[0,0,1512,982], 'pixels':[1280,831]})
        self.assertEqual(rounded.px_to_point(640,415.5), [756,491])

    def test_local_scroll_requires_two_rows_same_direction(self):
        def look(left, shift, win=42):
            return {'native':True, 'front':{'pid':77,'window':{'win':win, 'frame':[-459,-1376,920,464]}},
                    'status':{'pointer':[-100,-1200]}, 'rows':[
                        f'[el_{i}] AXStaticText "{i}" ({left},{i*40-1300+shift} 220×22)' for i in range(1,4)]}
        step = Step('scroll','scroll','done',call=('act.scroll',{'target':{'point':[-100,-1200]},'dy':-50}))
        self.assertTrue(verify.effect(look(-180,0), look(-180,-50), step))
        for left, shift, win in [(-180, 50, 42), (-180, 0, 42), (-420, -50, 42), (-180, -50, 43)]:
            self.assertFalse(verify.effect(look(left,0), look(left,shift,win), step))


async def live_model():
    from genie_core.config import load
    cfg = load()
    if not cfg.has_llm:
        raise SystemExit('No configured Brain')
    real = BrainLLM(cfg)
    try:
        for scenario in ('relocate','uncertain'):
            bridge = ListBridge(scenario)
            names = []
            async def turn(system, messages, tools, on_tool_use):
                msg = await real.turn(system, messages, tools, on_tool_use)
                names.append([x.name for x in msg.content if x.type == 'tool_use'])
                return msg
            result = await run_case(bridge, SimpleNamespace(turn=turn))
            print(json.dumps(dict(scenario=scenario,status=result.status,tools=names,
                                  dispatches=len(bridge.acts), readings=bridge.reads)), flush=True)
            if result.status != ('done' if scenario=='relocate' else 'failed') or [m for m,_ in bridge.acts] != ['act.click']:
                raise SystemExit('Unexpected recovery result')
    finally:
        await real.client.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--live-model']:
        asyncio.run(live_model())
    else:
        unittest.main()
