"""SSE encoding for the agent loop."""
from __future__ import annotations

import json


def sse(payload: dict) -> str:
    """Encode one Server-Sent Event data frame."""
    return f"data: {json.dumps(payload)}\n\n"
