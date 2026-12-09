"""Configuration loaded from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

try:  # optional, only used when a .env file is present
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


@dataclass(frozen=True)
class Settings:
    groq_api_key: str
    groq_model: str
    groq_api_base: str
    gemini_api_key: str
    gemini_model: str
    openrouter_api_key: str
    openrouter_model: str
    openrouter_base: str
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_api_base: str
    escalation_log: str
    upstash_redis_rest_url: str
    upstash_redis_rest_token: str
    resend_api_key: str
    escalation_email: str
    escalation_email_from: str
    reminder_key: str
    reminder_after_minutes: int
    handoff_nudge_minutes: int
    public_base_url: str
    telegram_webhook_secret: str
    allowed_origins: tuple[str, ...]
    max_message_chars: int
    rate_limit_per_hour: int
    temperature: float

    @property
    def llm_configured(self) -> bool:
        return bool(self.groq_api_key or self.gemini_api_key or self.openrouter_api_key)

    @property
    def chain(self) -> tuple[str, ...]:
        """Providers in the order the model falls back through them."""
        names = []
        if self.groq_api_key:
            names.append(f"groq:{self.groq_model}")
        if self.gemini_api_key:
            names.append(f"gemini:{self.gemini_model}")
        if self.openrouter_api_key:
            names.append(f"openrouter:{self.openrouter_model}")
        return tuple(names)

    @property
    def email_configured(self) -> bool:
        return bool(self.resend_api_key and self.escalation_email)

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env("GROQ_MODEL", "openai/gpt-oss-120b"),
        groq_api_base=_env("GROQ_API_BASE"),
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model=_env("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        openrouter_api_key=_env("OPENROUTER_API_KEY"),
        openrouter_model=_env("OPENROUTER_MODEL", "deepseek/deepseek-chat-v3-0324:free"),
        openrouter_base=_env("OPENROUTER_BASE", "https://openrouter.ai/api/v1"),
        telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        telegram_api_base=_env("TELEGRAM_API_BASE"),
        escalation_log=_env("ESCALATION_LOG", os.path.join(os.getcwd(), "escalations.jsonl")),
        upstash_redis_rest_url=_env("UPSTASH_REDIS_REST_URL"),
        upstash_redis_rest_token=_env("UPSTASH_REDIS_REST_TOKEN"),
        resend_api_key=_env("RESEND_API_KEY"),
        escalation_email=_env("ESCALATION_EMAIL", "mofaty24@gmail.com"),
        escalation_email_from=_env("ESCALATION_EMAIL_FROM", "Portfolio assistant <onboarding@resend.dev>"),
        reminder_key=_env("REMINDER_KEY"),
        reminder_after_minutes=int(_env("REMINDER_AFTER_MINUTES", "180") or 180),
        # The human-in-the-loop nudge: how long a question can wait before
        # Mohamed is reminded once. Ten minutes, as agreed with him.
        handoff_nudge_minutes=int(_env("HANDOFF_NUDGE_MINUTES", "10") or 10),
        # Public origin of the site, used to build the one-tap answer link that
        # every alert carries.
        public_base_url=_env("PUBLIC_BASE_URL", "https://mohamed-fathy-portfolio-omega.vercel.app"),
        # Optional: the secret_token Telegram echoes back on every webhook call.
        telegram_webhook_secret=_env("TELEGRAM_WEBHOOK_SECRET"),
        allowed_origins=tuple(
            origin.strip()
            for origin in _env(
                "ALLOWED_ORIGINS",
                "https://mohamed-fathy-portfolio-omega.vercel.app,http://localhost:3000,"
                "http://localhost:5173,http://127.0.0.1:8000,http://127.0.0.1:8010",
            ).split(",")
            if origin.strip()
        ),
        max_message_chars=int(_env("MAX_MESSAGE_CHARS", "1200")),
        rate_limit_per_hour=int(_env("RATE_LIMIT_PER_HOUR", "30")),
        temperature=float(_env("TEMPERATURE", "0.2")),
    )
