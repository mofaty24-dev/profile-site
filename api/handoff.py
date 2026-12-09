"""GET/POST /api/handoff - the visitor's open question and Mohamed's answer.

Vercel maps this file to /api/handoff, the same way api/chat.py becomes
/api/chat. GET is the visitor's poll; POST carries a contact method or an
answer.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from service import app  # noqa: E402,F401
