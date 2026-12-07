# Mohamed Fathy - portfolio site

Static portfolio at the root, plus the AI assistant under `/api`.

## AI assistant

- `api/chat.py` - `POST /api/chat` (Vercel maps the file to the path, no rewrite)
- `api/health.py` - `GET /api/health`
- `service.py` - the FastAPI app both of them expose
- `portfolio_assistant/` - guardrails, LangChain agent on Groq, escalation tools, Telegram via aiogram
- `assistant.js` - the chat widget; `index.html` loads it with one extra script tag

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
