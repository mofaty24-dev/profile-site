"""Enquiries waiting on Mohamed's answer.

When the assistant passes a visitor's message to Mohamed it stores the enquiry
here, with the visitor's reply address and the question. That list is what the
follow-up reminder reads: anything still open after REMINDER_AFTER_MINUTES is
worth nudging Mohamed about, so a visitor is never left waiting silently.

Two backends, same as the session store:

- MemoryPending: process memory, for local runs and tests.
- RedisPending: Upstash-compatible Redis REST, shared across serverless
  instances. Set UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Protocol

PENDING_HASH = "pa:pending"
ALERTS_LIST = "pa:alerts"
ALERTS_KEEP = 300
PENDING_TTL = 60 * 60 * 24 * 30  # a month is plenty to answer an enquiry


class PendingStore(Protocol):
    name: str

    async def add(self, enquiry: dict[str, Any]) -> dict[str, Any]: ...
    async def list(self) -> list[dict[str, Any]]: ...
    async def resolve(self, enquiry_id: str) -> bool: ...
    async def mark_nudged(self, enquiry_id: str) -> None: ...


def _now() -> float:
    return time.time()


class MemoryPending:
    name = "memory"

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    async def add(self, enquiry: dict[str, Any]) -> dict[str, Any]:
        item = dict(enquiry)
        item.setdefault("id", uuid.uuid4().hex[:12])
        item.setdefault("created_at", _now())
        item.setdefault("nudged_at", None)
        self._items[item["id"]] = item
        return item

    async def list(self) -> list[dict[str, Any]]:
        return sorted(self._items.values(), key=lambda i: i.get("created_at") or 0)

    async def resolve(self, enquiry_id: str) -> bool:
        return self._items.pop(enquiry_id, None) is not None

    async def mark_nudged(self, enquiry_id: str) -> None:
        if enquiry_id in self._items:
            self._items[enquiry_id]["nudged_at"] = _now()


class RedisPending:
    """Upstash-compatible REST store, plain HTTP through httpx."""

    name = "redis-rest"

    def __init__(self, url: str, token: str, timeout: float = 8.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    async def _pipeline(self, commands: list[list[Any]]) -> Any:
        import httpx

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.url}/pipeline",
                json=commands,
                headers={"Authorization": f"Bearer {self.token}"},
            )
            response.raise_for_status()
            return response.json()

    async def _command(self, *args: Any) -> Any:
        body = await self._pipeline([list(args)])
        items = body if isinstance(body, list) else []
        return (items[0] or {}).get("result") if items else None

    async def add(self, enquiry: dict[str, Any]) -> dict[str, Any]:
        item = dict(enquiry)
        item.setdefault("id", uuid.uuid4().hex[:12])
        item.setdefault("created_at", _now())
        item.setdefault("nudged_at", None)
        await self._pipeline(
            [
                ["HSET", PENDING_HASH, item["id"], json.dumps(item, ensure_ascii=False)],
                ["EXPIRE", PENDING_HASH, PENDING_TTL],
            ]
        )
        return item

    async def list(self) -> list[dict[str, Any]]:
        raw = await self._command("HVALS", PENDING_HASH) or []
        items: list[dict[str, Any]] = []
        for entry in raw:
            try:
                items.append(json.loads(entry))
            except (TypeError, ValueError):
                continue
        return sorted(items, key=lambda i: i.get("created_at") or 0)

    async def _get(self, enquiry_id: str) -> dict[str, Any] | None:
        raw = await self._command("HGET", PENDING_HASH, enquiry_id)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    async def resolve(self, enquiry_id: str) -> bool:
        removed = await self._command("HDEL", PENDING_HASH, enquiry_id)
        return bool(removed)

    async def mark_nudged(self, enquiry_id: str) -> None:
        item = await self._get(enquiry_id)
        if not item:
            return
        item["nudged_at"] = _now()
        await self._command("HSET", PENDING_HASH, enquiry_id, json.dumps(item, ensure_ascii=False))


_PENDING: PendingStore | None = None
_PENDING_KEY: tuple[str, str] | None = None


def build_pending_store(url: str = "", token: str = "") -> PendingStore:
    if url and token:
        return RedisPending(url, token)
    return MemoryPending()


def get_pending_store() -> PendingStore:
    """The process-wide pending store, rebuilt if the endpoint changes."""
    global _PENDING, _PENDING_KEY
    from .config import get_settings

    settings = get_settings()
    key = (settings.upstash_redis_rest_url, settings.upstash_redis_rest_token)
    if _PENDING is None or _PENDING_KEY != key:
        _PENDING = build_pending_store(*key)
        _PENDING_KEY = key
    return _PENDING


def configure_pending_store(store: PendingStore) -> None:
    global _PENDING, _PENDING_KEY
    _PENDING = store
    _PENDING_KEY = None


async def record_alert(alert: dict[str, Any]) -> None:
    """Keep every alert that was raised, so nothing is only on a phone. Never raises."""
    try:
        store = get_pending_store()
        payload = json.dumps(alert, ensure_ascii=False)
        if isinstance(store, RedisPending):
            await store._pipeline(
                [
                    ["LPUSH", ALERTS_LIST, payload],
                    ["LTRIM", ALERTS_LIST, 0, ALERTS_KEEP - 1],
                    ["EXPIRE", ALERTS_LIST, PENDING_TTL],
                ]
            )
        else:  # memory backend, for local runs and tests
            memory = getattr(store, "_alerts", None)
            if memory is None:
                memory = []
                setattr(store, "_alerts", memory)
            memory.insert(0, alert)
            del memory[ALERTS_KEEP:]
    except Exception:
        import logging

        logging.getLogger("portfolio_assistant").warning("could not archive alert", exc_info=True)


async def list_alerts(limit: int = 50) -> list[dict[str, Any]]:
    """Newest alerts first."""
    store = get_pending_store()
    if isinstance(store, RedisPending):
        raw = await store._command("LRANGE", ALERTS_LIST, 0, max(0, limit - 1)) or []
        items = []
        for entry in raw:
            try:
                items.append(json.loads(entry))
            except (TypeError, ValueError):
                continue
        return items
    return list(getattr(store, "_alerts", []))[:limit]


async def record_enquiry(
    *,
    session_id: str,
    contact: str,
    question: str,
    summary: str = "",
    category: str = "general",
) -> dict[str, Any] | None:
    """Store one enquiry that is waiting on Mohamed. Never raises."""
    try:
        return await get_pending_store().add(
            {
                "session_id": session_id,
                "contact": (contact or "").strip(),
                "question": (question or "").strip()[:1000],
                "summary": (summary or "").strip()[:300],
                "category": category,
            }
        )
    except Exception:  # a stored reminder must never break a visitor's reply
        import logging

        logging.getLogger("portfolio_assistant").warning("could not record pending enquiry", exc_info=True)
        return None
