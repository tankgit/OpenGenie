"""Lifetime and exclusive ownership of a Genie runtime (not CLI probes or demos)."""
from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path


class OwnershipError(RuntimeError):
    pass


def app_owner(info: dict, parent: int | None) -> int:
    """Match the App that spawned us, or an explicitly external bridge. Never adopt another App."""
    pid = info.get('pid') if isinstance(info, dict) else None
    if not isinstance(pid, int) or pid <= 1:
        raise OwnershipError('invalid App PID in bridge discovery')
    if parent is not None:
        if parent != os.getppid() or pid != parent or not info.get('managed'):
            raise OwnershipError('launching App exited or no longer owns this bridge')
    # A legacy build lacks 'managed'. Only its direct child may use the old protocol.
    elif info.get('managed') or ('managed' not in info and pid != os.getppid()):
        raise OwnershipError(f'App {pid} manages its own core; use OPENGENIE_NO_CORE=1 for an external core')
    return pid


@contextmanager
def core_lock(support: Path, *, wait: float = 0):
    """One owner across builds sharing the scheduler, connectors and services.

    Only the lock is authoritative. The PID is diagnostic; never kill a recorded PID or
    unlink the file. Kernel cleanup works even after SIGKILL. Allow a quick App reopen
    to wait for a previous child's bounded shutdown before starting any services.
    """
    support.mkdir(parents=True, exist_ok=True)
    fd = os.open(support / 'core.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    owner = os.pread(fd, 32, 0).strip()
                    pid = int(owner) if owner.isdigit() else 'unknown'
                    raise OwnershipError(f'core already running (pid {pid}); not starting another') from None
                time.sleep(.1)
        os.ftruncate(fd, 0)
        os.write(fd, f'{os.getpid()}\n'.encode())
        yield
    finally:
        os.close(fd)


def watch_parent(parent: int) -> None:
    """Also cover force-quit during initialization or a stalled asyncio shutdown."""
    def watch():
        while os.getppid() == parent:
            time.sleep(.5)
        # The disconnected bridge normally starts cleanup immediately. Don't send a
        # second SIGTERM while plugin shutdown hooks are running.
        time.sleep(4)
        os._exit(0)

    threading.Thread(target=watch, name='app-lifetime', daemon=True).start()


def discover_app(path: Path, parent: int | None, *, wait: float = 10) -> int:
    """An external launch can precede the App; don't reserve the core slot while waiting."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return app_owner(json.loads(path.read_text()), parent)
        except (FileNotFoundError, json.JSONDecodeError):
            if parent is not None or time.monotonic() >= deadline:
                raise OwnershipError('no App bridge; start OpenGenie before the core') from None
            time.sleep(.1)
