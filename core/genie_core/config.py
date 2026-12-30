"""Configuration for the Brain. Values come from the settings store (docs/07):
default < repo `.env` < process environment < settings.json."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SUPPORT = Path.home() / "Library/Application Support/OpenGenie"


def brain_root(url: str) -> str:
    """Keep gateway prefixes, accept either the root, /v1, or a full API endpoint."""
    value = url.strip().rstrip('/')
    for suffix in ('/v1/chat/completions', '/v1/responses', '/v1/messages', '/v1'):
        if value.endswith(suffix):
            return value[:-len(suffix)]
    return value


def _load_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@dataclass
class Config:
    llm_base_url: str = ""
    llm_api_key: str | None = field(default=None, repr=False)
    model: str = ""
    thinking: str = "disabled"           # the Brain runs with thinking off (fast) unless the user turns it on
    thinking_budget: int = 2048
    max_tokens: int = 4096
    max_steps: int = 30
    temperature: float = 0.3
    request_timeout: float = 90.0
    max_retries: int = 2
    context_screenshot: bool = True
    bridge_file: Path = field(default_factory=lambda: SUPPORT / "bridge.json")
    prompts_dir: Path = field(default_factory=lambda: REPO / "prompts")
    llm_protocol: str = "anthropic"

    @property
    def has_llm(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.model)

    def apply(self, v: dict[str, Any]) -> "Config":
        """Take the brain.* values from a settings dict (effective values, or a form overlay)."""
        self.llm_protocol = v.get("brain.protocol", "anthropic")
        self.llm_base_url = brain_root(str(v["brain.base_url"]))
        self.llm_api_key = v["brain.api_key"] or None
        self.model = v["brain.model"]
        self.thinking = v["brain.thinking"]
        self.thinking_budget = int(v["brain.thinking_budget"])
        self.max_tokens = int(v["brain.max_tokens"])
        self.max_steps = int(v["brain.max_steps"])
        self.temperature = float(v["brain.temperature"])
        self.request_timeout = float(v["brain.timeout"])
        self.max_retries = int(v["brain.max_retries"])
        self.context_screenshot = bool(v["brain.context_screenshot"])
        return self

    def reload(self) -> "Config":
        """Re-read the settings store in place (hot apply: everyone holding this object sees the change)."""
        from . import settings
        return self.apply(settings.store().values())


def load() -> Config:
    import os
    c = Config().reload()
    if os.environ.get("OPENGENIE_BRIDGE_FILE"):
        c.bridge_file = Path(os.environ["OPENGENIE_BRIDGE_FILE"])
    return c
