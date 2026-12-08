"""HTTP layer: one endpoint around talk_with_assistant.

Local:      uvicorn service:app --port 8010
Vercel:     api/index.py re-exports `app` from here.
"""
from __future__ import annotations

import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from portfolio_assistant import talk_with_assistant_async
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

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        history = [turn.model_dump() for turn in request.history] if request.history else None
        try:
            reply = await talk_with_assistant_async(request.message, request.session_id, history)
        except Exception:  # a visitor must never see a bare error page
            logging.getLogger("portfolio_assistant").exception("chat failed unexpectedly")
            reply = FRIENDLY_ERROR
        return ChatResponse(reply=reply)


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
        items = await get_pending_store().list()
        now = time.time()
        after = max(1, settings.reminder_after_minutes) * 60
        pending = []
        for item in items:
            created = float(item.get("created_at") or now)
            age = int((now - created) // 60)
            pending.append(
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
            "count": len(pending),
            "overdue": sum(1 for item in pending if item["overdue"]),
            "reminder_after_minutes": settings.reminder_after_minutes,
            "pending": pending,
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
