"""POST /api/telegram - Telegram calls this when Mohamed answers an alert.

Register it once with setWebhook (see README). Only messages from Mohamed's
own chat id are accepted.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from service import app  # noqa: E402,F401
