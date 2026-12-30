"""Retire a failed service client without interrupting other users of its pool."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager, suppress
from typing import AsyncIterator, Awaitable, Callable, Generic, TypeVar

import httpx

CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError)
T = TypeVar('T')


class ClientSlot(Generic[T]):
    """Single event loop. New requests use the current network settings after a connect failure.

    This only changes the client for *future* requests. Never replay a model stream or an action here.
    """
    def __init__(self, name: str, factory: Callable[[], T], close: Callable[[T], Awaitable[None]],
                 errors: tuple[type[Exception], ...] = CONNECT_ERRORS):
        self.name, self.factory, self.close, self.errors = name, factory, close, errors
        self._current: T | None = None
        self._users: dict[T, int] = {}

    @property
    def current(self) -> T:
        if self._current is None:
            self._current = self.factory()
        return self._current

    @asynccontextmanager
    async def use(self) -> AsyncIterator[T]:
        client = self.current
        self._users[client] = self._users.get(client, 0) + 1
        try:
            yield client
        except self.errors as exc:
            if self._current is client:
                self._current = None
                logging.getLogger('genie.http').info('reset %s client after %s', self.name, type(exc).__name__)
            raise
        finally:
            self._users[client] -= 1
            if not self._users[client]:
                del self._users[client]
                if self._current is not client:
                    with suppress(Exception):
                        await self.close(client)

    async def aclose(self) -> None:
        client, self._current = self._current, None
        if client is not None and client not in self._users:
            await self.close(client)
