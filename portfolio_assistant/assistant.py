"""talk_with_assistant: the single entry point.

    from portfolio_assistant import talk_with_assistant
    reply = talk_with_assistant("What projects has Mohamed built?")

Everything else - guardrails, the LangChain agent, the escalation tools, the
Telegram notification and the session/rate-limit store - sits behind it.
`talk_with_assistant_async` is the same pipeline as a coroutine, used by the
HTTP layer.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from . import handoff, pending
from .agent import build_agent, escalate, extract_reply, offline_answer
from .config import get_settings
from .guardrails import BLOCK, SAFE_REFUSALS, sanitize_output, scan_input
from .notify import Notifier, format_alert
from .store import MAX_HISTORY_MESSAGES, Store, build_store

log = logging.getLogger("portfolio_assistant")

_STORE: Store | None = None
_STORE_KEY: tuple[str, str] | None = None


def get_store() -> Store:
    """The process-wide store, rebuilt if the configured endpoint changes."""
    global _STORE, _STORE_KEY
    settings = get_settings()
    key = (settings.upstash_redis_rest_url, settings.upstash_redis_rest_token)
    if _STORE is None or _STORE_KEY != key:
        _STORE = build_store(*key)
        _STORE_KEY = key
    return _STORE


def configure_store(store: Store) -> None:
    """Point the assistant at a specific store (used by tests).

    The stored key has to match the current settings, or the next get_store()
    would treat this store as stale and rebuild it.
    """
    global _STORE, _STORE_KEY
    settings = get_settings()
    _STORE = store
    _STORE_KEY = (settings.upstash_redis_rest_url, settings.upstash_redis_rest_token)


def talk_with_assistant(
    message: str,
    session_id: str = "default",
    history: list[dict[str, Any]] | None = None,
) -> str:
    """Answer one visitor message and return the reply text.

    Args:
        message: what the visitor typed.
        session_id: id that ties a conversation together.
        history: optional earlier turns sent by the client, for stateless
            serverless deployments. Falls back to the store when omitted.
    """
    return _run(talk_with_assistant_async(message, session_id, history))


async def talk_with_assistant_async(
    message: str,
    session_id: str = "default",
    history: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
) -> str:
    """Coroutine form of :func:`talk_with_assistant`.

    `state` is filled with what the HTTP layer needs to tell the page about the
    visitor's open question, under "handoff".
    """
    return await _talk(message, session_id, history, state)


def reset_session(session_id: str = "default") -> None:
    """Forget the stored history for one session."""
    _run(get_store().reset(session_id))


def _run(coro):
    """Run a coroutine from sync code, even inside a running event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # pragma: no cover
            box["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


def _clean_history(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not history:
        return []
    cleaned = []
    for item in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            cleaned.append({"role": role, "content": content[:2000]})
    return cleaned


async def _talk(
    message: str,
    session_id: str,
    history: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
) -> str:
    state = state if state is not None else {}
    settings = get_settings()
    store = get_store()
    notifier = Notifier(
        token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
        api_base=settings.telegram_api_base,
        log_path=settings.escalation_log,
    )
    text = (message or "").strip()
    if not text:
        return "Ask me anything about Mohamed's projects, skills or services."
    if len(text) > settings.max_message_chars:
        text = text[: settings.max_message_chars]

    async def remember(reply_text: str) -> None:
        try:
            await store.append(
                session_id,
                [{"role": "user", "content": text}, {"role": "assistant", "content": reply_text}],
            )
        except Exception as exc:  # never fail a reply because state could not be saved
            log.warning("could not save history for %s: %s", session_id, exc)

    # The rate limiter lives in shared state. If that state is unreachable, the
    # visitor still gets an answer: an outage costs the limit, not the contact
    # route. The failure is logged so it is not silent.
    try:
        allowed, _count = await store.hit(f"pa:rl:{session_id}", settings.rate_limit_per_hour, 3600)
    except Exception as exc:
        log.warning("rate limiter unavailable, allowing the request: %s", exc)
        allowed, _count = True, 0
    if not allowed:
        await notifier.send(
            format_alert("general", text, summary="Rate limit hit (possible flooding).", session_id=session_id),
            category="general",
        )
        return SAFE_REFUSALS["rate_limit"]

    # --- human in the loop -------------------------------------------------
    # Mohamed's answer is stored against this session, not in the browser, so
    # it is here whether the visitor is still on the page or came back later.
    answered = await pending.last_answer(session_id)
    if answered and answered.get("status") == pending.ANSWERED:
        await pending.mark_delivered(answered["id"])
        reply = handoff.answer_reply(text, answered.get("answer", ""))
        state["handoff"] = handoff.state_payload(answered, delivered=True)
        await remember(reply)
        return reply

    # A question already with Mohamed: the visitor either leaves a contact
    # method for it or keeps talking about something else.
    open_item = await pending.open_enquiry(session_id)

    verdict = scan_input(text)
    context = {"session_id": session_id, "message": text}

    if open_item:
        contact = handoff.find_contact(text)
        if contact and not (open_item.get("contact") or "").strip():
            updated = await handoff.attach_contact(open_item, contact)
            reply = handoff.contact_saved_reply(text, contact)
            state["handoff"] = handoff.state_payload(updated or open_item)
            await remember(reply)
            return reply

    if verdict.action == BLOCK:
        await notifier.send(
            format_alert(
                kind=verdict.category,
                visitor_message=text,
                summary=verdict.reason,
                session_id=session_id,
            ),
            category=verdict.category,
            meta={"session_id": session_id, "matched": verdict.matched[:120]},
        )
        log.warning("blocked %s from %s", verdict.category, session_id)
        reply = SAFE_REFUSALS.get(verdict.category, SAFE_REFUSALS["abuse"])
        await remember(reply)
        return reply

    if verdict.category == "sensitive":
        # Private data never reaches the model: fixed withholding answer + alert.
        record = await notifier.send(
            format_alert(
                kind="sensitive",
                visitor_message=text,
                summary=verdict.reason,
                session_id=session_id,
            ),
            category="sensitive",
            meta={"session_id": session_id, "source": "guardrail"},
        )
        delivered = bool(record.get("delivered")) or record.get("error") == "duplicate"
        reply = (
            "I can't share personal or private details, but I've passed your question to Mohamed and he "
            "answers those himself."
            if delivered
            else SAFE_REFUSALS["sensitive"]
        )
        await remember(reply)
        return reply

    reply = ""
    agent = None
    if settings.llm_configured:
        try:
            agent = build_agent(settings, notifier, context)
        except Exception as exc:
            log.exception("agent build failed: %s", exc)
            agent = None

    if agent is not None:
        messages = _clean_history(history)
        if not messages:
            try:
                messages = await store.get_history(session_id)
            except Exception as exc:
                log.warning("could not read history for %s: %s", session_id, exc)
                messages = []
        messages = messages + [{"role": "user", "content": text}]
        try:
            result = await agent.ainvoke({"messages": messages})
            reply = extract_reply(result)
        except Exception as exc:
            log.exception("model call failed: %s", exc)
            reply = ""

    if not reply:
        reply = await offline_answer(text, verdict, notifier, context)

    reply = sanitize_output(reply)

    # Safety net 1: a business-sensitive message must reach Mohamed even if the
    # model forgot to call the tool.
    if verdict.escalated and notifier.sent_count == 0 and not context.get("handoff"):
        await escalate(
            notifier,
            context,
            verdict.category,
            f"{verdict.reason} (raised by the guardrail, the model did not escalate)",
        )

    # Safety net 2: a reply that admits it does not know, with nobody asked.
    if not context.get("handoff") and handoff.looks_unsure(reply) and not verdict.escalated:
        result = await escalate(
            notifier,
            context,
            "unanswered",
            "the assistant said it did not have the answer, so the question was passed on",
        )
        if not result["delivered"]:
            # Nobody was told, so the visitor must not be left thinking they were.
            reply = f"{reply}\n\n{handoff.not_sent_reply(text)}"

    if context.get("handoff"):
        # Whatever the model wrote, the visitor gets the one message that says
        # what is happening and how not to wait for it.
        reply = handoff.waiting_reply(text)
        state["handoff"] = handoff.state_payload(context["handoff"])
    elif open_item:
        reply = f"{reply}\n\n{handoff.still_waiting_tail(text)}"
        state["handoff"] = handoff.state_payload(open_item)

    await remember(reply)
    return reply
