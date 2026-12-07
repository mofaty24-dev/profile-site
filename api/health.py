"""GET /api/health - liveness and configuration check."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from service import app  # noqa: E402,F401
