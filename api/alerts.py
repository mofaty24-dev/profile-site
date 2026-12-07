"""GET /api/alerts - recent escalations, newest first.

Guarded by the REMINDER_KEY header. Same app as /api/chat; Vercel maps this
file to /api/alerts so the route exists on the deployment.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from service import app  # noqa: E402,F401
