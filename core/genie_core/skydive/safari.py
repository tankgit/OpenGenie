"""Task-local Safari search, through a new private window and its web area only."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit

from ..bridge import BridgeError
from . import native
from .browser import BrowserError, SiteChallenge, StaleControl, entry_url
from .gate import DENY_TEXT, RISKY_NAME

# Never let page content select an arbitrary form or destination. Entry URLs given
# by the user can be viewed, but only public search landing pages accept input.
_SITES = {'baidu.com': r'百度|baidu', 'google.com': r'谷歌|google', 'bing.com': r'必应|bing'}
_CHALLENGE = re.compile(r'人机验证|安全验证|请完成验证|验证码|verify you are human|unusual traffic|captcha', re.I)


class Safari:
    visible = True
    label = 'Safari 无痕窗口'
    private_search = True

    def __init__(self, bridge, request):
        self.bridge = bridge
        self.request = request
        self.current = self.launch = self.origin = None
        self.typed = None
        self.submitted = False

    def tool_definition(self, tool):
        schema = tool['input_schema']
        if self.submitted:
            actions = ['read']
        elif self.typed:
            actions = ['read', 'click']
        else:
            actions = ['type', 'read'] if self.current else ['open']
        props = {**schema['properties'], 'action': {'type': 'string', 'enum': actions}}
        return {
            **tool,
            'description': '只操作本次 Safari 无痕窗口。打开首页，填搜索词，点击搜索按钮。page 含最新结果。',
            'input_schema': {**schema, 'properties': props},
        }

    async def _call(self, action, **args):
        try:
            return await self.bridge.call('act.safari', action=action, window=self.current, **args)
        except BridgeError as exc:
            if exc.code in ('cancelled', 'interrupted', 'halted'):
                raise asyncio.CancelledError() from exc
            if exc.code == 'stale':
                raise StaleControl('Safari 搜索控件变化。') from exc
            if exc.code == 'loading' and action == 'read':
                return None
            raise BrowserError('未能核实 Safari 无痕窗口中的操作。') from exc

    async def _read(self, *, previous=None):
        if not self.current:
            raise StaleControl('请先用 open 打开指定网站首页。')
        for _ in range(28):
            page = await self._call('read')
            if page:
                url = urlsplit(page['url'])
                if _CHALLENGE.search(page.get('title', '') + ' ' + page.get('text', '')[:250]) or url.path.startswith(
                    '/sorry/'
                ):
                    raise SiteChallenge('Safari 页面要求人机验证，请自行处理。')
                if (url.hostname or '').removeprefix('www.') != self.origin:
                    raise BrowserError('Safari 页面跳转到其他站点，已停止。')
                if page.get('ready') and (not previous or (previous != page['url'] and page.get('headings'))):
                    return page
            await asyncio.sleep(0.12)
        raise BrowserError(
            'Safari 搜索后没有读到结果标题，未重复提交。' if previous else '未在 Safari 的目标窗口中看到预期页面。'
        )

    async def call(self, action, *, url='', selector='', text='', expected_tab=None, expected_control=None, **_):
        if expected_tab and expected_tab != self.current:
            raise BrowserError('Safari 窗口已改变。')
        if action == 'open':
            if self.current or not entry_url(url, self.request):
                raise StaleControl('只能打开一次指定网站。')
            addr = urlsplit(url)
            self.origin = addr.hostname.removeprefix('www.')
            explicit = url in re.findall(r'https?://[^\s，。；！？「」“”<>]+', self.request, re.I)
            if not explicit and not (
                self.origin in _SITES
                and addr.scheme == 'https'
                and addr.port in (None, 443)
                and re.search(_SITES[self.origin], self.request, re.I)
            ):
                raise StaleControl('请打开用户指定的网站首页。')
            if not self.launch:
                self.launch = await native.launch(self.bridge, 'Safari')
            if self.launch.get('bundle') != 'com.apple.Safari':
                raise BrowserError('前台应用不是 Safari。')
            receipt = await self._call('open', pid=self.launch['pid'], url=url)
            if not receipt.get('dispatched') or not receipt.get('window'):
                raise BrowserError('没能打开 Safari 无痕窗口。')
            self.current = receipt['window']
            await self._read()
            return {'verified': True}
        if action == 'read':
            return await self._read()
        if action not in ('type', 'click') or not expected_control or self.submitted:
            raise StaleControl('Safari 只支持 open、read、type 和点击搜索按钮。已提交后只能 read。')
        page = await self._read()
        addr = urlsplit(page['url'])
        if (
            self.origin not in _SITES
            or addr.scheme != 'https'
            or addr.port not in (None, 443)
            or addr.path not in ('', '/')
            or addr.query
            or addr.fragment
        ):
            raise BrowserError('只允许在指定搜索引擎的安全首页操作搜索框。')
        controls = [
            c
            for c in page['controls']
            if c['selector'] == selector and (page['url'], c['role'], c['label']) == expected_control
        ]
        if len(controls) != 1:
            raise StaleControl('Safari 搜索控件已改变。')
        if action == 'type':
            if (
                self.typed
                or expected_control[1] != 'search'
                or not isinstance(text, str)
                or not text.strip()
                or len(text) > 120
                or not text.isprintable()
                or DENY_TEXT.search(text)
                or not re.search('搜索|搜一下|查找|搜新闻', self.request)
                or not all(word.casefold() in self.request.casefold() for word in text.split())
            ):
                raise StaleControl('请用用户原话中的搜索词，且仅填写一次。')
            receipt = await self._call('type', url=page['url'], selector=selector, text=text)
            if receipt.get('verified') is not True:
                raise BrowserError('没有核实 Safari 搜索词。')
            self.typed = (selector, text)
            return receipt
        if not self.typed or expected_control[1] != 'button' or RISKY_NAME.search(expected_control[2]):
            raise StaleControl('需要先核对搜索框和搜索按钮。')
        field, query = self.typed
        receipt = await self._call('click', url=page['url'], selector=selector, field=field, text=query)
        self.submitted = True
        if not receipt.get('dispatched'):
            raise BrowserError('Safari 搜索未返回回执。')
        await self._read(previous=page['url'])
        return {'verified': True, 'via': 'navigation'}
