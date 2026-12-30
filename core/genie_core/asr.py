"""Optional speech-to-text over multipart HTTP. Supports file/model and audio/service_id APIs.

O5 hears the user directly, but it does not hand us a transcript; the Brain and the dialog log need one."""
from __future__ import annotations

import io
import logging
import struct
import wave

import httpx

from .http_clients import CONNECT_ERRORS, ClientSlot

log = logging.getLogger("genie.asr")


def f32_to_wav16(pcm_f32: bytes, rate: int = 16000) -> bytes:
    n = len(pcm_f32) // 4
    floats = struct.unpack(f"<{n}f", pcm_f32[: n * 4])
    ints = struct.pack(f"<{n}h", *(max(-32768, min(32767, int(x * 32767))) for x in floats))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(ints)
    return buf.getvalue()


class ASR:
    @classmethod
    def from_values(cls, values: dict) -> "ASR | None":
        base, key = values.get('asr.url'), values.get('asr.api_key')
        if not base or not key:
            return None
        if values.get('asr.format') == 'service':
            return cls(base, key, int(values.get('asr.service', 3)))
        model = values.get('asr.model', '').strip()
        return cls(base, key, model=model) if model else None

    def __init__(self, base_url: str, api_key: str, service_id: int = 3, *, model: str = ''):
        self.model = model
        base = base_url.rstrip('/')
        if model:
            self.url = base if base.endswith('/audio/transcriptions') else base.removesuffix('/v1') + '/v1/audio/transcriptions'
        else:
            self.url = base.removesuffix('/api/v1/asr/transcriptions') + '/api/v1/asr/transcriptions'
        self.key = api_key
        self.service_id = service_id
        from .skydive.addendum import livepilot_front_on
        self._recover = livepilot_front_on()
        self._clients = ClientSlot('asr', lambda: httpx.AsyncClient(timeout=20), lambda c: c.aclose(),
                                   CONNECT_ERRORS if self._recover else ())

    @property
    def client(self) -> httpx.AsyncClient:
        return self._clients.current

    async def close(self) -> None:
        await self._clients.aclose()

    async def _post(self, wav: bytes, filename: str, **kwargs) -> httpx.Response:
        for attempt in range(2):
            try:
                async with self._clients.use() as client:
                    return await client.post(self.url, headers={"Authorization": f"Bearer {self.key}"},
                                             files={"file" if self.model else "audio": (filename, wav, "audio/wav")},
                                             data={"model": self.model} if self.model else {"service_id": str(self.service_id)},
                                             **kwargs)
            except (httpx.ConnectError, httpx.ProxyError):
                if attempt or not self._recover:
                    raise

    def _text(self, response: httpx.Response) -> str | None:
        if not response.is_success:
            return None
        data = response.json()
        if not isinstance(data, dict) or 'error' in data or data.get('code') not in (None, 0):
            return None
        body = data if self.model else data.get('data')
        return body['text'].strip() if isinstance(body, dict) and isinstance(body.get('text'), str) else None

    async def check(self, timeout: float = 12) -> tuple[bool, str]:
        """Exercise the same request and response schema as a live utterance, with silence only."""
        r = await self._post(f32_to_wav16(bytes(4 * 8000)), 'check.wav', timeout=timeout)
        if not r.is_success:
            return False, f"HTTP {r.status_code}，请检查 ASR 地址、密钥和模型权限"
        try:
            if self._text(r) is not None:
                return True, "已收到转写响应"
        except ValueError:
            pass
        return False, "没有收到转写字段，请检查接口协议和模型 ID"

    async def prewarm(self, timeout: float = 8.0) -> bool:
        """Warm this client's connection and ASR service without using the result."""
        wav = f32_to_wav16(b"\x00" * 4 * 8000)
        try:
            r = await self._post(wav, 'prewarm.wav', timeout=timeout)
            ok = r.status_code == 200
            log.info("asr prewarm %s HTTP %s", "ok" if ok else "failed", r.status_code)
            return ok
        except httpx.HTTPError as exc:
            log.info("asr prewarm failed: %s", type(exc).__name__)
            return False

    async def transcribe(self, pcm_f32: bytes) -> str:
        wav = f32_to_wav16(pcm_f32)
        try:
            r = await self._post(wav, 'utterance.wav')
            text = self._text(r)
            if text is None:
                log.info("asr failed: HTTP %s or invalid transcript", r.status_code)
            return text or ""
        except (httpx.HTTPError, ValueError) as e:
            log.info("asr error: %s", type(e).__name__)
            return ""
