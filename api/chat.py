"""POST /api/chat - the portfolio assistant endpoint.

Vercel maps this file to /api/chat. No rewrite needed: the static site stays
at the root and only /api/* reaches Python.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from service import app  # noqa: E402,F401
