import pytest


def test_src_and_service_youtube_are_same_module():
    """Both historical import paths must resolve to one module object so
    behavior and module-level state cannot diverge again."""
    import src.youtube_handler as src_yt
    import services.youtube.youtube_handler as svc_yt

    assert src_yt is svc_yt


@pytest.mark.parametrize(
    "url,expected",
    [
        # Classic watch URLs across the youtube.com hosts.
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtube.com/watch?v=dQw4w9WgXcQ&t=42s", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        # YouTube Music shares the same paths and must resolve.
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        # Short links.
        ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=ab_cd", "dQw4w9WgXcQ"),
        # Player/embed and the legacy /v/ embed.
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ/", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/v/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        # Shorts and live — previously unrecognized, so the chat pipeline
        # dropped them entirely (excluded from web-fetch as a YouTube URL, but
        # no id meant no transcript fetch either).
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ?feature=share", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        # Host matching is case-insensitive.
        ("https://WWW.YouTube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        # Non-video paths and non-YouTube hosts yield no id.
        ("https://www.youtube.com/", None),
        ("https://www.youtube.com/feed/subscriptions", None),
        ("https://example.com/watch?v=dQw4w9WgXcQ", None),
        ("https://vimeo.com/76979871", None),
    ],
)
def test_extract_youtube_id(url, expected):
    from src.youtube_handler import extract_youtube_id

    assert extract_youtube_id(url) == expected


def test_shorts_url_is_recognized_and_extractable():
    """A Shorts URL is treated as a YouTube link (so the chat pipeline excludes
    it from generic web-fetch). It must therefore yield an id, or the video is
    silently dropped — fetched by neither path."""
    from src.youtube_handler import is_youtube_url, extract_youtube_id

    url = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
    assert is_youtube_url(url)
    assert extract_youtube_id(url) == "dQw4w9WgXcQ"
