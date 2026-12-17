"""Tests for auth policy endpoint and password length validation."""

import asyncio
import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from tests.helpers.import_state import clear_module


def _real_core_package():
    root = Path(__file__).resolve().parent.parent
    core_path = str(root / "core")
    core = sys.modules.get("core")
    if core is None:
        core = types.ModuleType("core")
        sys.modules["core"] = core
    core.__path__ = [core_path]
    clear_module("core.auth")
    return core


def _auth_module():
    _real_core_package()
    return importlib.import_module("core.auth")


def _make_manager(tmp_path):
    auth_mod = _auth_module()
    auth_mod._hash_password = lambda password: f"hash:{password}"
    auth_mod._verify_password = lambda password, hashed: hashed == f"hash:{password}"
    auth_path = tmp_path / "auth.json"
    mgr = auth_mod.AuthManager(str(auth_path))
    return mgr


async def _immediate_to_thread(fn, *args, **kwargs):
    return fn(*args, **kwargs)


# ── AuthManager.policy() ───────────────────────────────────────────────


def test_policy_returns_password_min_length(tmp_path):
    mgr = _make_manager(tmp_path)
    policy = mgr.policy()
    assert policy["password_min_length"] == 8


def test_policy_returns_reserved_usernames(tmp_path):
    mgr = _make_manager(tmp_path)
    policy = mgr.policy()
    assert "internal-tool" in policy["reserved_usernames"]
    assert "api" in policy["reserved_usernames"]
    assert "demo" in policy["reserved_usernames"]
    assert "system" in policy["reserved_usernames"]
    assert isinstance(policy["reserved_usernames"], list)


def test_policy_returns_signup_enabled(tmp_path):
    mgr = _make_manager(tmp_path)
    policy = mgr.policy()
    assert policy["signup_enabled"] is False  # default


def test_policy_returns_session_days(tmp_path):
    mgr = _make_manager(tmp_path)
    policy = mgr.policy()
    assert policy["session_days"] == 7


# ── GET /api/auth/policy endpoint ──────────────────────────────────────


def _policy_endpoint(auth_manager):
    sys.modules.pop("routes.auth_routes", None)
    _real_core_package()
    from routes.auth_routes import setup_auth_routes

    router = setup_auth_routes(auth_manager)
    for route in router.routes:
        if getattr(route, "path", None) == "/api/auth/policy":
            return route.endpoint
    raise AssertionError("policy route not found")


def test_policy_endpoint_returns_dict(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint = _policy_endpoint(mgr)
    result = asyncio.run(endpoint())
    assert isinstance(result, dict)
    assert "password_min_length" in result
    assert "reserved_usernames" in result
    assert "signup_enabled" in result
    assert "session_days" in result


def test_policy_endpoint_values_match_manager(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint = _policy_endpoint(mgr)
    result = asyncio.run(endpoint())
    assert result == mgr.policy()


# ── Password length validation ─────────────────────────────────────────


def _setup_endpoint(auth_manager):
    sys.modules.pop("routes.auth_routes", None)
    _real_core_package()
    from routes.auth_routes import SetupRequest, setup_auth_routes

    router = setup_auth_routes(auth_manager)
    for route in router.routes:
        if getattr(route, "path", None) == "/api/auth/setup":
            return route.endpoint, SetupRequest
    raise AssertionError("setup route not found")


def _signup_endpoint(auth_manager):
    sys.modules.pop("routes.auth_routes", None)
    _real_core_package()
    from routes.auth_routes import SignupRequest, setup_auth_routes

    router = setup_auth_routes(auth_manager)
    for route in router.routes:
        if getattr(route, "path", None) == "/api/auth/signup":
            return route.endpoint, SignupRequest
    raise AssertionError("signup route not found")


def _change_password_endpoint(auth_manager):
    sys.modules.pop("routes.auth_routes", None)
    _real_core_package()
    from routes.auth_routes import ChangePasswordRequest, setup_auth_routes

    router = setup_auth_routes(auth_manager)
    for route in router.routes:
        if getattr(route, "path", None) == "/api/auth/change-password":
            return route.endpoint, ChangePasswordRequest
    raise AssertionError("change-password route not found")


def test_setup_rejects_short_password(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SetupRequest(username="admin", password="short")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400
    assert "8 characters" in exc.value.detail


def test_signup_rejects_short_password(tmp_path):
    mgr = _make_manager(tmp_path)
    mgr.create_user("admin", "admin-password", is_admin=True)
    mgr.signup_enabled = True
    endpoint, SignupRequest = _signup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SignupRequest(username="newuser", password="short")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400
    assert "8 characters" in exc.value.detail


def test_change_password_rejects_short_password(tmp_path):
    mgr = _make_manager(tmp_path)
    mgr.create_user("alice", "old-password", is_admin=False)
    endpoint, ChangePasswordRequest = _change_password_endpoint(mgr)
    request = SimpleNamespace(
        cookies={"zephyrus_session": "current-token"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    # Mock get_username_for_token to return alice
    mgr.get_username_for_token = MagicMock(return_value="alice")
    body = ChangePasswordRequest(current_password="old-password", new_password="short")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400
    assert "8 characters" in exc.value.detail


def test_setup_accepts_exactly_min_length_password(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SetupRequest(username="admin", password="12345678")

    result = asyncio.run(endpoint(body=body, request=request))

    assert result == {"ok": True, "message": "Admin account created"}


def test_setup_rejected_once_configured(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    result = asyncio.run(endpoint(body=SetupRequest(username="admin", password="admin-password"), request=request))
    assert result == {"ok": True, "message": "Admin account created"}

    # Fresh router (fresh rate limiter) against the now-configured manager:
    # the is_configured gate, not the limiter, must reject the second setup.
    endpoint2, SetupRequest2 = _setup_endpoint(mgr)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint2(body=SetupRequest2(username="mallory", password="mallory-password"), request=request))
    assert exc.value.status_code == 400
    assert "mallory" not in mgr.users


def test_setup_rejects_seven_char_password(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SetupRequest(username="admin", password="1234567")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400


# ── Login "remember me" cookie lifetime ────────────────────────────────


class _CapturingResponse:
    """Stand-in for fastapi.Response that records set_cookie kwargs."""

    def __init__(self):
        self.cookie_kwargs = None

    def set_cookie(self, **kwargs):
        self.cookie_kwargs = kwargs


def _login_endpoint(auth_manager):
    sys.modules.pop("routes.auth_routes", None)
    _real_core_package()
    from routes.auth_routes import LoginRequest, setup_auth_routes

    router = setup_auth_routes(auth_manager)
    for route in router.routes:
        if getattr(route, "path", None) == "/api/auth/login":
            return route.endpoint, LoginRequest
    raise AssertionError("login route not found")


def test_remember_cookie_max_age_matches_token_ttl(tmp_path):
    auth_mod = _auth_module()
    mgr = _make_manager(tmp_path)
    mgr.create_user("alice", "alice-password", is_admin=False)
    endpoint, LoginRequest = _login_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    response = _CapturingResponse()
    body = LoginRequest(username="alice", password="alice-password", remember=True)

    result = asyncio.run(endpoint(body=body, request=request, response=response))

    assert result == {"ok": True, "username": "alice"}
    # The persistent cookie must outlive neither more nor less than the token.
    assert response.cookie_kwargs["max_age"] == auth_mod.TOKEN_TTL


def test_no_remember_omits_cookie_max_age(tmp_path):
    mgr = _make_manager(tmp_path)
    mgr.create_user("bob", "bob-password", is_admin=False)
    endpoint, LoginRequest = _login_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    response = _CapturingResponse()
    body = LoginRequest(username="bob", password="bob-password", remember=False)

    asyncio.run(endpoint(body=body, request=request, response=response))

    # Without "remember", the cookie is a session cookie (no max_age).
    assert "max_age" not in response.cookie_kwargs


# ── Reserved-username / bcrypt 72-byte regressions ─────────────────────
# Route handlers checked reserved names with .lower() but no .strip(), while
# AuthManager strips — so " demo " slipped past the route check and surfaced
# as a misleading 409/500 instead of 403. And bcrypt >= 5 raises ValueError
# on >72-byte passwords, which used to 500 the login/setup/signup routes.


def test_signup_rejects_reserved_username_with_surrounding_spaces(tmp_path):
    mgr = _make_manager(tmp_path)
    mgr.create_user("admin", "admin-password", is_admin=True)
    mgr.signup_enabled = True
    endpoint, SignupRequest = _signup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SignupRequest(username=" demo ", password="alice-password")

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 403
    assert "demo" not in mgr.users


def test_signup_rejects_password_over_72_bytes(tmp_path):
    mgr = _make_manager(tmp_path)
    mgr.create_user("admin", "admin-password", is_admin=True)
    mgr.signup_enabled = True
    endpoint, SignupRequest = _signup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SignupRequest(username="newuser", password="y" * 100)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400
    assert "72" in exc.value.detail
    assert "newuser" not in mgr.users


def test_setup_rejects_password_over_72_bytes(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SetupRequest(username="admin", password="y" * 100)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))

    assert exc.value.status_code == 400
    assert "72" in exc.value.detail
    assert not mgr.is_configured


def test_verify_password_unknown_user_still_runs_bcrypt_check(tmp_path):
    auth_mod = _auth_module()
    calls = []

    def _recording_verify(password, hashed):
        calls.append((password, hashed))
        return False

    auth_mod._hash_password = lambda password: f"hash:{password}"
    auth_mod._verify_password = _recording_verify
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    mgr.create_user("alice", "alice-password", is_admin=False)
    calls.clear()

    assert mgr.verify_password("ghost", "whatever-password") is False
    # Dummy-hash check ran (timing equalization), not an early return.
    assert len(calls) == 1
    assert calls[0][1] == auth_mod._timing_dummy_hash()


def test_overlong_password_fails_closed_with_real_bcrypt(tmp_path):
    auth_mod = _auth_module()  # real bcrypt, no mocks
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))

    # Creation rejects >72-byte passwords instead of raising ValueError.
    assert mgr.create_user("alice", "y" * 100) is False
    assert "alice" not in mgr.users

    assert mgr.create_user("alice", "alice-password") is True
    # Verify returns False (not a 500) for over-long candidates...
    assert mgr.verify_password("alice", "y" * 100) is False
    # ...and for unknown users (dummy-hash path).
    assert mgr.verify_password("ghost", "whatever-password") is False
    # Password change to an over-long value is refused; old password intact.
    assert mgr.change_password("alice", "alice-password", "y" * 100) is False
    assert mgr.verify_password("alice", "alice-password") is True


# ── Review-fix regressions: legacy hashes, corrupt rows, byte boundary ────


def test_policy_returns_password_max_bytes(tmp_path):
    mgr = _make_manager(tmp_path)
    assert mgr.policy()["password_max_bytes"] == 72


def test_setup_accepts_password_of_exactly_72_utf8_bytes(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    # "é" is 2 UTF-8 bytes: 36 chars == exactly 72 bytes.
    body = SetupRequest(username="admin", password="é" * 36)
    assert len(body.password.encode("utf-8")) == 72
    result = asyncio.run(endpoint(body=body, request=request))
    assert result == {"ok": True, "message": "Admin account created"}


def test_setup_rejects_password_of_74_utf8_bytes(tmp_path):
    mgr = _make_manager(tmp_path)
    endpoint, SetupRequest = _setup_endpoint(mgr)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    body = SetupRequest(username="admin", password="é" * 37)
    assert len(body.password.encode("utf-8")) == 74
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(body=body, request=request))
    assert exc.value.status_code == 400
    assert "72" in exc.value.detail
    assert not mgr.is_configured


def test_legacy_truncated_hash_still_verifies(tmp_path):
    # bcrypt <5 silently truncated >72-byte passwords at hash time, so a
    # pre-upgrade row holds hash(first 72 bytes). The correct over-long
    # password must still verify under bcrypt >=5.
    auth_mod = _auth_module()  # real bcrypt
    legacy_hash = auth_mod.bcrypt.hashpw(
        b"y" * 72, auth_mod.bcrypt.gensalt()
    ).decode("utf-8")
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "alice-password") is True
    mgr._config["users"]["alice"]["password_hash"] = legacy_hash
    mgr._save()

    assert mgr.verify_password("alice", "y" * 100) is True
    assert mgr.verify_password("alice", "y" * 72) is True
    assert mgr.verify_password("alice", "z" * 100) is False


def test_non_string_stored_hash_fails_closed_not_500(tmp_path):
    auth_mod = _auth_module()  # real bcrypt
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "alice-password") is True
    mgr._config["users"]["alice"]["password_hash"] = 123
    mgr._save()

    assert auth_mod._verify_password("pw", 123) is False
    assert auth_mod._verify_password("pw", {"x": 1}) is False
    assert mgr.verify_password("alice", "alice-password") is False


def test_hash_password_rejects_overlong_even_if_bcrypt_truncates(tmp_path, monkeypatch):
    # Simulate bcrypt <5 semantics (silent truncation, no ValueError): the
    # explicit byte check in _hash_password must still refuse.
    auth_mod = _auth_module()
    monkeypatch.setattr(
        auth_mod.bcrypt, "hashpw", lambda pw, salt: pw[: auth_mod.PASSWORD_MAX_BYTES]
    )
    with pytest.raises(ValueError):
        auth_mod._hash_password("y" * 100)

    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "y" * 100) is False
    assert "alice" not in mgr.users


def test_change_password_returns_false_if_user_deleted_mid_change(tmp_path):
    auth_mod = _auth_module()  # real bcrypt
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "alice-password") is True

    real_hash = auth_mod._hash_password

    def _deleting_hash(password):
        # Simulate a concurrent admin delete landing after the current-
        # password verify but before change_password takes the lock.
        mgr._config.get("users", {}).pop("alice", None)
        return real_hash(password)

    auth_mod._hash_password = _deleting_hash
    assert mgr.change_password("alice", "alice-password", "new-password-123") is False


def test_change_password_returns_false_if_hash_changes_mid_change(tmp_path):
    auth_mod = _auth_module()  # real bcrypt
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "alice-password") is True

    real_hash = auth_mod._hash_password

    def _concurrent_change_hash(password):
        # Simulate a concurrent password change (or delete+recreate under
        # the same username) landing after the current-password verify:
        # the stored hash no longer matches the verified one, so the
        # in-flight change must not overwrite it.
        mgr._config["users"]["alice"]["password_hash"] = real_hash("concurrent-password")
        return real_hash(password)

    auth_mod._hash_password = _concurrent_change_hash
    assert mgr.change_password("alice", "alice-password", "new-password-123") is False
    assert mgr.verify_password("alice", "concurrent-password") is True
    assert mgr.verify_password("alice", "new-password-123") is False


def test_change_password_fails_closed_on_corrupt_user_row(tmp_path):
    auth_mod = _auth_module()  # real bcrypt
    mgr = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert mgr.create_user("alice", "alice-password") is True

    # Missing password_hash (partially-written/hand-edited auth.json):
    # must return False, not raise KeyError out of the route.
    mgr._config["users"]["alice"] = {"is_admin": False}
    mgr._save()
    assert mgr.change_password("alice", "alice-password", "new-password-123") is False

    # Non-dict user record: same fail-closed contract as verify_password.
    mgr._config["users"]["alice"] = "oops"
    mgr._save()
    assert mgr.change_password("alice", "alice-password", "new-password-123") is False
