"""Where plugins live on disk and what Genie knows about them (docs/11 §8.3).

    Support/plugins/
    ├── registry.json            0600: one record per plugin (version, source, hash, permissions, enabled, …)
    └── <id>/
        ├── <version>/           the approved version's files (read-only by convention)
        ├── next/                a newer version waiting for the user's OK (never active before that)
        ├── data/                the plugin's own data (kept on uninstall unless purged)
        └── logs/plugin.log

Built-in plugins (repo `plugins/<id>/`, Resources/genie/plugins in a release) are read in place; the registry only
keeps their on / off state.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("genie.plugins")

REGISTRY_VERSION = 1
LOG_LINES = 400


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Registry:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / "registry.json"
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {"version": REGISTRY_VERSION, "plugins": {}, "order": []}
        self._mtime: float | None = None
        self.load()

    # ---- the file
    def load(self) -> None:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or not isinstance(raw.get("plugins"), dict):
                    raise ValueError("bad shape")
                raw.setdefault("order", [k for k in raw["plugins"]])
                self._data = raw
            except FileNotFoundError:
                self._data = {"version": REGISTRY_VERSION, "plugins": {}, "order": []}
            except (OSError, ValueError) as e:   # a broken registry must not stop Genie: keep a copy, start empty
                log.warning("plugins: registry.json unreadable (%s); starting with no installed plugins", e)
                try:
                    shutil.copy2(self.path, self.path.with_name(f"registry.broken-{int(time.time())}.json"))
                except OSError:
                    pass
                self._data = {"version": REGISTRY_VERSION, "plugins": {}, "order": []}
            self._mtime = self._stat()

    def _stat(self) -> float | None:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def changed_on_disk(self) -> bool:
        """Someone else (the CLI) wrote the file since we read it."""
        return self._stat() != self._mtime

    def save(self) -> None:
        with self._lock:
            atomic_write(self.path, json.dumps(self._data, ensure_ascii=False, indent=2) + "\n")
            self._mtime = self._stat()

    # ---- records
    def records(self) -> list[dict]:
        with self._lock:
            order = [i for i in self._data.get("order", []) if i in self._data["plugins"]]
            order += [i for i in self._data["plugins"] if i not in order]
            return [dict(self._data["plugins"][i]) for i in order]

    def get(self, pid: str) -> dict | None:
        with self._lock:
            r = self._data["plugins"].get(pid)
            return dict(r) if r else None

    def put(self, rec: dict) -> None:
        with self._lock:
            pid = rec["id"]
            self._data["plugins"][pid] = rec
            if pid not in self._data["order"]:
                self._data["order"].append(pid)
            self.save()

    def update(self, pid: str, **fields: Any) -> dict:
        with self._lock:
            rec = self._data["plugins"].get(pid)
            if rec is None:
                raise KeyError(pid)
            rec.update(fields)
            rec["updated_at"] = time.time()
            self.save()
            return dict(rec)

    def remove(self, pid: str) -> None:
        with self._lock:
            self._data["plugins"].pop(pid, None)
            self._data["order"] = [i for i in self._data["order"] if i != pid]
            self.save()

    # ---- folders
    def plugin_dir(self, pid: str) -> Path:
        return self.root / pid

    def version_dir(self, pid: str, version: str) -> Path:
        return self.root / pid / version

    def next_dir(self, pid: str) -> Path:
        return self.root / pid / "next"

    def data_dir(self, pid: str) -> Path:
        return self.root / pid / "data"

    def log_path(self, pid: str) -> Path:
        return self.root / pid / "logs" / "plugin.log"

    def log(self, pid: str, line: str) -> None:
        """One line in the plugin's own log (kept short: the last LOG_LINES lines)."""
        p = self.log_path(pid)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(p, "a", encoding="utf-8") as f:
                f.write(f"{stamp} {line}\n")
            if p.stat().st_size > 200_000:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_LINES:]
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as e:
            log.info("plugin log %s: %s", pid, e)

    def read_log(self, pid: str, lines: int = 200) -> str:
        try:
            return "\n".join(self.log_path(pid).read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
        except OSError:
            return ""
