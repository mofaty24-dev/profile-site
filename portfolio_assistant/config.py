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
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_api_base: str
    escalation_log: str
    upstash_redis_rest_url: str
    upstash_redis_rest_token: str
    allowed_origins: tuple[str, ...]
    max_message_chars: int
    rate_limit_per_hour: int
    temperature: float

    @property
    def llm_configured(self) -> bool:
        return bool(self.groq_api_key)

    @property
    def telegram_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env("GROQ_MODEL", "openai/gpt-oss-120b"),
        groq_api_base=_env("GROQ_API_BASE"),
        telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        telegram_api_base=_env("TELEGRAM_API_BASE"),
        escalation_log=_env("ESCALATION_LOG", os.path.join(os.getcwd(), "escalations.jsonl")),
        upstash_redis_rest_url=_env("UPSTASH_REDIS_REST_URL"),
        upstash_redis_rest_token=_env("UPSTASH_REDIS_REST_TOKEN"),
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
