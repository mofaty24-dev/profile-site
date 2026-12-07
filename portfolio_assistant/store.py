"""Session history and rate-limit state, pluggable.

Vercel runs each request in a fresh instance, so process memory cannot hold a
conversation. Two backends:

- MemoryStore (default): works locally and on a single long-lived server.
  On serverless it degrades cleanly: history is per instance, and the client
  can send its own `history` to keep the conversation.
- RedisRestStore: any Upstash-compatible Redis REST endpoint (free tier is
  enough). Set UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN and both
  history and the rate limiter become shared across instances.
"""
from __future__ import annotations

import json
import time
from typing import Any, Protocol

MAX_HISTORY_MESSAGES = 12


class Store(Protocol):
    name: str
    persistent: bool

    async def get_history(self, session_id: str) -> list[dict[str, Any]]: ...
    async def append(self, session_id: str, messages: list[dict[str, Any]]) -> None: ...
    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]: ...
    async def reset(self, session_id: str) -> None: ...


class MemoryStore:
    name = "memory"
    persistent = False

    def __init__(self) -> None:
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._counters: dict[str, tuple[float, int]] = {}

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        return list(self._history.get(session_id, []))

    async def append(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        items = self._history.setdefault(session_id, [])
        items.extend(messages)
        del items[:-MAX_HISTORY_MESSAGES]

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        start, count = self._counters.get(key, (now, 0))
        if now - start > window_seconds:
            start, count = now, 0
        count += 1
        self._counters[key] = (start, count)
        return count <= limit, count

    async def reset(self, session_id: str) -> None:
        self._history.pop(session_id, None)


class RedisRestStore:
    """Upstash-compatible REST store (plain HTTP, no extra dependency)."""

    name = "redis-rest"
    persistent = True

    def __init__(self, url: str, token: str, timeout: float = 8.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    async def _post(self, path: str, payload: Any) -> Any:
        import httpx

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.url}{path}",
                json=payload,
                headers={"Authorization": f"Bearer {self.token}"},
            )
            response.raise_for_status()
            return response.json()

    async def _command(self, *args: Any) -> Any:
        body = await self._post("", list(args))
        return body.get("result")

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        raw = await self._command("LRANGE", f"pa:hist:{session_id}", 0, -1) or []
        messages = []
        for item in raw:
            try:
                messages.append(json.loads(item))
            except (TypeError, ValueError):
                continue
        return messages[-MAX_HISTORY_MESSAGES:]

    async def append(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        key = f"pa:hist:{session_id}"
        await self._post(
            "/pipeline",
            [["RPUSH", key, json.dumps(m, ensure_ascii=False)] for m in messages]
            + [["LTRIM", key, -MAX_HISTORY_MESSAGES, -1], ["EXPIRE", key, 604800]],
        )

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        body = await self._post(
            "/pipeline",
            [["INCR", key], ["EXPIRE", key, window_seconds, "NX"]],
        )
        items = body if isinstance(body, list) else body.get("result", [])
        count = int((items[0] or {}).get("result") or 0) if items else 0
        return count <= limit, count

    async def reset(self, session_id: str) -> None:
        await self._command("DEL", f"pa:hist:{session_id}")


def build_store(url: str = "", token: str = "") -> Store:
    if url and token:
        return RedisRestStore(url, token)
    return MemoryStore()
