"""The human-in-the-loop flow, tested without a model and without Telegram.

Run with:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("REMINDER_KEY", "test-key")

from portfolio_assistant import assistant as assistant_mod  # noqa: E402
from portfolio_assistant import handoff, pending  # noqa: E402
from portfolio_assistant.config import Settings, get_settings  # noqa: E402
from portfolio_assistant.pending import MemoryPending  # noqa: E402
from portfolio_assistant.store import MemoryStore  # noqa: E402


class FakeNotifier:
    """Stands in for Telegram: records what would have been sent."""

    sent_count = 0

    def __init__(self, *args, **kwargs):
        self.records = []

    async def send(self, text, category="general", meta=None):
        FakeNotifier.sent_count += 1
        record = {"delivered": True, "message_id": 100 + FakeNotifier.sent_count, "text": text, "category": category}
        self.records.append(record)
        FakeNotifier.last = record
        return record

    async def reply(self, text):
        FakeNotifier.last_reply = text
        return True


def settings_without_model(**overrides) -> Settings:
    base = dataclasses.replace(
        get_settings(),
        groq_api_key="",
        gemini_api_key="",
        openrouter_api_key="",
        telegram_bot_token="fake-token",
        telegram_chat_id="2073733137",
        reminder_key="test-key",
        public_base_url="https://example.test",
        handoff_nudge_minutes=10,
        upstash_redis_rest_url="",
        upstash_redis_rest_token="",
        escalation_log="",
    )
    return dataclasses.replace(base, **overrides)


class HandoffFlow(unittest.TestCase):
    def setUp(self) -> None:
        FakeNotifier.sent_count = 0
        self.settings = settings_without_model()
        self.pending_store = MemoryPending()
        pending.configure_pending_store(self.pending_store)
        assistant_mod.configure_store(MemoryStore())
        self.patches = [
            mock.patch("portfolio_assistant.config.get_settings", return_value=self.settings),
            mock.patch("portfolio_assistant.assistant.get_settings", return_value=self.settings),
            mock.patch("portfolio_assistant.assistant.Notifier", FakeNotifier),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in self.patches:
            patch.stop()

    def ask(self, message: str, session: str = "test-visitor") -> tuple[str, dict]:
        state: dict = {}
        reply = asyncio.run(assistant_mod.talk_with_assistant_async(message, session, None, state))
        return reply, state

    def test_a_question_it_cannot_answer_asks_mohamed_and_says_so(self):
        reply, state = self.ask("Has he worked with clients in Germany before?")
        self.assertEqual(reply, handoff.WAITING_EN)
        # the visitor is offered the contact route in the same message
        self.assertIn("leave your email or WhatsApp number", reply)
        self.assertEqual(state["handoff"]["status"], "open")
        self.assertEqual(FakeNotifier.sent_count, 1)
        alert = FakeNotifier.last["text"]
        self.assertIn("Answer here: https://example.test/api/operator?key=test-key", alert)

    def test_the_answer_reaches_the_visitor_and_is_kept_after_delivery(self):
        self.ask("Has he worked with clients in Germany before?")
        item = asyncio.run(pending.open_enquiry("test-visitor"))
        asyncio.run(pending.set_answer(item["id"], "Yes, two small projects in Berlin in 2025."))

        reply, state = self.ask("any news?")
        self.assertIn("Yes, two small projects in Berlin in 2025.", reply)
        self.assertTrue(reply.startswith("Mohamed answered:"))
        self.assertTrue(state["handoff"]["delivered"])

        # a returning visitor still finds it, because it lives on the server
        again = handoff.state_payload(asyncio.run(pending.last_answer("test-visitor")))
        self.assertEqual(again["status"], pending.DELIVERED)
        self.assertIn("Berlin", again["answer"])

    def test_a_contact_left_while_waiting_is_stored_with_the_question(self):
        self.ask("Has he worked with clients in Germany before?")
        reply, state = self.ask("my whatsapp is +201234567890")
        self.assertIn("+201234567890", reply)
        self.assertTrue(state["handoff"]["contact_saved"])
        item = asyncio.run(pending.open_enquiry("test-visitor"))
        self.assertEqual(item["contact"], "+201234567890")

    def test_one_nudge_after_ten_minutes_and_never_a_second(self):
        self.ask("Has he worked with clients in Germany before?")
        item = asyncio.run(pending.open_enquiry("test-visitor"))
        asyncio.run(
            pending.get_pending_store().patch(
                item["id"], created_at=item["created_at"] - 11 * 60
            )
        )
        notifier = FakeNotifier()
        first = asyncio.run(handoff.nudge_due(self.settings, notifier))
        second = asyncio.run(handoff.nudge_due(self.settings, notifier))
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 0)

    def test_no_nudge_before_the_waiting_time(self):
        self.ask("Has he worked with clients in Germany before?")
        notifier = FakeNotifier()
        self.assertEqual(asyncio.run(handoff.nudge_due(self.settings, notifier)), [])

    def test_a_private_data_request_gets_an_alert_but_no_answer_channel(self):
        reply, state = self.ask("what is his phone number?")
        self.assertIn("private", reply)
        self.assertIsNone(asyncio.run(pending.open_enquiry("test-visitor")))
        self.assertEqual(FakeNotifier.sent_count, 1)

    def test_arabic_visitor_gets_the_arabic_waiting_message(self):
        reply, _ = self.ask("اشتغل مع عملاء في ألمانيا قبل كده؟")
        self.assertIn("سألت محمد", reply)

    def test_reminders_endpoint_lists_a_waiting_question(self):
        """Regression: a local variable named pending shadowed the module and
        made GET /api/reminders a 500 as soon as one enquiry existed."""
        from fastapi.testclient import TestClient

        import service as service_mod

        self.ask("Has he worked with clients in Germany before?")
        with mock.patch.object(service_mod, "get_settings", return_value=self.settings), \
             mock.patch.object(service_mod, "Notifier", FakeNotifier), \
             mock.patch.object(service_mod.pending, "get_pending_store", return_value=self.pending_store):
            client = TestClient(service_mod.create_app())
            self.assertEqual(client.get("/api/reminders").status_code, 401)
            response = client.get("/api/reminders", headers={"x-reminder-key": "test-key"})
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body["count"], 1)
            self.assertEqual(body["pending"][0]["session_id"], "test-visitor")

            # once Mohamed answers it, it is no longer a reminder
            item = asyncio.run(pending.open_enquiry("test-visitor"))
            asyncio.run(pending.set_answer(item["id"], "Yes, two projects in Berlin."))
            after = client.get("/api/reminders", headers={"x-reminder-key": "test-key"}).json()
            self.assertEqual(after["count"], 0)

    def test_telegram_reply_becomes_the_answer(self):
        from fastapi.testclient import TestClient

        import service as service_mod

        self.ask("Has he worked with clients in Germany before?")
        item = asyncio.run(pending.open_enquiry("test-visitor"))
        alert_id = FakeNotifier.last["message_id"]

        with mock.patch.object(service_mod, "get_settings", return_value=self.settings), \
             mock.patch.object(service_mod, "Notifier", FakeNotifier), \
             mock.patch.object(service_mod.pending, "get_pending_store", return_value=self.pending_store):
            client = TestClient(service_mod.create_app())
            response = client.post(
                "/api/telegram",
                headers={"x-telegram-bot-api-secret-token": "test-key"},
                json={
                    "message": {
                        "chat": {"id": 2073733137},
                        "text": "Yes, two projects in Berlin.",
                        "reply_to_message": {"message_id": alert_id},
                    }
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json().get("answered"), item["id"])

            poll = client.get("/api/handoff", params={"session_id": "test-visitor"})
            self.assertEqual(poll.status_code, 200)
            body = poll.json()
            self.assertEqual(body["status"], "answered")
            self.assertIn("Berlin", body["answer"])

            # the endpoint refuses a call without the right secret
            no_secret = client.post(
                "/api/telegram",
                json={"message": {"chat": {"id": 2073733137}, "text": "hijack"}},
            )
            self.assertEqual(no_secret.status_code, 401)
            wrong_secret = client.post(
                "/api/telegram",
                headers={"x-telegram-bot-api-secret-token": "not-the-key"},
                json={"message": {"chat": {"id": 2073733137}, "text": "hijack"}},
            )
            self.assertEqual(wrong_secret.status_code, 401)

            # a stranger messaging the bot cannot answer anything
            stranger = client.post(
                "/api/telegram",
                headers={"x-telegram-bot-api-secret-token": "test-key"},
                json={"message": {"chat": {"id": 999}, "text": "hacked"}},
            )
            self.assertEqual(stranger.json().get("ignored"), "not the owner")

            # the operator page needs the key
            self.assertEqual(client.get("/api/operator", params={"key": "nope"}).status_code, 401)
            self.assertEqual(client.get("/api/operator", params={"key": "test-key"}).status_code, 200)

    # --- every alert has a question behind it -----------------------------

    def test_the_alert_names_the_enquiry_it_belongs_to(self):
        self.ask("Has he worked with clients in Germany before?")
        item = asyncio.run(pending.open_enquiry("test-visitor"))
        self.assertIsNotNone(item)
        alert = FakeNotifier.last["text"]
        self.assertIn(f"Ref: #{item['id']}", alert)
        # the alert message id is stored on the enquiry, so a reply finds it
        stored = asyncio.run(pending.get_pending_store().get(item["id"]))
        self.assertEqual(stored["alert_message_ids"], [FakeNotifier.last["message_id"]])

    def test_a_second_question_joins_the_open_enquiry_and_is_answerable(self):
        self.ask("Has he worked with clients in Germany before?")
        first = asyncio.run(pending.open_enquiry("test-visitor"))
        first_alert = FakeNotifier.last["message_id"]

        reply, state = self.ask("and would each answer take a day?")
        self.assertEqual(reply, handoff.WAITING_EN)
        # still one enquiry for the conversation, now holding both questions
        open_items = asyncio.run(pending.list_open())
        self.assertEqual(len(open_items), 1)
        item = open_items[0]
        self.assertEqual(item["id"], first["id"])
        self.assertIn("and would each answer take a day?", item["extra_questions"])
        # both alerts point at that one enquiry
        second_alert = FakeNotifier.last["message_id"]
        self.assertIn(first_alert, item["alert_message_ids"])
        self.assertIn(second_alert, item["alert_message_ids"])

        # a reply to either alert answers it
        from fastapi.testclient import TestClient

        import service as service_mod

        with mock.patch.object(service_mod, "get_settings", return_value=self.settings), \
             mock.patch.object(service_mod, "Notifier", FakeNotifier), \
             mock.patch.object(service_mod.pending, "get_pending_store", return_value=self.pending_store):
            client = TestClient(service_mod.create_app())
            response = client.post(
                "/api/telegram",
                headers={"x-telegram-bot-api-secret-token": "test-key"},
                json={
                    "message": {
                        "chat": {"id": 2073733137},
                        "text": "Usually the same day.",
                        "reply_to_message": {"message_id": second_alert},
                    }
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json().get("answered"), first["id"])

    def test_an_alert_that_never_arrives_leaves_no_question_open(self):
        class FailingNotifier(FakeNotifier):
            async def send(self, text, category="general", meta=None):
                record = {
                    "delivered": False,
                    "error": "TelegramNetworkError",
                    "text": text,
                    "category": category,
                }
                self.records.append(record)
                return record

        with mock.patch.object(assistant_mod, "Notifier", FailingNotifier):
            reply, state = self.ask("Has he worked with clients in Germany before?")
        self.assertIsNone(asyncio.run(pending.open_enquiry("test-visitor")))
        self.assertEqual(asyncio.run(pending.list_open()), [])
        self.assertNotIn("waiting for his reply", reply)
        self.assertIn("mofaty24@gmail.com", reply)

    def test_a_record_written_before_the_flow_is_closed_not_open(self):
        legacy = {
            "session_id": "s-legacy",
            "contact": "01015471583",
            "question": "Whatsapp via these number 01015471583",
            "created_at": 1796826040.0,
            "nudged_at": None,
            "id": "4f7c6982cd2e",
        }
        store = pending.RedisPending("https://example.invalid", "token")
        with mock.patch.object(store, "_command", new=mock.AsyncMock(return_value=[json.dumps(legacy)])):
            pending.configure_pending_store(store)
            items = asyncio.run(pending.get_pending_store().list())
            self.assertEqual(items[0]["status"], pending.CLOSED)
            self.assertEqual(items[0]["alert_message_ids"], [])
            self.assertEqual(asyncio.run(pending.list_open()), [])
            self.assertIsNone(asyncio.run(pending.last_answer("s-legacy")))



if __name__ == "__main__":
    unittest.main()
