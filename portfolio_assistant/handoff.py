"""Human in the loop: a question the assistant cannot answer goes to Mohamed.

The flow this module owns:

1. The assistant hits a question it cannot answer from what it knows. It sends
   the question to Mohamed and tells the visitor, in the same message, that it
   has asked him and is waiting, and that the visitor can leave an email or
   WhatsApp number if they would rather not wait.
2. The visitor's page polls for the answer while it is open. If the visitor
   leaves, their contact (if they left one) is already stored with the question.
3. If Mohamed has not answered after HANDOFF_NUDGE_MINUTES, he is nudged once.
4. When he answers, the answer is stored against the visitor's session and the
   visitor's next poll shows it. A visitor who comes back on the same browser
   still finds it, because the session id and the answer both live server-side.

Nothing here is stored in the browser except the session id.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from . import pending

log = logging.getLogger("portfolio_assistant")

ARABIC = re.compile(r"[\u0600-\u06FF]")

# A visitor leaving their own contact details: email, phone, or @handle.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]{2,}")
PHONE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
HANDLE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{3,}")

WAITING_EN = (
    "I don't have that detail, so I've asked Mohamed and I'm waiting for his reply.\n\n"
    "If you would rather not wait, leave your email or WhatsApp number here and he will "
    "continue with you there instead."
)
WAITING_AR = (
    "الحتة دي مش عندي، فسألت محمد ومستني رده.\n\n"
    "ولو مش عايز تستنى، سيب إيميلك أو رقم واتساب هنا وهو هيكمل معاك هناك."
)

STILL_WAITING_EN = (
    "Mohamed hasn't replied yet. I'll show you his answer here the moment it comes in.\n\n"
    "If you would rather not wait, leave your email or WhatsApp number and he will "
    "continue with you there instead."
)
STILL_WAITING_AR = (
    "محمد لسه ما ردش. أول ما يرد هعرضلك رده هنا.\n\n"
    "ولو مش عايز تستنى، سيب إيميلك أو رقم واتساب وهو هيكمل معاك هناك."
)

STILL_WAITING_TAIL_EN = "Still waiting on Mohamed for your earlier question; his answer will appear here."
STILL_WAITING_TAIL_AR = "لسه مستني رد محمد على سؤالك اللي فات، ورده هيظهر هنا."

CONTACT_SAVED_EN = "Saved: {contact}. I've passed it to Mohamed with your question. His answer will appear here too, and if you close the page he'll continue with you on {contact}."
CONTACT_SAVED_AR = "تمام، سجلت {contact}. بعتها لمحمد مع سؤالك. رده هيظهر هنا كمان، ولو قفلت الصفحة هيكمل معاك على {contact}."

ANSWER_HEAD_EN = "Mohamed answered:"
ANSWER_HEAD_AR = "محمد رد عليك:"

NOT_UNDERSTOOD_EN = "I did not catch a contact there. Send your email address or your phone number and I will pass it to Mohamed."
NOT_UNDERSTOOD_AR = "مش لاقي بيانات تواصل في الرسالة. ابعت إيميلك أو رقم تليفونك وأنا أوصلهم لمحمد."

# The alert to Mohamed did not go through: say so, and give the visitor the one
# route that works without him. Never let the chat imply it was passed on.
NOT_SENT_EN = (
    "I couldn't send your message through just now, so please email Mohamed directly at "
    "mofaty24@gmail.com. He answers those himself."
)
NOT_SENT_AR = (
    "مش قادر أوصل رسالتك دلوقتي، فابعت لمحمد على mofaty24@gmail.com وهو هيرد عليك بنفسه."
)


# A reply that admits the assistant does not know something. Used as a safety
# net: if the model says this without asking Mohamed, the question still goes
# to him, because "I don't have that" with nobody asked leaves the visitor
# with nothing.
UNSURE = re.compile(
    r"\bi (do not|don't) have (that|this|the|any)\b|\bi (am|'m) not sure\b|\bi cannot (answer|confirm)\b"
    r"|\bnot (something|anything) i (can|am able to)\b|\b(i|that) (is|'s) not in (my|the) (facts|knowledge|notes)\b"
    r"|\bno (detail|information) (about|on) (that|this)\b|\bمش عندي\b|\bمعنديش\b|\bمش متأكد\b|\bمش عارف\b|\bماعرفش\b",
    re.IGNORECASE,
)


def looks_unsure(text: str) -> bool:
    return bool(UNSURE.search(text or ""))


def is_arabic(text: str) -> bool:
    return bool(ARABIC.search(text or ""))


def find_contact(text: str) -> str:
    """The visitor's own email, phone or handle in their message, or ""."""
    text = text or ""
    for pattern in (EMAIL, PHONE, HANDLE):
        match = pattern.search(text)
        if match:
            return match.group(0).strip()
    return ""


def waiting_reply(visitor_text: str) -> str:
    return WAITING_AR if is_arabic(visitor_text) else WAITING_EN


def still_waiting_reply(visitor_text: str) -> str:
    return STILL_WAITING_AR if is_arabic(visitor_text) else STILL_WAITING_EN


def still_waiting_tail(visitor_text: str) -> str:
    return STILL_WAITING_TAIL_AR if is_arabic(visitor_text) else STILL_WAITING_TAIL_EN


def contact_saved_reply(visitor_text: str, contact: str) -> str:
    template = CONTACT_SAVED_AR if is_arabic(visitor_text) else CONTACT_SAVED_EN
    return template.format(contact=contact)


def not_understood_reply(visitor_text: str) -> str:
    return NOT_UNDERSTOOD_AR if is_arabic(visitor_text) else NOT_UNDERSTOOD_EN


def not_sent_reply(visitor_text: str) -> str:
    return NOT_SENT_AR if is_arabic(visitor_text) else NOT_SENT_EN


def answer_reply(visitor_text: str, answer: str) -> str:
    head = ANSWER_HEAD_AR if is_arabic(visitor_text) else ANSWER_HEAD_EN
    return f"{head}\n\n{answer.strip()}"


def public_answer_url(settings) -> str:
    """The one-tap page where Mohamed reads the question and types the answer.

    It is in every alert, so the answer path works even before the Telegram
    webhook is wired up: he can answer from his phone in two taps.
    """
    if not settings.reminder_key:
        return ""
    base = (settings.public_base_url or "").rstrip("/")
    if not base:
        return ""
    return f"{base}/api/operator?key={settings.reminder_key}"


def waiting_minutes(item: dict[str, Any]) -> int:
    created = float(item.get("created_at") or time.time())
    return max(0, int((time.time() - created) // 60))


def state_payload(item: dict[str, Any] | None, *, delivered: bool = False) -> dict[str, Any]:
    """What the visitor's page needs to know about its pending question."""
    if not item:
        return {"status": "none"}
    answer = (item.get("answer") or "").strip()
    return {
        "id": item.get("id"),
        "status": item.get("status", pending.OPEN),
        "question": item.get("question", ""),
        "answer": answer,
        # ready to show: the same wording the chat path uses, in the visitor's
        # language, so a poll and a message render identically
        "answer_text": answer_reply(item.get("question") or "", answer) if answer else "",
        "contact_saved": bool(item.get("contact")),
        "waiting_minutes": waiting_minutes(item),
        "delivered": delivered,
    }


async def start(
    *,
    session_id: str,
    question: str,
    summary: str,
    category: str,
    contact: str = "",
    alert_message_id: Any = None,
) -> dict[str, Any] | None:
    """Open one enquiry: the question Mohamed still has to answer."""
    return await pending.record_enquiry(
        session_id=session_id,
        contact=contact,
        question=question,
        summary=summary,
        category=category,
        alert_message_id=alert_message_id,
    )


async def attach_contact(item: dict[str, Any], contact: str) -> dict[str, Any] | None:
    return await pending.set_contact(item.get("id", ""), contact)


async def answer(enquiry_id: str, text: str) -> dict[str, Any] | None:
    return await pending.set_answer(enquiry_id, text)


async def nudge_due(settings, notifier) -> list[dict[str, Any]]:
    """Nudge Mohamed once about each question that has waited too long.

    Called from the visitor's poll, from any chat request and from the operator
    page, so it needs no scheduler of its own. Each enquiry is nudged at most
    once: nudged_at is written before the send is attempted.
    """
    after = max(1, int(settings.handoff_nudge_minutes)) * 60
    due = []
    try:
        for item in await pending.list_open():
            if item.get("nudged_at"):
                continue
            created = float(item.get("created_at") or time.time())
            if time.time() - created < after:
                continue
            due.append(item)
    except Exception:
        log.warning("could not check for enquiries to nudge", exc_info=True)
        return []

    for item in due:
        try:
            await pending.get_pending_store().mark_nudged(item["id"])
        except Exception:
            log.warning("could not mark enquiry nudged", exc_info=True)
            continue
        minutes = waiting_minutes(item)
        text = (
            f"[portfolio assistant] Still unanswered ({minutes} min)\n"
            f"Visitor asked: {(item.get('question') or '')[:600]}\n"
            f"Contact: {item.get('contact') or 'not given'}\n"
            f"Answer: {public_answer_url(settings) or 'open /api/operator with your key'}"
        )
        try:
            await notifier.send(text, category="general", meta={"source": "nudge", "id": item["id"]})
        except Exception:
            log.warning("could not send nudge", exc_info=True)
    return due
