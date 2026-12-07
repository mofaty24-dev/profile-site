"""Email copies of escalations, through Resend's free transactional API.

The point is monitoring: every alert that reaches Mohamed's Telegram also
lands in his inbox, so a reply never depends on someone watching a phone.

Sending is best effort. A mail failure must never stop the Telegram alert or
the visitor's reply.
"""
from __future__ import annotations

import logging

log = logging.getLogger("portfolio_assistant")

RESEND_ENDPOINT = "https://api.resend.com/emails"


async def send_email(api_key: str, to: str, subject: str, text: str, sender: str) -> dict:
    """Send one plain-text email. Returns {delivered, id|error}."""
    if not (api_key and to):
        return {"delivered": False, "error": "email_not_configured"}
    try:
        import httpx

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                RESEND_ENDPOINT,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"from": sender, "to": [to], "subject": subject[:180], "text": text[:20000]},
            )
            body = {}
            try:
                body = response.json()
            except Exception:
                body = {}
            if response.status_code >= 300:
                return {"delivered": False, "error": f"resend_{response.status_code}: {body.get('message', '')}"}
            return {"delivered": True, "id": body.get("id")}
    except Exception as exc:
        log.warning("escalation email failed: %s", exc)
        return {"delivered": False, "error": f"{type(exc).__name__}: {exc}"}
