"""Enquiries waiting on Mohamed's answer.

This is the server-side record behind the human-in-the-loop flow. When the
assistant cannot answer a question it opens an enquiry here, keyed to the
visitor's session id, and the visitor's chat polls for the answer. Nothing
about the exchange lives in the browser, so a closed tab never destroys the
answer: it is waiting for the visitor when they come back.

An enquiry moves through three states:

    open      Mohamed has been asked and has not answered yet
    answered  his answer is stored and not shown to the visitor yet
    delivered the visitor has seen it (kept so a returning visitor can see it
              again on the same browser)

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

OPEN = "open"
ANSWERED = "answered"
DELIVERED = "delivered"


class PendingStore(Protocol):
    name: str

    async def add(self, enquiry: dict[str, Any]) -> dict[str, Any]: ...
    async def list(self) -> list[dict[str, Any]]: ...
    async def get(self, enquiry_id: str) -> dict[str, Any] | None: ...
    async def patch(self, enquiry_id: str, **fields: Any) -> dict[str, Any] | None: ...
    async def resolve(self, enquiry_id: str) -> bool: ...
    async def mark_nudged(self, enquiry_id: str) -> None: ...


def _now() -> float:
    return time.time()


def _new_enquiry(enquiry: dict[str, Any]) -> dict[str, Any]:
    """Fill in the fields every enquiry carries, whatever the backend."""
    item = dict(enquiry)
    item.setdefault("id", uuid.uuid4().hex[:8])
    item.setdefault("created_at", _now())
    item.setdefault("nudged_at", None)
    item.setdefault("status", OPEN)
    item.setdefault("answer", "")
    item.setdefault("answered_at", None)
    item.setdefault("delivered_at", None)
    item.setdefault("contact", "")
    item.setdefault("alert_message_id", None)
    return item


class MemoryPending:
    name = "memory"

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    async def add(self, enquiry: dict[str, Any]) -> dict[str, Any]:
        item = _new_enquiry(enquiry)
        self._items[item["id"]] = item
        return item

    async def list(self) -> list[dict[str, Any]]:
        # copies: a caller that patches an item must not rewrite the record it
        # is holding, or a "delivered" flag would appear before it is returned
        return [dict(i) for i in sorted(self._items.values(), key=lambda i: i.get("created_at") or 0)]

    async def get(self, enquiry_id: str) -> dict[str, Any] | None:
        item = self._items.get(enquiry_id)
        return dict(item) if item else None

    async def patch(self, enquiry_id: str, **fields: Any) -> dict[str, Any] | None:
        item = self._items.get(enquiry_id)
        if item is None:
            return None
        item.update(fields)
        return dict(item)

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
        item = _new_enquiry(enquiry)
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

    async def get(self, enquiry_id: str) -> dict[str, Any] | None:
        raw = await self._command("HGET", PENDING_HASH, enquiry_id)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    async def patch(self, enquiry_id: str, **fields: Any) -> dict[str, Any] | None:
        item = await self.get(enquiry_id)
        if item is None:
            return None
        item.update(fields)
        await self._pipeline(
            [
                ["HSET", PENDING_HASH, enquiry_id, json.dumps(item, ensure_ascii=False)],
                ["EXPIRE", PENDING_HASH, PENDING_TTL],
            ]
        )
        return item

    async def resolve(self, enquiry_id: str) -> bool:
        removed = await self._command("HDEL", PENDING_HASH, enquiry_id)
        return bool(removed)

    async def mark_nudged(self, enquiry_id: str) -> None:
        await self.patch(enquiry_id, nudged_at=_now())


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
    """Point the assistant at a specific store (used by tests).

    The configured key has to match the current settings, otherwise the next
    get_pending_store() call would treat this store as stale and rebuild it.
    """
    global _PENDING, _PENDING_KEY
    from .config import get_settings

    settings = get_settings()
    _PENDING = store
    _PENDING_KEY = (settings.upstash_redis_rest_url, settings.upstash_redis_rest_token)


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
    alert_message_id: Any = None,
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
                "alert_message_id": alert_message_id,
            }
        )
    except Exception:  # a stored reminder must never break a visitor's reply
        import logging

        logging.getLogger("portfolio_assistant").warning("could not record pending enquiry", exc_info=True)
        return None


# --- queries the human-in-the-loop flow needs -------------------------------


async def open_enquiry(session_id: str) -> dict[str, Any] | None:
    """The newest enquiry for this session that Mohamed has not answered yet."""
    try:
        items = await get_pending_store().list()
    except Exception:
        return None
    mine = [i for i in items if i.get("session_id") == session_id and i.get("status") == OPEN]
    return mine[-1] if mine else None


async def last_answer(session_id: str) -> dict[str, Any] | None:
    """The newest answered enquiry for this session, delivered or not."""
    try:
        items = await get_pending_store().list()
    except Exception:
        return None
    mine = [
        i
        for i in items
        if i.get("session_id") == session_id
        and i.get("status") in (ANSWERED, DELIVERED)
        and (i.get("answer") or "").strip()
    ]
    return mine[-1] if mine else None


async def list_open() -> list[dict[str, Any]]:
    try:
        items = await get_pending_store().list()
    except Exception:
        return []
    return [i for i in items if i.get("status") == OPEN]


async def set_answer(enquiry_id: str, answer: str) -> dict[str, Any] | None:
    """Store Mohamed's answer. The visitor's next poll picks it up."""
    return await get_pending_store().patch(
        enquiry_id,
        answer=(answer or "").strip()[:4000],
        answered_at=_now(),
        status=ANSWERED,
    )


async def set_contact(enquiry_id: str, contact: str) -> dict[str, Any] | None:
    return await get_pending_store().patch(enquiry_id, contact=(contact or "").strip()[:200])


async def mark_delivered(enquiry_id: str) -> None:
    try:
        await get_pending_store().patch(enquiry_id, status=DELIVERED, delivered_at=_now())
    except Exception:
        import logging

        logging.getLogger("portfolio_assistant").warning("could not mark enquiry delivered", exc_info=True)
