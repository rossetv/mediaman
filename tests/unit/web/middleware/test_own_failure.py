"""A press that fails gives its reason through a proxy that keeps a 502 and a 504 to itself."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.web.responses import respond_err


@pytest.fixture
def failing(conn):
    """The whole app, with a route of each status that answers every method."""
    set_connection(conn)
    app = create_app()

    @app.api_route("/login/fails/{status}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def fails(status: int):
        return respond_err("unreachable", status=status, message="Plex didn’t answer.")

    return TestClient(app, headers={"Origin": "http://testserver"})


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("status", [502, 504])
def test_no_press_is_answered_with_what_a_proxy_puts_its_own_page_over(failing, method, status):
    reply = failing.request(method, f"/login/fails/{status}")

    assert (reply.status_code, reply.json()["message"]) == (500, "Plex didn’t answer.")


def test_every_other_failure_and_every_read_keeps_its_status(failing):
    assert failing.post("/login/fails/503").status_code == 503
    assert failing.get("/login/fails/502").status_code == 502
