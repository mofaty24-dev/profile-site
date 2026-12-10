# Mohamed Fathy - portfolio site

Static portfolio at the root, plus the AI assistant under `/api`.

## AI assistant

- `api/chat.py` - `POST /api/chat` (Vercel maps the file to the path, no rewrite)
- `api/health.py` - `GET /api/health`
- `service.py` - the FastAPI app both of them expose
- `portfolio_assistant/` - guardrails, LangChain agent on Groq, escalation tools, Telegram via aiogram
- `assistant.js` - the chat widget; `index.html` loads it with one extra script tag
- `portfolio_assistant/handoff.py` - the human-in-the-loop flow (below)

Run the whole site locally, exactly as deployed:

    pip install -r requirements.txt
    cp .env.example .env        # fill the keys
    uvicorn service:app --port 8010

Environment variables (Vercel: Project -> Settings -> Environment Variables,
add to Preview and Production, then redeploy):

| Name | Value |
| --- | --- |
| `GROQ_API_KEY` | free key from console.groq.com/keys |
| `GROQ_MODEL` | `openai/gpt-oss-120b` (default; `openai/gpt-oss-20b` also works) |
| `TELEGRAM_BOT_TOKEN` | from @BotFather |
| `TELEGRAM_CHAT_ID` | `2073733137` |
| `UPSTASH_REDIS_REST_URL` | optional; keeps chat history and rate limits across instances |
| `UPSTASH_REDIS_REST_TOKEN` | optional, same as above |
| `ALLOWED_ORIGINS` | optional; comma-separated origins allowed to call the API |

## Human in the loop

When the assistant cannot answer a question from its facts, it does not guess.
It asks Mohamed, tells the visitor it is waiting, and offers the visitor the
option of leaving a contact method instead of waiting. His answer comes back to
the visitor through the same chat.

1. The model calls `ask_mohamed` (or the guardrail does it for a job, pricing,
   sensitive or unanswered question). The question is stored on the server,
   keyed to the visitor's session id, and sent to Mohamed's Telegram with a
   one-tap answer link. The question is stored first and the alert carries its
   `Ref: #id`, so every alert he can answer names the question it belongs to.
   If the alert cannot be sent, the stored question is closed again rather than
   left waiting on him. A second question from a visitor who already has one
   waiting joins the same enquiry, and a reply to either alert answers it.
2. The visitor sees: "I don't have that detail, so I've asked Mohamed and I'm
   waiting for his reply. If you would rather not wait, leave your email or
   WhatsApp number here and he will continue with you there instead."
3. If they leave an email, phone or @handle, it is stored with the question.
4. After `HANDOFF_NUDGE_MINUTES` (default 10) he is nudged once, never twice.
5. He answers either by replying to the alert in Telegram, or on the operator
   page the alert links to. Both write the answer to the stored question.
6. The visitor's page polls `GET /api/handoff?session_id=...` every 15 seconds
   while it is open and shows the answer. The session id lives in localStorage
   and the answer lives in Redis, so a visitor who closes the page and comes
   back on the same browser still finds it.

Nothing about the exchange is kept in the browser except the session id, so a
closed tab cannot lose the answer.

| Endpoint | Who calls it |
| --- | --- |
| `GET /api/handoff?session_id=` | the visitor's page: state of their question, and the answer when it exists |
| `POST /api/handoff` | `action: contact` from the page; `action: answer` from the operator page (needs `x-reminder-key`) |
| `POST /api/telegram` | Telegram, when Mohamed replies to an alert |
| `GET /api/operator?key=` | the one-tap answer page linked from every alert |

Telegram replies need the webhook registered once, after deploying:

    curl -X POST "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook" \
      -d "url=https://mohamed-fathy-portfolio-omega.vercel.app/api/telegram" \
      -d "secret_token=$TELEGRAM_WEBHOOK_SECRET" \
      -d "allowed_updates=[\"message\"]"

`secret_token` is required: the handler fails closed, refusing every call when
no secret is configured, and comparing the `X-Telegram-Bot-Api-Secret-Token`
header against `TELEGRAM_WEBHOOK_SECRET`. With no separate webhook secret set it
falls back to `REMINDER_KEY`, which is already configured, so the webhook can be
registered without adding an environment variable. Registering a webhook makes
Telegram drop any updates still queued for getUpdates.

Without the webhook the operator link in the alert still works, so the flow
never depends on it. Only messages from `TELEGRAM_CHAT_ID` are accepted.

Tests, no model and no Telegram needed:

    python -m unittest discover -s tests -v
