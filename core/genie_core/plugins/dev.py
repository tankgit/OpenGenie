"""Dev mode (docs/11 §6.6): a plugin folder you are working on, used in place and reloaded when its files change.

    genie plugin dev <dir>      registers <dir> as a `source: "dev"` plugin (no copy, no approval sheet: it is your
                                own folder, you pointed Genie at it), enabled; then follows its log
    plugins.dev_link {path}     the same from 设置 › 插件 › 开发者
    plugins.dev_reload {id}     reload now (the watcher normally does it within a second)

DevWatcher is owned by genie-core (started in __main__.serve, stopped when it quits). Every `interval` seconds it
takes a cheap fingerprint of each dev plugin's folder — (path, size, mtime) of every file the package scan would
see — and reloads the plugins whose fingerprint moved (PluginManager.dev_reload):

    valid      → contributions re-registered, a running plugin-host restarted (new code), plugins.push, rev bump,
                 "reloaded <version>" in the plugin log
    invalid    → the last good version keeps running; the errors are shown on the plugin's page (`dev_errors`) and
                 logged; core never crashes; fixing the files reloads cleanly
    folder gone→ the plugin goes off (state error "开发文件夹不见了"); it comes back by itself when the folder does
    id changed → the old record is removed (its contributions go) and the folder is registered under the new id

Only `source == "dev"` plugins are ever reloaded this way: built-in and installed plugins are approved, immutable
copies. A change to registry.json made by another process (the CLI's `plugin dev`) is picked up on the next poll.
Tests call `poll()` themselves.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from . import manifest as mf

if TYPE_CHECKING:
    from .manager import PluginManager

log = logging.getLogger("genie.plugins")

INTERVAL = 0.8
MAX_SCAN = 2000          # files looked at per plugin per poll (a runaway folder can't stall the core)


def fingerprint(root: Path) -> tuple | None:
    """What changes when any packaged file is added, removed, resized or rewritten; None when the folder is gone."""
    root = Path(root)
    if not (root / mf.MANIFEST).is_file():
        return None
    out = []
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in mf.SKIP_NAMES)
        for f in sorted(filenames):
            if f in mf.SKIP_NAMES:
                continue
            p = os.path.join(dirpath, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            out.append((os.path.relpath(p, root), st.st_size, st.st_mtime_ns))
            n += 1
            if n >= MAX_SCAN:
                return tuple(out)
    return tuple(out)


class DevWatcher:
    def __init__(self, pm: "PluginManager", interval: float = INTERVAL):
        self.pm = pm
        self.interval = interval
        self.fp: dict[str, tuple | None] = {}
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._loop())
        self.pm.dev_watcher = self

    async def stop(self) -> None:
        t, self._task = self._task, None
        if t is not None:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if getattr(self.pm, "dev_watcher", None) is self:
            self.pm.dev_watcher = None

    async def _loop(self) -> None:
        while True:
            try:
                self.poll()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the watcher never takes the core down
                log.exception("plugins: dev watcher poll failed")
            await asyncio.sleep(self.interval)

    def poll(self) -> list[str]:
        """Reload what changed since the last poll. Returns the ids reloaded (or found gone)."""
        pm = self.pm
        if pm.reg.changed_on_disk():          # `plugin dev` / install / switch from the CLI
            pm.ensure_loaded()
            self.fp = {pid: fingerprint(Path(r["path"])) for pid, r in self._dev_records().items()}
            return []
        recs = self._dev_records()
        for pid in list(self.fp):
            if pid not in recs:
                self.fp.pop(pid, None)
        moved = []
        for pid, rec in recs.items():
            cur = fingerprint(Path(rec["path"]))
            if pid not in self.fp:
                self.fp[pid] = cur            # first sight: what is loaded now is the baseline
                continue
            if cur == self.fp[pid]:
                continue
            self.fp[pid] = cur
            moved.append(pid)
            try:
                r = pm.dev_reload(pid, reason="files changed")
                if r.get("id") and r["id"] != pid:   # re-registered under a new id
                    self.fp.pop(pid, None)
                    self.fp[r["id"]] = cur
            except Exception:  # noqa: BLE001
                log.exception("plugins: dev reload of %s failed", pid)
        return moved

    def _dev_records(self) -> dict[str, dict]:
        return {r["id"]: r for r in self.pm.reg.records() if r.get("source") == "dev" and r.get("enabled") and r.get("path")}
