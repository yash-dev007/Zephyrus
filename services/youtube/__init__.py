# services/youtube/__init__.py
"""YouTube service — URL parsing and comments."""

from .youtube_handler import (
    is_youtube_url,
    extract_youtube_id,
    fetch_youtube_comments,
    format_comments_for_context,
)

__all__ = [
    "is_youtube_url",
    "extract_youtube_id",
    "fetch_youtube_comments",
    "format_comments_for_context",
]
