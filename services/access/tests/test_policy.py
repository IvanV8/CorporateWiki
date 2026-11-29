import pytest

from app.domain.policy import decide

# Expected matrix is independent of the implementation's permission table.
MATRIX = {
    "document.read": (True, True, True),
    "document.write": (False, True, True),
    "document.delete": (False, False, True),
    "space.manage": (False, False, True),
    "chat.ask": (True, True, True),
    "audit.read": (False, False, True),
    "index.admin": (False, False, True),
}


@pytest.mark.parametrize("role,index", [("viewer", 0), ("editor", 1), ("admin", 2)])
@pytest.mark.parametrize("action,expected", MATRIX.items())
def test_matrix(role, index, action, expected):
    allow, _ = decide([role], ["hr"], action, {"type": "document", "space_id": "hr"})
    assert allow is expected[index]


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
@pytest.mark.parametrize("action", MATRIX)
def test_foreign_space_denied(role, action):
    assert decide([role], ["hr"], action, {"type": "space", "id": "private"})[0] is False


@pytest.mark.parametrize("role", ["viewer", "editor", "admin"])
@pytest.mark.parametrize("action", MATRIX)
def test_global_admin_only(role, action):
    assert decide([role], [], action, {"type": "global"})[0] is (role == "admin")


def test_missing_space_and_unknown_action_are_denied():
    assert not decide(["admin"], ["hr"], "document.read", {"type": "document"})[0]
    assert not decide(["admin"], ["hr"], "unknown", {"type": "space", "id": "hr"})[0]
