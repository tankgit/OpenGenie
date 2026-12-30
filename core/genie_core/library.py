"""Genie's info library (信息库, docs/07): things worth keeping and finding again — notes, screenshots, images, files.

Memory holds short facts *about the user* and goes into every prompt; the library holds *material* (a contract, an
invoice photo, a screenshot Genie took, a pasted note) that is looked up when needed, by the brain (info_* tools) and
by the voice front ("查信息库：…", o5/quick.py).

On disk: ~/Library/Application Support/OpenGenie/library/ — index.json, files/<id>.<ext>, thumbs/<id>.jpg.
Secrets (kind "secret", the 密钥库): only a name, a note, tags, the account it belongs to and a hint at its shape are kept
here; the value itself is in the macOS Keychain (OpenGenie.app, Vault.swift) and reading it always asks the user
(Touch ID / the Mac's password), every time.

Item: {id: "i<N>", kind: text|image|file|secret, title, text, note, tags[], source: user|genie, created, updated,
       file?: "files/i3.png", name?: original file name, size?, width?, height?, pages?}
`text` is what search reads: the note itself for a text item, OCR or extracted text for images and files.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import config as config_mod
from .memory import _STOP, _grams

if TYPE_CHECKING:
    from .bridge import Bridge

log = logging.getLogger("genie.library")

MAX_TEXT = 60_000          # searchable text kept per item
MAX_NOTE = 20_000          # a text item the user writes
MAX_FILE = 100 * 1024 * 1024
MAX_ITEMS = 5000
IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "heic", "heif", "webp", "tiff", "tif", "bmp"}
TEXT_EXT = {"txt", "md", "markdown", "csv", "tsv", "json", "yaml", "yml", "xml", "log", "ini", "toml", "py", "js", "ts",
            "swift", "java", "c", "h", "cpp", "go", "rs", "sh", "sql", "html", "htm", "css"}
THUMB_PX = 360


class LibraryError(ValueError):
    """User-facing problem (Chinese message)."""


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"[ \t]+\n", "\n", str(text or "")).strip()[:limit]


def _tags(tags: Any) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,，、\s]+", tags)
    out: list[str] = []
    for t in tags or []:
        t = str(t).strip().lstrip("#")[:20]
        if t and t not in out:
            out.append(t)
    return out[:12]


class Library:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()
        self._items: list[dict] | None = None
        self._grams: dict[str, tuple[float, set[str], set[str]]] = {}   # id → (updated, title+tag grams, body grams)
        self.listeners: list[Callable[[], None]] = []
        self.rev = 0

    # ------------------------------------------------------------------ io
    @property
    def index(self) -> Path:
        return self.root / "index.json"

    def _load(self) -> list[dict]:
        if self._items is None:
            try:
                d = json.loads(self.index.read_text(encoding="utf-8"))
                items = d.get("items", []) if isinstance(d, dict) else d
                self._items = [i for i in items if isinstance(i, dict) and i.get("id") and i.get("kind")]
            except FileNotFoundError:
                self._items = []
            except (OSError, json.JSONDecodeError) as e:
                log.warning("library index unreadable (%s); starting empty", e)
                self._items = []
        return self._items

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        tmp = self.index.with_name(".index.json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"items": self._items or []}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.index)
        self.rev += 1
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("library listener failed")

    def _next_id(self) -> str:
        n = max((int(i["id"][1:]) for i in self._load() if re.fullmatch(r"i\d+", i["id"])), default=0)
        return f"i{n + 1}"

    # ------------------------------------------------------------------ reading
    @staticmethod
    def public(i: dict, text_limit: int | None = 280) -> dict:
        """What lists and tools show: the item, its text clipped (None = whole)."""
        out = {k: v for k, v in i.items() if k != "text"}
        text = i.get("text") or ""
        out["text"] = text if text_limit is None or len(text) <= text_limit else text[:text_limit] + "…"
        out["chars"] = len(text)
        return out

    def list(self, kind: str | None = None) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self._load() if not kind or i["kind"] == kind]

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._load())

    def get(self, iid: str) -> dict | None:
        with self._lock:
            return next((dict(i) for i in self._load() if i["id"] == str(iid).strip()), None)

    def path(self, item: dict) -> Path | None:
        """The stored file of an image / file item."""
        f = item.get("file")
        return self.root / f if f and (self.root / f).is_file() else None

    def thumb(self, item: dict) -> Path | None:
        p = self.root / "thumbs" / f"{item['id']}.jpg"
        return p if p.is_file() else None

    def _item_grams(self, i: dict) -> tuple[set[str], set[str]]:
        hit = self._grams.get(i["id"])
        if hit and hit[0] == i.get("updated"):
            return hit[1], hit[2]
        head = _grams(" ".join([i.get("title") or "", " ".join(i.get("tags") or []), i.get("name") or "", i.get("note") or "",
                                i.get("account") or ""]))
        body = _grams(i.get("text") or "")
        self._grams[i["id"]] = (i.get("updated") or 0, head, body)
        return head, body

    def search(self, query: str, limit: int = 8, kind: str | None = None) -> list[dict]:
        """Items that share words with `query`, best first: title, tags, file name and note weigh double; character pairs
        for Chinese, whole words for Latin text, rare pairs count more. An empty query lists the newest."""
        with self._lock:
            items = [dict(i) for i in self._load() if not kind or i["kind"] == kind]
            grams = [self._item_grams(i) for i in items]
        if not (query or "").strip():
            return items[:limit]
        q = _grams(query) - _STOP
        if not q:
            return []
        df = Counter(g for h, b in grams for g in (h | b))
        n = max(len(items), 1)
        scored = []
        for i, (h, b) in zip(items, grams):
            s = sum(math.log(1 + n / df[g]) * (2 if g in h else 1) for g in q & (h | b))
            if s > 0:
                scored.append((s / math.sqrt(len(q)), i))
        scored.sort(key=lambda x: -x[0])
        out = []
        for s, i in scored[:limit]:
            i["snippet"] = snippet(i.get("text") or "", query)
            i["score"] = round(s, 2)
            out.append(i)
        return out

    # ------------------------------------------------------------------ writing
    def _insert(self, item: dict) -> dict:
        with self._lock:
            items = self._load()
            if len(items) >= MAX_ITEMS:
                raise LibraryError(f"信息库满了（{MAX_ITEMS} 条），先删掉一些")
            items.insert(0, item)
            self._save()
        log.info("library: added %s (%s) %s", item["id"], item["kind"], item.get("title") or item.get("name") or "")
        return dict(item)

    def add_secret(self, title: str, note: str = "", tags: Any = None, account: str = "", hint: str = "",
                   source: str = "user") -> dict:
        """A 密钥库 entry: its name and details only. The caller stores the value in the Keychain under the returned id."""
        name = _clean(title, 80)
        if not name:
            raise LibraryError("给这条密钥起个名字（比如「OpenAI API Key」）")
        if any(i["kind"] == "secret" and i["title"] == name for i in self._load()):
            raise LibraryError(f"已经有一条叫「{name}」的密钥了，换个名字或者改那一条")
        now = time.time()
        with self._lock:
            item = {"id": self._next_id(), "kind": "secret", "title": name, "text": "", "note": _clean(note, 500),
                    "tags": _tags(tags), "account": _clean(account, 120), "hint": _clean(hint, 40),
                    "source": "genie" if source == "genie" else "user", "created": now, "updated": now, "used": 0}
            return self._insert(item)

    def touch_secret(self, iid: str) -> None:
        """A secret was just unlocked: remember when (shown in the list; never what for, never the value)."""
        with self._lock:
            for i in self._load():
                if i["id"] == iid and i["kind"] == "secret":
                    i["used"] = time.time()
                    self._save()
                    return

    def add_text(self, text: str, title: str = "", tags: Any = None, note: str = "", source: str = "user") -> dict:
        body = _clean(text, MAX_NOTE)
        if not body:
            raise LibraryError("要存的内容是空的")
        now = time.time()
        with self._lock:
            item = {"id": self._next_id(), "kind": "text", "title": _clean(title, 80) or _title_from(body),
                    "text": body, "note": _clean(note, 500), "tags": _tags(tags), "source": "genie" if source == "genie" else "user",
                    "created": now, "updated": now}
            return self._insert(item)

    def add_file(self, src: str | Path | None = None, data: bytes | None = None, name: str = "", title: str = "",
                 tags: Any = None, note: str = "", source: str = "user") -> dict:
        """Copy a file (or raw bytes, e.g. a screenshot) in. Extracted text comes later (set_text) — see extract()."""
        if data is None:
            p = Path(str(src or "")).expanduser()
            if not p.is_file():
                raise LibraryError("找不到这个文件")
            size = p.stat().st_size
            name = name or p.name
        else:
            size = len(data)
        if size > MAX_FILE:
            raise LibraryError(f"文件太大了（{size / 1048576:.0f} MB），最多 {MAX_FILE // 1048576} MB")
        if size == 0:
            raise LibraryError("文件是空的")
        name = re.sub(r"[/\\:\x00]+", "-", name or "未命名")[:120]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        kind = "image" if ext in IMAGE_EXT else "file"
        now = time.time()
        with self._lock:
            iid = self._next_id()
            files = self.root / "files"
            files.mkdir(parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)
            dst = files / (f"{iid}.{ext}" if ext else iid)
            if data is None:
                shutil.copy2(p, dst)
            else:
                dst.write_bytes(data)
            item = {"id": iid, "kind": kind, "title": _clean(title, 80) or name.rsplit(".", 1)[0][:80], "text": "",
                    "note": _clean(note, 500), "tags": _tags(tags), "source": "genie" if source == "genie" else "user",
                    "created": now, "updated": now, "file": f"files/{dst.name}", "name": name, "size": size,
                    "mime": mimetypes.guess_type(name)[0] or ""}
            if ext in TEXT_EXT:
                item["text"] = _read_text(dst)
            out = self._insert(item)
        _make_thumb(dst, self.root / "thumbs" / f"{iid}.jpg", kind, ext)
        return out

    def set_text(self, iid: str, text: str, **meta: Any) -> dict | None:
        """Searchable text found in an image / file (OCR, PDF text), plus what was learned about it (width, pages…)."""
        with self._lock:
            for i in self._load():
                if i["id"] == iid:
                    i["text"] = _clean(text, MAX_TEXT)
                    for k in ("width", "height", "pages"):
                        if isinstance(meta.get(k), (int, float)) and meta[k]:
                            i[k] = int(meta[k])
                    i["updated"] = time.time()
                    self._save()
                    return dict(i)
        return None

    def update(self, iid: str, title: str | None = None, text: str | None = None, note: str | None = None,
               tags: Any = None, account: str | None = None, hint: str | None = None) -> dict:
        with self._lock:
            for i in self._load():
                if i["id"] != str(iid).strip():
                    continue
                if title is not None:
                    i["title"] = _clean(title, 80) or i["title"]
                if account is not None and i["kind"] == "secret":
                    i["account"] = _clean(account, 120)
                if hint is not None and i["kind"] == "secret":
                    i["hint"] = _clean(hint, 40)
                if text is not None:
                    if i["kind"] != "text":
                        raise LibraryError("图片和文件的内容不能直接改，可以改标题、备注和标签")
                    body = _clean(text, MAX_NOTE)
                    if not body:
                        raise LibraryError("内容不能是空的；不要了就删掉")
                    i["text"] = body
                if note is not None:
                    i["note"] = _clean(note, 500)
                if tags is not None:
                    i["tags"] = _tags(tags)
                i["updated"] = time.time()
                self._save()
                return dict(i)
        raise KeyError(iid)

    def delete(self, iid: str) -> bool:
        with self._lock:
            items = self._load()
            hit = next((i for i in items if i["id"] == str(iid).strip()), None)
            if hit is None:
                return False
            items.remove(hit)
            for p in (self.path(hit), self.thumb(hit)):
                if p is not None:
                    p.unlink(missing_ok=True)
            self._grams.pop(hit["id"], None)
            self._save()
        return True


def _title_from(text: str) -> str:
    first = re.split(r"[\n。！？!?]", text.strip(), maxsplit=1)[0].strip()
    return first[:24] + ("…" if len(first) > 24 else "")


def _read_text(p: Path) -> str:
    try:
        raw = p.read_bytes()[: MAX_TEXT * 4]
    except OSError:
        return ""
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            return _clean(raw.decode(enc), MAX_TEXT)
        except UnicodeDecodeError:
            continue
    return ""


def _make_thumb(src: Path, dst: Path, kind: str, ext: str) -> None:
    """A small JPEG preview for images and PDFs (sips; first page for a PDF). Best effort."""
    if kind != "image" and ext != "pdf":
        return
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "70", "-Z", str(THUMB_PX), str(src), "--out", str(dst)],
                       capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        log.info("thumbnail for %s failed: %s", src.name, e)


def snippet(text: str, query: str, width: int = 60) -> str:
    """A short piece of `text` around the first word of `query` it contains (or its start)."""
    t = re.sub(r"\s+", " ", text or "").strip()
    if not t:
        return ""
    words = [w for w in re.split(r"[\s，,。；;：:、]+", query or "") if w]
    pos = -1
    for w in words + [w[k:k + 2] for w in words for k in range(len(w) - 1)]:
        pos = t.lower().find(w.lower())
        if pos >= 0:
            break
    if pos < 0:
        return t[:width] + ("…" if len(t) > width else "")
    a = max(0, pos - width // 3)
    return ("…" if a else "") + t[a:a + width] + ("…" if a + width < len(t) else "")


def image_for_model(item: dict, lib: "Library", max_dim: int = 1280) -> str | None:
    """An image item as base64 JPEG no larger than `max_dim` (for the brain to look at)."""
    p = lib.path(item)
    if p is None or item.get("kind") != "image":
        return None
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "v.jpg"
        try:
            subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "80", "-Z", str(max_dim), str(p), "--out", str(out)],
                           capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        return base64.b64encode(out.read_bytes()).decode() if out.is_file() else None


async def extract(lib: "Library", item: dict, bridge: "Bridge | None") -> dict:
    """Fill in an image / file item's searchable text: the app does OCR (Vision), PDF text (PDFKit) and documents
    (AppKit) on this Mac — nothing leaves it. Plain-text files were read when added."""
    p = lib.path(item)
    if p is None or item.get("text") or bridge is None or not bridge.connected.is_set():
        return item
    try:
        r = await bridge.call("lib.extract", path=str(p), timeout=60)
    except Exception as e:  # noqa: BLE001 — the item stays, just less findable
        log.info("library: extracting %s failed: %s", item["id"], e)
        return item
    text = str((r or {}).get("text") or "")
    meta = {k: r.get(k) for k in ("width", "height", "pages")} if isinstance(r, dict) else {}
    if text or any(meta.values()):
        return lib.set_text(item["id"], text, **meta) or item
    return item


def extract_soon(lib: "Library", item: dict, bridge: "Bridge | None") -> None:
    """extract() in the background (adding returns right away; search finds the text a moment later)."""
    if item.get("kind") == "text" or item.get("text"):
        return
    try:
        asyncio.get_running_loop().create_task(extract(lib, item, bridge))
    except RuntimeError:   # no loop (tests, scripts)
        pass


_store: Library | None = None
_store_lock = threading.Lock()


def store() -> Library:
    global _store
    with _store_lock:
        if _store is None:
            _store = Library(config_mod.SUPPORT / "library")
        return _store


def use_dir(root: Path) -> Library:
    """Point the store at another directory (tests)."""
    global _store
    with _store_lock:
        _store = Library(root)
    return _store
