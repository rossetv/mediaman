"""Getting a lost file again is an ask, and takes the leave to ask, even where it only joins
another's or wants episodes."""

# The fixtures of the get-again tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from tests.unit.web.watch.test_get_again import (  # noqa: F401
    FILM,
    SHOW,
    _again,
    _asked_by,
    _body,
    client,
    home,
    pressed,
)

SAID = "Asking for titles is switched off for you."


def _switch_off(conn, username: str) -> None:
    conn.execute("UPDATE admin_users SET may_ask = 0 WHERE username = ?", (username,))
    conn.commit()


@pytest.mark.parametrize("first", [None, "alex"], ids=["lost", "already on its way"])
@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episodes"])
def test_switched_off_a_lost_title_is_not_asked_for(client, home, pressed, conn, url, first):
    home.film.unlink()
    home.episode(2).unlink()
    if first:
        assert _again(client, url, first, **_body(url)).status_code == 200
    _switch_off(conn, "mia")
    before = (_asked_by(home), home.film_stands(), home.held(), list(pressed))

    answer = _again(client, url, "mia", **_body(url))

    assert (answer.status_code, answer.json()["message"]) == (403, SAID)
    assert (_asked_by(home), home.film_stands(), home.held(), list(pressed)) == before
