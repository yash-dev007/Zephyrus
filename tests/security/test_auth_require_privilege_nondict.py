import types

import pytest
from fastapi import HTTPException

from src import auth_helpers
from src.auth_helpers import require_privilege


class _Mgr:
    def __init__(self, privs):
        self._privs = privs

    def get_privileges(self, user):
        return self._privs


def _request(mgr):
    state = types.SimpleNamespace(auth_manager=mgr)
    return types.SimpleNamespace(app=types.SimpleNamespace(state=state))


@pytest.mark.parametrize(("privileges", "status"), [(["do_x"], 503), ({"do_x": False}, 403)])
def test_require_privilege_fails_closed(monkeypatch, privileges, status):
    monkeypatch.setattr(auth_helpers, "require_user", lambda request: "bob")
    with pytest.raises(HTTPException) as exc:
        require_privilege(_request(_Mgr(privileges)), "do_x")
    assert exc.value.status_code == status
