"""Realtime full-duplex client. Hosted endpoints and the self-hosted server
use different session.init payloads. Legacy discovery is limited to explicit gateways.

- up:   session.init{payload} · input.append{input:{input_id, sample_rate, audio_base64, video_frames?}}
        input.tool_result{tool_call_id, content} · input.standalone_event{event_id, content} · session.close
- down: session.created · response.unit.started · response.spoken.delta{steps, audio(24 kHz f32)} ·
        response.spoken.end · response.tool_call.done · response.unit.committed · session.closed · error
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
import logging
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from ..config import REPO
from ..debug import trace

log = logging.getLogger("genie.o5")

INPUT_RATE = 16000
OUTPUT_RATE = 24000

# Training-aligned shell segment ("sysalign" layout: [shell, ref_audio, task]).
SHELL = ("扮演一个具有以上声音特征的助手。请认真、高质量地回复用户的问题。请用高自然度的方式和用户聊天。"
         "你处于双工 Agent 模式：可以一边听、一边说；可以在 non_spoken_slot 中并行地思考与工具调用，"
         "并在 input_event_slot 中接收工具返回结果。你是 OpenGenie。\n")

DELEGATE_TOOL = {
    "type": "function",
    "function": {
        "name": "delegate_task",
        "description": "把需要看清屏幕细节、操作电脑（点击、输入、打开应用、移动窗口）、查资料、整理总结、或在屏幕上展示结果的事交给后台大脑去做。"
                       "task 用一句话写清用户要什么、指的是什么。也用来管记忆：查（“查记忆：要查的事”）、记（“记住：要记的事”）、改（“改记忆：改正后的完整说法”）、删（“忘掉：要忘的事”），这几种会立刻返回。",
        "parameters": {
            "type": "object",
            "properties": {"task": {"type": "string", "description": "一句话任务，不超过 20 字，包含指代对象"}},
            "required": ["task"],
        },
    },
}


LIVEPILOT_DELEGATE_TOOL = {
    "type": "function",
    "function": {
        "name": "delegate_task",
        "description": "把已经听清的一个语义步骤及时交给后台电脑操作员，也用来管理后台任务队列（暂停、继续、删除、插队、修改）。"
                       "用户还在说后续步骤时也先委派已完成的当前步骤。",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "enum": ["new", "replace", "stop", "skip", "also",
                                                   "pause", "resume", "drop", "front", "edit"],
                        "description": "new 排队新任务；replace 改主意（取消当前并执行新目标）；stop 全部停止；skip 跳过当前；"
                                       "also 给当前任务补充要求；pause 暂停队列；resume 继续队列；drop 删除某条排队任务；"
                                       "front 把某条排队任务插到最前；edit 修改某条排队任务的目标"},
                "task": {"type": "string", "description": "当前一步的完整目标，保留对象、数量、范围、目录、搜索词、输入内容及展示或朗读要求。"
                                                           "edit 时写修改后的新目标"},
                "id": {"type": "integer", "description": "队列条目编号（drop / front / edit 用，来自后台返回的 queue）"}
            },
            "required": ["cmd"]
        }
    }
}


CUA_ACTION_TOOL = {
    "type": "function",
    "function": {
        "name": "cua_action",
        "description": "低延迟原子电脑动作。只有打开 Finder、Chrome、Safari、QQ音乐、计算器或备忘录、滚动、切换或新建标签页、返回和刷新才用这个工具。打开网站、进入目录、点击网页或未知控件、输入、搜索、读取结果、保存到备忘录和跨应用任务一律用 delegate_task，不能为了凑一个原子动作而调用 cua_action。用户仍在讲话时，只要一个低风险动作已经听清就立即调用，一次只做一步。Chrome 只能作为 open_app。复杂任务继续用 delegate_task。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": [
                    "open_app", "scroll", "new_tab", "next_tab",
                    "previous_tab", "back", "reload"
                ]},
                "target": {"type": "string", "description": "按 action 填写明确目标。open_app 只能填 Finder、Chrome、Safari、QQ音乐、计算器或备忘录"},
                "direction": {"type": "string", "enum": ["up", "down"], "description": "scroll 的方向"},
                "distance": {"type": "string", "enum": ["bit", "page"], "description": "scroll 的幅度，默认 bit"}
            },
            "required": ["action"]
        }
    }
}


def front_tools() -> list[dict]:
    """Keep the registered tool name/schema; do not change the shared toolbox definition."""
    from ..skydive.addendum import ATOMIC_RULE, front_action_tool_on, skydive_on
    from ..settings import chat_only

    if chat_only():
        return []
    if not skydive_on():
        return [DELEGATE_TOOL]
    from ..skydive.addendum import livepilot_front_on, speech_state_on
    if livepilot_front_on():
        if speech_state_on():
            from copy import deepcopy
            tool = deepcopy(LIVEPILOT_DELEGATE_TOOL)
            cmd = tool['function']['parameters']['properties']['cmd']
            cmd['enum'].append('preference')
            cmd['description'] += '；preference 仅转交用户明确更改助手回复方式的原话，不是桌面步骤'
            return [tool]
        return [LIVEPILOT_DELEGATE_TOOL]
    from ..settings import cua_mode
    from ..skydive.addendum import DIRECT_RULE, EXPLORE_RULE
    mode = cua_mode()
    fn = DELEGATE_TOOL['function']
    if mode == 'front':
        delegate = {**DELEGATE_TOOL, 'function': {**fn, 'description': DIRECT_RULE}}
    else:
        description = fn['description'].replace('把需要看清屏幕细节、',
            '当前画面能看清就直接回答，不调用工具。仅把需要重新截图或精确核对细节、')
        description = description.replace(
            'task 用一句话写清用户要什么、指的是什么。',
            'task 用一句话写清用户要什么、指的是什么。Skydive 下保留跨应用边界、网站名、搜索词、目录和后续步骤，不要为了变短而丢信息。')
        delegate = {**DELEGATE_TOOL, 'function': {**fn, 'description': (EXPLORE_RULE if mode == 'explore' else ATOMIC_RULE) + description}}
    return [delegate, CUA_ACTION_TOOL] if front_action_tool_on() else [delegate]


class O5Error(Exception):
    pass


class GatewayError(O5Error):
    """User-facing gateway failure with no server-provided text or credentials."""


def session_error(event: dict, token: str) -> O5Error:
    """Redact before clipping. Even rejected settings probes may use an unsaved key."""
    raw = json.dumps(event, ensure_ascii=False)
    if token:
        for secret in (json.dumps(token, ensure_ascii=False)[1:-1], quote_plus(token)):
            raw = raw.replace(secret, '***')
    return O5Error(raw[:400])


def connection_hint(exc: Exception) -> str:
    """Actionable diagnostics shared by the live front and the settings probe."""
    code = getattr(getattr(exc, 'response', None), 'status_code', None) or getattr(exc, 'code', None)
    if isinstance(exc, GatewayError):
        return str(exc)
    if code == 401:
        return '语音接口拒绝了 API Key（401），请检查密钥'
    if any(s in str(exc) for s in ('invalid_token', 'invalid_api_key', 'unauthorized')):
        return '语音接口拒绝了 API Key，请检查密钥'
    if code == 403:
        return '当前 API Key 无权访问这个语音接口（403）'
    if code == 404 or 'unknown_pool' in str(exc):
        reason = '404' if code == 404 else 'unknown_pool'
        return f'找不到可用的语音端点（{reason}），请核对实时接口地址和 API Key 的访问权限'
    return ''


@dataclass
class O5Config:
    url: str
    token: str = field(repr=False)
    mode: str = "omni"                 # omni = audio + one screen frame per unit; audio = ears only
    voice: Path | None = None          # TTS prompt audio (Genie's voice)
    ref_audio: Path | None = None      # system reference audio (training-aligned)
    profile_id: str | None = None      # pinned checkpoint; default = what /v1/info reports
    protocol_version: str | None = None
    layout: str = "sysalign"
    decoding_policy: str = "constrained_decoding"
    realtime_protocol: str = "auto"

    @property
    def cloud(self) -> bool:
        # Legacy discovery has its own audio negotiation.
        if not self.realtime_model:
            return False
        if self.realtime_protocol != 'auto':
            return self.realtime_protocol == 'hosted'
        return urlsplit(self.url).hostname not in {'localhost', '127.0.0.1', '::1'}

    @property
    def realtime_model(self) -> str:
        return parse_qs(urlsplit(self.url).query).get('model', [''])[0].strip()

    @staticmethod
    def from_values(v: dict) -> "O5Config | None":
        """From settings values (effective, or a form overlay); None when the endpoint or key is missing."""
        url, token = (v.get("front.url") or "").strip(), (v.get("front.api_key") or "").strip()
        if not url:
            return None
        endpoint = urlsplit(url)
        local = endpoint.hostname in {'localhost', '127.0.0.1', '::1'}
        protocol = v.get('front.realtime_protocol') or 'auto'
        model = parse_qs(endpoint.query).get('model', [''])[0].strip()
        if protocol not in ('auto', 'hosted', 'map') or (not model and protocol != 'auto'):
            return None
        if not token and not (local and model):
            return None
        from .. import voices
        default_ref = voices.ASSETS / voices.DEFAULT_FILE
        voice = (voices.resolve(v["front.voice"]) or Path(v["front.voice"])) if v.get("front.voice") else None
        # The system reference audio (sysalign layout) follows the chosen voice unless one is set explicitly:
        # the model then hears the timbre it should speak with in its system prompt too.
        if v.get("front.ref_audio"):
            ref = Path(v["front.ref_audio"])
        elif voice is not None and voice.exists():
            ref = voice
        else:
            ref = default_ref
        if voice is None or not voice.exists():
            if voice is not None:
                log.warning("front.voice %s not found; speaking with the default voice", v.get("front.voice"))
            voice = default_ref   # a missing clip must not silence Genie
        return O5Config(url=url, token=token or "", mode=v.get("front.mode") or "omni",
                        voice=voice if voice.exists() else None, ref_audio=ref if ref.exists() else None,
                        realtime_protocol=protocol, profile_id=v.get("front.profile_id") or None,
                        protocol_version=v.get("front.protocol_version") or None,
                        layout=v.get("front.layout") or "task_only",
                        decoding_policy=v.get("front.decoding_policy") or "constrained_decoding")

    @staticmethod
    def from_settings() -> "O5Config | None":
        from .. import settings
        return O5Config.from_values(settings.store().values())

    @staticmethod
    def from_env(env: dict[str, str]) -> "O5Config | None":
        return O5Config.from_values({
            'front.url': env.get('O5_REALTIME_URL'), 'front.api_key': env.get('O5_API_KEY'),
            'front.mode': env.get('O5_MODE'), 'front.voice': env.get('O5_VOICE') or env.get('O5_REF_AUDIO'),
            'front.ref_audio': env.get('O5_REF_AUDIO'), 'front.profile_id': env.get('O5_PROFILE_ID'),
            'front.layout': env.get('O5_LAYOUT'), 'front.realtime_protocol': env.get('O5_REALTIME_PROTOCOL'),
        })

    @property
    def info_url(self) -> str:
        return self.url.split("?", 1)[0].replace("wss://", "https://").replace("ws://", "http://").rsplit("/realtime", 1)[0] + "/info"


def _authenticated_gateway(cfg: O5Config) -> bool:
    from ..skydive.addendum import skydive_on
    if not cfg.token:
        return False
    url = urlsplit(cfg.url)
    if url.scheme != 'wss':
        return False
    # Named pools are credential-scoped even when CUA is disabled. Keep the exact
    # HTTPS hosts/ports and the existing Skydive support for non-pool O5 routes.
    host = url.netloc.lower()
    from .. import settings
    allowed = str(settings.get('front.discovery_host') or '').lower().split(',')
    o5 = any(host in (h.strip(), h.strip() + ':443') for h in allowed if h.strip())
    if re.fullmatch(r'/e/[a-zA-Z0-9_.-]{1,100}/v1/realtime/?', url.path):
        return o5
    return o5 and skydive_on()


def endpoint_label(cfg: O5Config, info: dict) -> str | None:
    """Display a pool name only when the gateway reports the requested path. Never pin it as a checkpoint."""
    name = info.get('endpoint')
    if (_authenticated_gateway(cfg) and isinstance(name, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}', name)
            and urlsplit(cfg.url).path == f'/e/{name}/v1/realtime'):
        return name
    return None


def fetch_info(cfg: O5Config, timeout: float = 12) -> dict:
    """GET …/v1/info (blocking; call through asyncio.to_thread)."""
    target: str | urllib.request.Request = cfg.info_url
    if _authenticated_gateway(cfg):
        # Private pools return 404 on anonymous discovery even with a valid realtime token.
        # Never put this key in the discovery URL or forward it to a redirect target.
        target = urllib.request.Request(target)
        target.add_unredirected_header('Authorization', 'Bearer ' + cfg.token)
    with urllib.request.urlopen(target, timeout=timeout) as r:  # noqa: S310 — fixed https endpoint from config
        return json.loads(r.read())


def _wav(path: Path) -> dict:
    return {"source": "base64", "format": "wav", "data": base64.b64encode(path.read_bytes()).decode()}


def voice_check(payload: dict, created: dict) -> str:
    """Did the server take the voice we sent? Compares the sha256 of `tts_prompt_audio` with what session.created
    echoes in `resume.tts_prompt_audio_sha256`:
    ok · replaced (the deployment swaps in its own voice) · unreported (it doesn't say) · none (we sent no voice)."""
    ref = payload.get("tts_prompt_audio") or {}
    if isinstance(ref, str):
        ref = {"source": "base64", "data": ref}
    if ref.get("source") != "base64" or not ref.get("data"):
        return "none"
    sent = hashlib.sha256(base64.b64decode(ref["data"])).hexdigest()
    echo = str(((created.get("resume") or {}).get("tts_prompt_audio_sha256") or "")).strip().lower()
    if not echo:
        return "unreported"
    return "ok" if echo == sent else "replaced"


def build_init(cfg: O5Config, task_text: str, tools: list[dict], *, question_only: bool = False) -> dict:
    """Keep LivePilot's task-only prompt and audio input even when streaming native speech."""
    from ..skydive.addendum import livepilot_front_on, speech_state_on
    if question_only and (tools or not cfg.voice or cfg.mode != 'audio'):
        raise ValueError('question reader requires a voice, audio mode and no tools')
    livepilot = livepilot_front_on() and not question_only
    voice = cfg.voice if not livepilot or speech_state_on() else None
    if cfg.realtime_model:
        if cfg.cloud:
            # The public service provides a default voice. Send reference audio only
            # to the self-hosted server, which requires it for FC speech generation.
            system = {"segments": [{"kind": "text", "text": task_text}]}
            if tools:
                system["tools"] = tools
            return {"fc_duplex": True, "generate_audio": bool(voice), "system": system}
        init = {"fc_duplex": True, "generate_audio": bool(voice), "system_prompt": task_text, "tools": tools}
        if voice:
            init["tts_prompt_audio"] = _wav(voice)["data"]
        return init
    if livepilot or cfg.layout == "task_only":
        segments: list[dict] = [{"kind": "text", "text": task_text}]
    else:
        segments = [{"kind": "text", "text": SHELL}]
        if cfg.ref_audio:
            segments.append({"kind": "audio", "audio": _wav(cfg.ref_audio)})
        segments.append({"kind": "text", "text": task_text})
    payload: dict[str, Any] = {
        "mode": "full_duplex",
        "fc_duplex": True,
        "protocol_version": cfg.protocol_version or "4",
        "generate_audio": voice is not None,
        "system": {"segments": segments, "tools": tools},
        "config": {"decoding_policy": cfg.decoding_policy},
    }
    if voice:
        payload["tts_prompt_audio"] = _wav(voice)
    if (livepilot or question_only) and str(cfg.protocol_version or '').strip() == '5':
        payload['input_mode'] = 'audio'
    if cfg.profile_id:
        payload["config"]["checkpoint_profile_id"] = cfg.profile_id
    return payload


def task_prompt() -> str:
    """The front's task text, with the LivePilot prompt taking over in unified CUA mode."""
    from ..skydive.addendum import livepilot_front_on, speech_state_on, SPEECH_RULE
    if livepilot_front_on():
        path = REPO / "prompts" / "o5_task_livepilot.md"
        if path.exists():
            return path.read_text(encoding="utf-8").strip() + (SPEECH_RULE if speech_state_on() else '')
    from .. import settings
    return settings.front_prompt()


def parse_tool_call(e: dict) -> tuple[str | None, dict]:
    """`call.arguments` (JSON string or object) → `args_raw` → `<function name=…><param name=k>v</param>` in full_text."""
    call = e.get("call") or {}
    name = call.get("name") or e.get("name")
    args: Any = call.get("arguments", e.get("args"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = None
    if (not name or not isinstance(args, dict)) and isinstance(e.get("args_raw"), str):
        try:
            args = json.loads(e["args_raw"])
        except json.JSONDecodeError:
            pass
    text = e.get("full_text") or ""
    if (not name or not isinstance(args, dict)) and text:
        m = re.search(r'<function\s+name="([^"]+)"', text)
        name = name or (m.group(1) if m else None)
        args = {}
        for k, v in re.findall(r'<param\s+name="([^"]+)">([\s\S]*?)</param>', text):
            v = v.strip()
            if v.startswith("<![CDATA[") and v.endswith("]]>"):
                v = v[9:-3]
            args[k] = v
    return name, args if isinstance(args, dict) else {}


class O5Client:
    def __init__(self, cfg: O5Config):
        self.cfg = cfg
        self.ws: ClientConnection | None = None
        self.created: dict = {}
        self.info: dict = {}
        self.endpoint_label: str | None = None
        self.voice_check = "none"   # ok | replaced | unreported | none — see voice_check()
        self._units = itertools.count(0)
        self._events = itertools.count(1)
        self.sent = 0
        self.committed = -1
        self._calls: set[str] = set()

    @property
    def unit_sec(self) -> float:
        return float(((self.created.get("session_config") or {}).get("unit_policy") or {}).get("unit_sec") or 1)

    @property
    def prefill_render(self) -> str:
        p = self.created.get("system_prefill") or {}
        return p.get("render") or "" if isinstance(p, dict) else ""

    async def open(self, task_text: str, tools: list[dict], timeout: float = 60, *, question_only: bool = False) -> dict:
        self._calls.clear()
        model = self.cfg.realtime_model
        if model:
            info = {'protocol_version': 'hosted' if self.cfg.cloud else 'MAP', 'models': [{'model': {'profile_id': model}}]}
        else:
            info = await asyncio.to_thread(fetch_info, self.cfg)
        self.info = {k: info[k] for k in ('protocol_version', 'models', 'endpoint', 'realtime_paths',
                                           'queue_length', 'available_workers') if k in info}
        self.cfg.protocol_version = self.cfg.protocol_version or str(info.get("protocol_version") or "4")
        if not self.cfg.profile_id:
            models = info.get("models") or [{}]
            self.cfg.profile_id = ((models[0] or {}).get("model") or {}).get("profile_id")
        endpoint = urlsplit(self.cfg.url)
        params = {'mode': self.cfg.mode}
        opts = {}
        if model:
            params['model'] = model
            lang = parse_qs(endpoint.query).get('ref_audio_lang', [''])[0]
            if lang in ('zh', 'en'):
                params['ref_audio_lang'] = lang
            if not self.cfg.cloud:
                opts['subprotocols'] = ['map.realtime']
            if self.cfg.token:
                opts['additional_headers'] = {'Authorization': f'Bearer {self.cfg.token}'}
        else:
            params['token'] = self.cfg.token
        url = endpoint._replace(query=urlencode(params), fragment='').geturl()
        try:
            self.ws = await connect(url, max_size=None, ping_interval=20, ping_timeout=60, close_timeout=5, open_timeout=15, **opts)
        except Exception as e:  # noqa: BLE001 — never leak the token-bearing URL
            reason = connection_hint(e)
            if reason:
                raise GatewayError(reason) from None
            raise O5Error(f"connect failed: {type(e).__name__}") from None
        init = build_init(self.cfg, task_text, tools, question_only=question_only)
        deadline = asyncio.get_running_loop().time() + timeout
        if model and not self.cfg.cloud:
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise O5Error('timed out waiting for session.queue_done')
                event = await self._recv(remaining)
                if event.get('type') == 'session.queue_done':
                    break
                if event.get('type') in ('error', 'session.closed'):
                    raise session_error(event, self.cfg.token)
        await self._send({"type": "session.init", "payload": init})
        while True:
            left = deadline - asyncio.get_running_loop().time()
            if left <= 0:
                raise O5Error("timed out waiting for session.created (queue busy?)")
            e = await self._recv(left)
            kind = e.get("type")
            if kind == "session.created":
                if isinstance(e.get('model'), str):
                    e['model'] = {'profile_id': e['model']}
                self.created = e
                self.voice_check = ('unreported' if self.cfg.cloud and init['generate_audio']
                                    else voice_check(init, e))
                self.endpoint_label = endpoint_label(self.cfg, info)
                profile = (e.get('model') or {}).get('profile_id')
                log.info("O5 session %s: model=%s mode=%s unit=%ss voice=%s", e.get("session_id"),
                         profile or self.endpoint_label, (e.get("session_config") or {}).get("input_mode"), self.unit_sec,
                         self.voice_check)
                return e
            if kind in ("session.closed", "error"):
                raise session_error(e, self.cfg.token)

    async def _send(self, msg: dict) -> None:
        if self.ws is None:
            raise O5Error("not connected")
        await self.ws.send(json.dumps(msg, ensure_ascii=False))

    async def _recv(self, timeout: float | None = None) -> dict:
        assert self.ws is not None
        raw = await (asyncio.wait_for(self.ws.recv(), timeout) if timeout else self.ws.recv())
        e = json.loads(raw)
        if isinstance(e.get("audio"), str):
            e["_audio"] = base64.b64decode(e.pop("audio"))
        if e.get("type") == "response.unit.committed" and isinstance(e.get("unit_index"), int):
            self.committed = max(self.committed, e["unit_index"])
        return e

    async def events(self) -> AsyncIterator[dict]:
        try:
            while True:
                event = await self._recv()
                if self.cfg.realtime_model and event.get('type') == 'response.tool_call.done':
                    call_id = event.get('tool_call_id')
                    if not call_id or call_id in self._calls:
                        continue
                    self._calls.add(call_id)
                    if event.get('error'):
                        log.warning('Rejected realtime tool call (server already handled the error)')
                        continue
                yield event
        except ConnectionClosed:
            return

    async def send_unit(self, pcm_f32: bytes, frame_jpeg_b64: str | None = None) -> int:
        k = next(self._units)
        inp: dict[str, Any] = {"input_id": f"unit_{k:06d}", "audio_base64": base64.b64encode(pcm_f32).decode()}
        if not self.cfg.realtime_model:
            inp["sample_rate"] = INPUT_RATE
        if frame_jpeg_b64 and self.cfg.mode == "omni":
            inp["video_frames"] = [frame_jpeg_b64]
        await self._send({"type": "input.append", "input": inp})
        self.sent = k + 1
        if trace.key:
            samples = len(pcm_f32) // 4
            trace.emit('front', '音视频单元 → O5', {
                'input_id': inp['input_id'], 'sample_rate': INPUT_RATE, 'samples': samples,
                'duration_ms': round(samples * 1000.0 / INPUT_RATE, 1), 'has_frame': bool(frame_jpeg_b64),
            }, preview=f'输入 #{k} · {samples} 采样 · {"含画面" if frame_jpeg_b64 else "仅音频"}',
                origin='o5', module='o5.client')
        return k

    @property
    def backlog(self) -> int:
        return self.sent - 1 - self.committed

    async def send_tool_result(self, call_id: str, content: str) -> None:
        await self._send({"type": "input.tool_result", "tool_call_id": call_id, "content": content})
        trace.returned(call_id, content)

    async def send_event(self, content: str) -> None:
        await self._send({"type": "input.standalone_event", "event_id": f"ev_{next(self._events):04d}", "content": content})
        trace.emit('front', '发给前台', content, preview=content)

    async def close(self) -> None:
        if self.ws is None:
            return
        try:
            await self._send({"type": "session.close"})
            await asyncio.wait_for(self._drain_until_closed(), 5)
        except Exception:  # noqa: BLE001
            pass
        await self.ws.close()
        self.ws = None

    async def _drain_until_closed(self) -> None:
        while True:
            e = await self._recv()
            if e.get("type") == "session.closed":
                return
