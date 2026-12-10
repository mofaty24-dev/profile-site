"""Telegram escalation through aiogram, with an always-on local audit log."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any

MAX_TEXT = 3500  # Telegram caps a message at 4096 characters


class Notifier:
    """Sends escalation messages to Mohamed's Telegram chat.

    Every attempt is appended to a JSONL audit file, delivered or not, so a
    failed send never loses the lead. Identical alerts inside the dedupe
    window are dropped to keep his phone quiet.
    """

    def __init__(
        self,
        token: str = "",
        chat_id: str = "",
        api_base: str = "",
        log_path: str = "",
        dedupe_seconds: int = 600,
    ) -> None:
        self.token = token
        self.chat_id = chat_id
        self.api_base = api_base
        self.log_path = log_path
        self.dedupe_seconds = dedupe_seconds
        self.sent_count = 0
        self.records: list[dict[str, Any]] = []
        self._recent: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def _write_log(self, record: dict[str, Any]) -> None:
        self.records.append(record)
        if not self.log_path:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.log_path)) or ".", exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:  # never let logging break a visitor's reply
            pass

    async def send(self, text: str, category: str = "general", meta: dict | None = None) -> dict[str, Any]:
        text = (text or "").strip()[:MAX_TEXT]
        fingerprint = f"{category}:{text[:200]}"
        now = time.time()
        if fingerprint in self._recent and now - self._recent[fingerprint] < self.dedupe_seconds:
            record = {"ts": _now(), "category": category, "text": text, "delivered": False, "error": "duplicate"}
            self._write_log(record)
            return record
        self._recent[fingerprint] = now

        record: dict[str, Any] = {
            "ts": _now(),
            "category": category,
            "text": text,
            "meta": meta or {},
            "delivered": False,
            "error": None,
        }
        if not self.configured:
            record["error"] = "telegram_not_configured"
            self._write_log(record)
            return record
        try:
            record["message_id"] = await self._send_aiogram(text)
            record["delivered"] = True
            self.sent_count += 1
        except Exception as exc:  # network, bad token, wrong chat id
            record["error"] = f"{type(exc).__name__}: {exc}"
        if record["delivered"]:
            await self._copy_to_email(record)
        self._write_log(record)
        try:  # archive every alert, so nothing lives only on his phone
            from .pending import record_alert

            await record_alert(
                {
                    "ts": record["ts"],
                    "category": category,
                    "text": text,
                    "delivered": record["delivered"],
                    "error": record.get("error"),
                    "meta": record.get("meta", {}),
                    "email": record.get("email"),
                }
            )
        except Exception:  # never break a reply because the archive failed
            pass
        return record

    async def _copy_to_email(self, record: dict[str, Any]) -> None:
        """Send the same alert to Mohamed's inbox through Resend."""
        try:
            from .config import get_settings
            from .mailer import send_email

            settings = get_settings()
            if not settings.email_configured:
                return
            record["email"] = await send_email(
                api_key=settings.resend_api_key,
                to=settings.escalation_email,
                subject=f"Portfolio assistant: {record['category']} alert",
                text=record["text"],
                sender=settings.escalation_email_from,
            )
        except Exception as exc:
            record["email"] = {"delivered": False, "error": f"{type(exc).__name__}: {exc}"}

    async def _send_aiogram(self, text: str) -> Any:
        from aiogram import Bot
        from aiogram.client.session.aiohttp import AiohttpSession

        session = None
        if self.api_base:
            from aiogram.client.telegram import TelegramAPIServer

            session = AiohttpSession(api=TelegramAPIServer.from_base(self.api_base))
        bot = Bot(token=self.token, session=session)
        try:
            message = await bot.send_message(chat_id=self.chat_id, text=text, disable_web_page_preview=True)
            return getattr(message, "message_id", None)
        finally:
            await bot.session.close()

    async def reply(self, text: str) -> bool:
        """Send a short confirmation back to Mohamed's chat. Never raises."""
        if not self.configured:
            return False
        try:
            await self._send_aiogram(text[:MAX_TEXT])
            return True
        except Exception as exc:  # a failed confirmation must not fail the answer
            self._write_log(
                {
                    "ts": _now(),
                    "category": "confirmation",
                    "text": text,
                    "delivered": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            return False


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def format_alert(
    kind: str,
    visitor_message: str,
    summary: str = "",
    session_id: str = "",
    reply: str = "",
    contact: str = "",
    answer_url: str = "",
    ref: str = "",
) -> str:
    labels = {
        "contact": "Message for you from a visitor",
        "job": "Job / work enquiry",
        "sensitive": "Sensitive request",
        "injection": "Injection or attack attempt",
        "abuse": "Abuse",
        "general": "Escalation",
        "unanswered": "Question the assistant could not answer",
    }
    # A test must be unmistakable: a fake session or a message that says TEST
    # is labelled as one at the very top, on Telegram and in the email copy.
    is_test = session_id.strip().lower().startswith("test") or visitor_message.strip().upper().startswith("TEST")
    heading = f"[portfolio assistant] {labels.get(kind, kind)}"
    lines = [f"TEST - {heading}" if is_test else heading]
    if summary:
        lines.append(f"Why: {summary}")
    if contact:
        lines.append(f"Visitor contact: {contact}")
    lines.append(f"Visitor said: {visitor_message.strip()[:900]}")
    if reply:
        lines.append(f"Assistant replied: {reply.strip()[:400]}")
    if session_id:
        lines.append(f"Session: {session_id}")
    if ref:
        lines.append(f"Ref: #{ref}")
    if answer_url:
        lines.append("")
        lines.append(f"Answer here: {answer_url}")
        lines.append("(Or reply to this message and I will send your answer to the visitor.)")
    return "\n".join(lines)
