"""Pin the API-bearer gate predicate used by app.AuthMiddleware.

``is_api_bearer_header`` is the pure check extracted from the middleware's
bearer-token branch (same pattern as ``is_cors_preflight`` in
test_cors_preflight.py) so the acceptance rule can be pinned without booting
the full FastAPI app. Negative cases matter: a token issued under the retired
``ody_`` prefix (or any other scheme) must NOT enter the bearer-token path --
it falls through to cookie auth and fails closed.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from core.middleware import is_api_bearer_header


def test_current_prefix_bearer_is_detected():
    assert is_api_bearer_header("Bearer zep_abc123XYZ") is True


def test_retired_prefix_bearer_is_rejected():
    # Tokens issued before the zep_ rename must not authenticate.
    assert is_api_bearer_header("Bearer ody_abc123XYZ") is False


def test_other_schemes_and_malformed_headers_are_rejected():
    assert is_api_bearer_header("Bearer sk-abc123") is False
    assert is_api_bearer_header("Basic dXNlcjpwYXNz") is False
    assert is_api_bearer_header("Bearer zep") is False  # missing "_" separator
    assert is_api_bearer_header("Bearer  zep_abc123") is False  # double space
    assert is_api_bearer_header("bearer zep_abc123") is False  # scheme is case-sensitive


def test_missing_header_is_rejected():
    assert is_api_bearer_header("") is False
    assert is_api_bearer_header(None) is False
