from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mediaman.web.mcp import confirm
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller
from tests.unit.web.mcp.conftest import connect


def _caller(conn, name, token_user_conn_id):
    uid = conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()["id"]
    return McpCaller(
        user_id=uid, username=name, role="admin", connection_id=token_user_conn_id, client_name="C"
    )


@pytest.fixture
def caller(conn):
    connect(conn, "alice")
    conn_id = conn.execute("SELECT id FROM mcp_connections").fetchone()["id"]
    marker = set_caller(_caller(conn, "alice", conn_id))
    yield
    reset_caller(marker)


def test_a_code_confirms_the_stored_payload_once(conn, caller):
    code = confirm.preview("delete", {"ids": [1, 2]}, "d1", conn=conn)

    found = confirm.confirm("delete", code, conn=conn)
    assert (found.payload, found.digest) == ({"ids": [1, 2]}, "d1")
    found.take()

    with pytest.raises(ToolError):
        confirm.confirm("delete", code, conn=conn)


def test_a_refusal_before_the_action_leaves_the_code_unspent(conn, caller):
    code = confirm.preview("delete", {}, "d", conn=conn)

    confirm.confirm("delete", code, conn=conn)  # peeked, then refused for a password

    assert confirm.confirm("delete", code, conn=conn).digest == "d"


def test_two_confirms_racing_for_one_code_run_one_action(conn, caller):
    code = confirm.preview("delete", {}, "d", conn=conn)
    first = confirm.confirm("delete", code, conn=conn)
    second = confirm.confirm("delete", code, conn=conn)

    first.take()
    with pytest.raises(ToolError):
        second.take()


def test_a_code_does_not_confirm_another_action(conn, caller):
    code = confirm.preview("delete", {}, "d", conn=conn)
    with pytest.raises(ToolError):
        confirm.confirm("cancel", code, conn=conn)


def test_another_users_connection_cannot_use_the_code(conn, caller):
    code = confirm.preview("delete", {}, "d", conn=conn)
    connect(conn, "bob")
    bob_conn = conn.execute(
        "SELECT c.id FROM mcp_connections c JOIN admin_users u ON u.id = c.user_id"
        " WHERE u.username = 'bob'"
    ).fetchone()["id"]
    marker = set_caller(_caller(conn, "bob", bob_conn))
    try:
        with pytest.raises(ToolError):
            confirm.confirm("delete", code, conn=conn)
    finally:
        reset_caller(marker)
