"""The Plex servers a plex.tv sign-in owns, and which of a server's addresses answers.

The token a server is reached with is its ``accessToken`` from plex.tv. For a server the account
owns that is the sign-in's own token, so the sign-in is never signed out: that would revoke the
token mediaman keeps.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso

#: The plex.tv identity of setup's sign-in. Apart from the one Profile links accounts with, since
#: that flow signs its token out, and plex.tv may hand one device the same token twice.
_CLIENT_ID_KEY = "plex_setup_client_id"
_NAME_MAX = 80
_VERSION_MAX = 40
_URI_MAX = 512
#: Enough for a server's local, remote and https addresses; the rest are not tried.
MAX_TRIES = 8
_TOKEN_RE = re.compile(r"[\x21-\x7e]{1,1024}")
_FLAGS = {"true": True, "1": True, "false": False, "0": False}


@dataclass(frozen=True, slots=True)
class Server:
    name: str
    token: str = field(repr=False)
    #: Its addresses, local ones first and relays last.
    uris: tuple[str, ...]
    #: The Plex Media Server version plex.tv lists for it, or empty.
    version: str = ""
    #: Its machine identifier, which each of its addresses must answer with.
    machine_id: str = ""


def client_id(conn: sqlite3.Connection) -> str:
    """This install's identifier at plex.tv for setup's sign-in, made on first use."""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (_CLIENT_ID_KEY, str(uuid.uuid4()), now_iso()),
        )
    return get_string_setting(conn, _CLIENT_ID_KEY)


def _flag(value: object) -> bool:
    return _FLAGS.get(str(value).lower(), False)


def _uris(connections: object) -> tuple[str, ...]:
    if not isinstance(connections, list):
        return ()
    ranked: list[tuple[int, str]] = []
    for conn in connections:
        if not isinstance(conn, dict):
            continue
        uri = conn.get("uri")
        if not isinstance(uri, str) or not uri.startswith(("http://", "https://")):
            continue
        if len(uri) > _URI_MAX:
            continue
        rank = 2 if _flag(conn.get("relay")) else 0 if _flag(conn.get("local")) else 1
        ranked.append((rank, uri))
    ranked.sort(key=lambda pair: pair[0])
    return tuple(dict.fromkeys(uri for _rank, uri in ranked))


def owned_servers(resources: list[object]) -> list[Server]:
    """The Plex servers in a plex.tv ``/resources`` answer that the account owns."""
    servers: list[Server] = []
    for res in resources:
        if not isinstance(res, dict):
            continue
        if "server" not in str(res.get("provides") or "").split(","):
            continue
        token = res.get("accessToken")
        machine_id = res.get("clientIdentifier")
        if not isinstance(machine_id, str) or not machine_id:
            continue
        if not _flag(res.get("owned")) or not isinstance(token, str):
            continue
        if not _TOKEN_RE.fullmatch(token):
            continue
        uris = _uris(res.get("connections"))
        if not uris:
            continue
        raw = "".join(c for c in str(res.get("name") or "") if c.isprintable()).strip()
        version = "".join(c for c in str(res.get("productVersion") or "") if c.isprintable())
        servers.append(
            Server(
                name=raw[:_NAME_MAX] or "Plex Media Server",
                token=token,
                uris=uris,
                version=version.strip()[:_VERSION_MAX],
                machine_id=machine_id,
            )
        )
    return servers


def answering_address(server: Server, answers: Callable[[str, str], bool]) -> str | None:
    """The first of *server*'s addresses where ``answers(uri, token)`` is true, trying at most
    ``MAX_TRIES`` of them."""
    return next((uri for uri in server.uris[:MAX_TRIES] if answers(uri, server.token)), None)
