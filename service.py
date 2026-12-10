"""HTTP layer: one endpoint around talk_with_assistant.

Local:      uvicorn service:app --port 8010
Vercel:     api/index.py re-exports `app` from here.
"""
from __future__ import annotations

import html
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from portfolio_assistant import handoff, pending, talk_with_assistant_async
from portfolio_assistant.assistant import get_store
from portfolio_assistant.config import get_settings
from portfolio_assistant.notify import Notifier, format_alert
from portfolio_assistant.pending import get_pending_store, list_alerts


class Turn(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(default="default", max_length=64)
    history: list[Turn] | None = None


class ChatResponse(BaseModel):
    reply: str
    handoff: dict[str, Any] | None = None


class HandoffAction(BaseModel):
    action: str = Field(default="contact", pattern="^(contact|answer)$")
    session_id: str = Field(default="", max_length=64)
    id: str = Field(default="", max_length=64)
    contact: str = Field(default="", max_length=200)
    answer: str = Field(default="", max_length=4000)


FRIENDLY_ERROR = (
    "Something on my side just failed, so I could not answer that. Please send it again in a moment. "
    "If it keeps happening, email Mohamed at mofaty24@gmail.com and he answers those himself."
)


class ReminderAction(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    action: str = Field(default="resolve", pattern="^(resolve|nudge)$")


DEMO_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Portfolio assistant</title>
<style>
body{font:16px/1.5 system-ui,sans-serif;max-width:640px;margin:40px auto;padding:0 16px;background:#0b0f14;color:#e8edf2}
h1{font-size:18px;font-weight:600}
#log{border:1px solid #223;border-radius:8px;padding:12px;min-height:220px;white-space:pre-wrap}
#log .u{color:#7dd3fc}#log .a{color:#e8edf2}
form{display:flex;gap:8px;margin-top:12px}
input{flex:1;padding:10px;border-radius:6px;border:1px solid #223;background:#0f1620;color:#e8edf2}
button{padding:10px 16px;border-radius:6px;border:0;background:#3b82f6;color:#fff;cursor:pointer}
</style></head><body>
<h1>Mohamed's portfolio assistant</h1>
<div id="log"></div>
<form id="f"><input id="m" placeholder="Ask about his projects, skills or services" autocomplete="off"><button>Send</button></form>
<script>
const log=document.getElementById('log'), m=document.getElementById('m'), f=document.getElementById('f');
const sid='demo-'+Math.random().toString(36).slice(2);
f.addEventListener('submit',async e=>{
  e.preventDefault(); const text=m.value.trim(); if(!text) return;
  log.innerHTML+=`<span class="u">you: ${text}</span>\\n`; m.value='';
  const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text,session_id:sid})});
  const d=await r.json(); log.innerHTML+=`<span class="a">assistant: ${d.reply||d.detail||'error'}</span>\\n`;
  log.scrollTop=log.scrollHeight;
});
</script></body></html>"""


OPERATOR_CSS = """
body{font:16px/1.5 system-ui,-apple-system,sans-serif;max-width:720px;margin:0 auto;padding:20px 16px 60px;background:#0b0f14;color:#e8edf2}
h1{font-size:19px;margin:0 0 4px}
p.sub{color:#8aa0b4;font-size:13px;margin:0 0 20px}
.card{border:1px solid #22303d;border-radius:12px;padding:16px;margin:0 0 16px;background:#0f1620}
.meta{color:#8aa0b4;font-size:12px;margin:0 0 10px}
.q{font-size:15px;margin:0 0 12px;white-space:pre-wrap}
textarea{width:100%;box-sizing:border-box;min-height:96px;border-radius:8px;border:1px solid #22303d;background:#0b131b;color:#e8edf2;padding:10px;font:inherit;font-size:15px}
button{margin-top:10px;padding:11px 18px;border-radius:8px;border:0;background:#35f48a;color:#04120b;font-weight:600;font-size:15px;cursor:pointer}
button:disabled{opacity:.55}
.ok{color:#35f48a;font-size:13px;margin-top:8px}
.empty{color:#8aa0b4}
"""

OPERATOR_JS = """
document.querySelectorAll('[data-send]').forEach(function (btn) {
  btn.addEventListener('click', async function () {
    var card = btn.closest('.card');
    var box = card.querySelector('textarea');
    var text = box.value.trim();
    if (!text) { box.focus(); return; }
    btn.disabled = true;
    var key = new URLSearchParams(location.search).get('key') || '';
    try {
      var res = await fetch('/api/handoff', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'x-reminder-key': key },
        body: JSON.stringify({ action: 'answer', id: card.dataset.id, answer: text })
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      card.innerHTML = '<p class="q">Answer sent. The visitor sees it on their next check.</p>';
    } catch (err) {
      btn.disabled = false;
      card.querySelector('.ok').textContent = 'Could not send: ' + err.message;
    }
  });
});
"""


def render_operator_page(items: list[dict[str, Any]], nudge_minutes: int) -> str:
    """The page Mohamed opens from the alert to answer without opening a repo."""
    cards = []
    for item in items:
        age = int((time.time() - float(item.get("created_at") or time.time())) // 60)
        contact = html.escape(item.get("contact") or "not given")
        question = html.escape(item.get("question") or "")
        summary = html.escape(item.get("summary") or "")
        # A visitor who asked again while waiting: show every question he is
        # answering here, not just the first one.
        follow_ups = "".join(
            f'<p class="q">{html.escape(str(more))}</p>'
            for more in (item.get("extra_questions") or [])
            if str(more).strip()
        )
        cards.append(
            f'<div class="card" data-id="{html.escape(str(item.get("id") or ""))}">'
            f'<p class="meta">#{html.escape(str(item.get("id") or ""))} - waiting {age} min - contact: {contact}</p>'
            f'<p class="q">{question}</p>'
            f"{follow_ups}"
            + (f'<p class="meta">{summary}</p>' if summary else "")
            + '<textarea placeholder="Type your answer. It goes to the visitor exactly as written."></textarea>'
            '<button type="button" data-send>Send answer</button><p class="ok"></p>'
            "</div>"
        )
    body = "".join(cards) or '<p class="empty">No question is waiting for an answer.</p>'
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Portfolio assistant - answer a visitor</title>"
        f"<style>{OPERATOR_CSS}</style></head><body>"
        "<h1>Answer a visitor</h1>"
        f'<p class="sub">Questions the assistant could not answer. It nudges you once after '
        f'{nudge_minutes} minute{"s" if nudge_minutes != 1 else ""}. You can also reply to the alert in Telegram.</p>'
        f"{body}"
        f"<script>{OPERATOR_JS}</script>"
        "</body></html>"
    )


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Mohamed Fathy portfolio assistant",
        version="1.0.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
        max_age=86400,
    )

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        store = get_store()
        return {
            "status": "ok",
            "model": settings.chain[0] if settings.chain else "offline-fallback",
            "chain": list(settings.chain),
            "llm_configured": settings.llm_configured,
            "telegram_configured": settings.telegram_configured,
            "state": store.name,
            "state_persistent": store.persistent,
            "reminders_configured": bool(settings.reminder_key),
            "email_configured": settings.email_configured,
        }

    def _notifier() -> Notifier:
        return Notifier(
            token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            api_base=settings.telegram_api_base,
            log_path=settings.escalation_log,
        )

    async def _nudge_if_due() -> None:
        """One reminder per question that has waited too long. Never raises."""
        try:
            await handoff.nudge_due(settings, _notifier())
        except Exception:
            logging.getLogger("portfolio_assistant").warning("nudge sweep failed", exc_info=True)

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        history = [turn.model_dump() for turn in request.history] if request.history else None
        state: dict[str, Any] = {}
        try:
            reply = await talk_with_assistant_async(
                request.message, request.session_id, history, state
            )
        except Exception:  # a visitor must never see a bare error page
            logging.getLogger("portfolio_assistant").exception("chat failed unexpectedly")
            reply = FRIENDLY_ERROR
        await _nudge_if_due()
        return ChatResponse(reply=reply, handoff=state.get("handoff"))

    # --- human in the loop -------------------------------------------------
    # The visitor's page polls this while it is open. The answer is stored on
    # the server, so this is only the delivery channel, never the record.
    @app.get("/api/handoff")
    async def handoff_state(session_id: str = "") -> dict[str, Any]:
        if not session_id:
            return {"status": "none"}
        await _nudge_if_due()
        answered = await pending.last_answer(session_id)
        if answered and answered.get("status") == pending.ANSWERED:
            await pending.mark_delivered(answered["id"])
            return handoff.state_payload(answered, delivered=False)
        if answered and answered.get("status") == pending.DELIVERED:
            return handoff.state_payload(answered, delivered=True)
        open_item = await pending.open_enquiry(session_id)
        if open_item:
            return handoff.state_payload(open_item)
        return {"status": "none"}

    @app.post("/api/handoff")
    async def handoff_action(request: Request, body: HandoffAction) -> dict[str, Any]:
        if body.action == "contact":
            item = await pending.open_enquiry(body.session_id)
            if item is None:
                raise HTTPException(status_code=404, detail="No open question for that session")
            contact = body.contact.strip() or handoff.find_contact(body.contact)
            if not contact:
                raise HTTPException(status_code=400, detail="Send an email address or a phone number")
            updated = await pending.set_contact(item["id"], contact)
            return handoff.state_payload(updated or item)

        # action == "answer": Mohamed's reply, from the operator page or a
        # phone shortcut. Same key as the other operator endpoints.
        _check_reminder_key(request)
        if not body.answer.strip():
            raise HTTPException(status_code=400, detail="Empty answer")
        items = await pending.list_open()
        target = next((i for i in items if body.id and i.get("id") == body.id), None)
        if target is None and body.session_id:
            target = next((i for i in items if i.get("session_id") == body.session_id), None)
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            raise HTTPException(status_code=404, detail="No matching open question")
        updated = await pending.set_answer(target["id"], body.answer)
        return {"answered": target["id"], "state": handoff.state_payload(updated or target)}

    # --- Mohamed's answer, straight from Telegram ---------------------------
    # Set the webhook once with setWebhook; then replying to an alert message in
    # his chat is the answer, and this stores it for the waiting visitor.
    @app.post("/api/telegram")
    async def telegram_webhook(request: Request) -> dict[str, Any]:
        # Fail closed. This endpoint can answer a visitor in Mohamed's name, so
        # an unauthenticated call must never reach the matching logic. The
        # secret is TELEGRAM_WEBHOOK_SECRET, or the reminder key already
        # configured when no separate webhook secret is set.
        secret = settings.telegram_webhook_secret or settings.reminder_key
        if not secret:
            raise HTTPException(status_code=503, detail="Webhook secret is not configured")
        sent = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not secrets.compare_digest(sent, secret):
            raise HTTPException(status_code=401, detail="Unauthorized")
        try:
            update = await request.json()
        except Exception:
            return {"ok": True, "ignored": "unreadable update"}
        message = update.get("message") or update.get("edited_message") or {}
        chat_id = str((message.get("chat") or {}).get("id", ""))
        text = (message.get("text") or "").strip()
        if not text:
            return {"ok": True, "ignored": "no text"}
        if settings.telegram_chat_id and chat_id != str(settings.telegram_chat_id):
            # Anyone else messaging the bot gets nothing at all.
            return {"ok": True, "ignored": "not the owner"}

        notifier = _notifier()
        items = await pending.list_open()
        if not items:
            await notifier.reply("No question is waiting for an answer right now.")
            return {"ok": True, "ignored": "no open question"}

        target = None
        replied_to = (message.get("reply_to_message") or {}).get("message_id")
        if replied_to:
            # Any alert sent for an enquiry resolves to it: a second question
            # joins the same enquiry, so both alerts point at the same record.
            target = next(
                (
                    i
                    for i in items
                    if i.get("alert_message_id") == replied_to
                    or replied_to in (i.get("alert_message_ids") or [])
                ),
                None,
            )
        if target is None:
            match = re.match(r"^#([0-9a-f]{6,10})\b[\s:,-]*(.*)$", text, re.DOTALL)
            if match:
                target = next((i for i in items if i.get("id") == match.group(1)), None)
                if target is not None and match.group(2).strip():
                    text = match.group(2).strip()
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            listing = "\n".join(
                f"#{i.get('id')} - {(i.get('question') or '')[:120]}" for i in items[:10]
            )
            await notifier.reply(
                "Which question is this for? Reply to the alert message, or start with the code:\n"
                + listing
            )
            return {"ok": True, "ignored": "ambiguous"}

        await pending.set_answer(target["id"], text)
        await notifier.reply(
            f"Sent to the visitor: {(target.get('question') or '')[:80]}\n"
            f"Answer: {text[:300]}"
        )
        return {"ok": True, "answered": target["id"]}

    # --- the one-tap answer page in the alert -------------------------------
    @app.get("/api/operator", response_class=HTMLResponse)
    async def operator_page(key: str = "") -> str:
        if not settings.reminder_key or not secrets.compare_digest(key, settings.reminder_key):
            raise HTTPException(status_code=401, detail="Unauthorized")
        items = await pending.list_open()
        return render_operator_page(items, settings.handoff_nudge_minutes)


    # --- follow-up reminders -------------------------------------------------
    # Protected by REMINDER_KEY: this is an operator endpoint, not a public one.
    def _check_reminder_key(request: Request) -> None:
        if not settings.reminder_key:
            raise HTTPException(status_code=503, detail="Reminders are not configured")
        sent = request.headers.get("x-reminder-key", "")
        if not secrets.compare_digest(sent, settings.reminder_key):
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.get("/api/reminders")
    async def list_reminders(request: Request) -> dict[str, Any]:
        _check_reminder_key(request)
        # Only questions Mohamed has not answered yet are reminders. The local
        # list is called rows, not pending: a local named pending would shadow
        # the pending module for the whole function and blow up the line above.
        items = [i for i in await get_pending_store().list() if i.get("status") == pending.OPEN]
        now = time.time()
        after = max(1, settings.reminder_after_minutes) * 60
        rows = []
        for item in items:
            created = float(item.get("created_at") or now)
            age = int((now - created) // 60)
            rows.append(
                {
                    "id": item.get("id"),
                    "contact": item.get("contact"),
                    "question": item.get("question"),
                    "summary": item.get("summary"),
                    "category": item.get("category"),
                    "session_id": item.get("session_id"),
                    "age_minutes": age,
                    "nudged_at": item.get("nudged_at"),
                    "overdue": (now - created) >= after and not item.get("nudged_at"),
                }
            )
        return {
            "count": len(rows),
            "overdue": sum(1 for item in rows if item["overdue"]),
            "reminder_after_minutes": settings.reminder_after_minutes,
            "pending": rows,
        }

    @app.get("/api/alerts")
    async def recent_alerts(request: Request) -> dict[str, Any]:
        _check_reminder_key(request)
        items = await list_alerts(limit=50)
        return {"count": len(items), "alerts": items}

    @app.post("/api/reminders")
    async def act_on_reminder(request: Request, action: ReminderAction) -> dict[str, Any]:
        _check_reminder_key(request)
        store = get_pending_store()
        items = {item.get("id"): item for item in await store.list()}
        item = items.get(action.id)
        if item is None:
            raise HTTPException(status_code=404, detail="Unknown enquiry")
        if action.action == "resolve":
            await store.resolve(action.id)
            return {"resolved": action.id}
        notifier = Notifier(
            token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
            api_base=settings.telegram_api_base,
            log_path=settings.escalation_log,
        )
        alert = format_alert(
            kind="general",
            visitor_message=item.get("question", ""),
            summary=(
                "Still unanswered: "
                + (item.get("summary") or "a visitor enquiry")
                + f" ({int((time.time() - float(item.get('created_at') or time.time())) // 60)} min old). "
                + f"Reply to {item.get('contact') or 'the visitor'}."
            ),
            session_id=item.get("session_id", ""),
            contact=item.get("contact", ""),
        )
        record = await notifier.send(alert, category="general", meta={"source": "reminder", "id": action.id})
        if record.get("delivered") or record.get("error") == "duplicate":
            await store.mark_nudged(action.id)
            return {"nudged": action.id, "delivered": bool(record.get("delivered"))}
        raise HTTPException(status_code=502, detail="Telegram did not accept the reminder")

    static_dir = Path(__file__).resolve().parent
    serve_static = os.getenv("SERVE_STATIC", "0") == "1" or not os.getenv("VERCEL")
    if serve_static and (static_dir / "index.html").exists():
        # Local run: serve the real portfolio exactly as Vercel does. On Vercel
        # the CDN serves these files and only /api/* reaches this app.
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
    else:
        @app.get("/", response_class=HTMLResponse)
        async def index() -> str:
            return DEMO_PAGE

    return app


app = create_app()
