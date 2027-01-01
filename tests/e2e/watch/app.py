"""Start the stand-in app (server.py) and drive its state from a test or a person's shell."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from tests.e2e.watch import states, states_sign_in

ROOT = Path(__file__).resolve().parents[3]


class StateError(RuntimeError):
    """The stand-in refused a control call: an unknown state or step, or a service not set up."""


@dataclass
class WatchApp:
    url: str
    data: Path
    #: name: {"role", "password", "token"}
    people: dict[str, dict[str, str]]

    @property
    def site(self) -> str:
        """The app by the name its ``sign_in_*`` states have it, where passkeys work."""
        return self.url.replace("127.0.0.1", states_sign_in.RP_ID)

    def later(self, minutes: int = 0) -> datetime:
        """Move the app's clock on by *minutes*; what it then reads."""
        return datetime.fromisoformat(self._call("/_watch/later", minutes=minutes)["now"])

    def token(self, who: str) -> str:
        return self.people[who]["token"]

    def get(self, path: str, *, who: str | None = None) -> tuple[int, bytes]:
        """GET *path* from the app, signed in as *who* when given: the status and the body."""
        return self._send("GET", path, who, None)

    def post(self, path: str, body: object, *, who: str) -> tuple[int, bytes]:
        """POST *body* as JSON to *path*, signed in as *who*, from the app's own origin."""
        return self._send("POST", path, who, body)

    def _send(self, method: str, path: str, who: str | None, body: object) -> tuple[int, bytes]:
        # The socket is connected to the address itself: the tests' name lookup sends every
        # host off this machine, where the network is off.
        port = int(self.url.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        conn.sock = socket.socket()
        conn.sock.settimeout(60)
        conn.sock.connect(("127.0.0.1", port))
        try:
            headers = {"Cookie": f"session_token={self.token(who)}"} if who else {}
            payload = None
            if body is not None:
                payload = json.dumps(body)
                headers.update({"Content-Type": "application/json", "Origin": self.url})
            conn.request(method, path, body=payload, headers=headers)
            answer = conn.getresponse()
            return answer.status, answer.read()
        finally:
            conn.close()

    def get_json(self, path: str, *, who: str | None = None) -> Any:
        status, body = self.get(path, who=who)
        if status != 200:
            # The end of it: a traceback's cause is its last line.
            raise StateError(f"GET {path}: {status} {body.decode(errors='replace')[-3000:]}")
        return json.loads(body)

    def _call(self, path: str, **params: object) -> dict[str, Any]:
        answer: dict[str, Any] = self.get_json(f"{path}?{urlencode(params)}" if params else path)
        return answer

    def state(self, name: str, *, play: bool = False) -> dict[str, Any]:
        """Put the app in state *name* (see ``states.STATES``), from nothing. With *play*, its
        timed steps then land by themselves, ``states.MAKING_ROOM_EVERY`` seconds apart."""
        return self._call(f"/_watch/state/{name}", **({"play": "true"} if play else {}))

    def plex_tv(self, mode: str) -> None:
        """How the fake plex.tv answers a sign-in: ``approve`` (the default), or ``no_server``,
        for an account that owns no Plex server."""
        self._call("/_watch/plex_tv", mode=mode)

    def step(self) -> str | None:
        """Take the state's next timed step; what it did, or None once none is left."""
        did: str | None = self._call("/_watch/step")["did"]
        return did

    def download(
        self, title: str, stage: str, percent: int = 0, seasons: Sequence[int] | None = None
    ) -> None:
        """Move a download of *title* (a film, or ``<show> · Season N``) to *stage*: queued,
        downloading (with *percent*) or ready. Of a show named whole, only *seasons* move."""
        params: dict[str, object] = {"title": title, "stage": stage, "percent": percent}
        if seasons is not None:
            params["seasons"] = ",".join(str(n) for n in seasons)
        self._call("/_watch/download", **params)

    def hovers(self) -> list[dict[str, Any]]:
        """The light streams a card's hover started since the state was put in, oldest first."""
        started: list[dict[str, Any]] = self.get_json("/_watch/hovers")
        return started

    def refuse_streams(self) -> None:
        """Have Plex refuse every stream's start until the next state."""
        self._call("/_watch/refuse_streams")

    def play(self, title: str, user: str = "bob") -> None:
        """Have Plex report *user* playing *title* (a film, or ``<show> · Season N``), beside
        anything already playing; ``play("")`` stops everything."""
        self._call("/_watch/play", title=title, user=user)

    def add_season(self, show: str) -> None:
        """One more season of *show*, which no page is told of."""
        self._call("/_watch/season", show=show)

    def hold_reading(self) -> None:
        """Hold the next reading of the disks until ``release_reading``."""
        self._call("/_watch/hold_reading")

    def release_reading(self) -> None:
        self._call("/_watch/release_reading")

    def stop_link(self, email: str, what: str = "weekly") -> str:
        """The address that a mail to *email* ends with, which stops the mails of *what*."""
        params = urlencode({"site": self.url, "email": email, "what": what})
        link: str = self.get_json(f"/_watch/stop_link?{params}")
        return link

    def show_link(self, title: str, tmdb_id: int) -> str:
        """The address of the page a mail's link for the show opens."""
        params = urlencode({"title": title, "tmdb_id": tmdb_id})
        return self.url + str(self.get_json(f"/_watch/show_link?{params}"))

    def escaped(self) -> list[str]:
        """What tried to leave this machine, as the server saw it."""
        return (self.data / "escaped.log").read_text().splitlines()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def running(data: Path, state: str = "usual", port: int = 0) -> Iterator[WatchApp]:
    """The stand-in app on 127.0.0.1, in *state*, its files under *data*; stopped on exit."""
    if state not in states.STATES:
        raise StateError(f"no state {state!r}; there are {', '.join(states.STATES)}")
    port = port or _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEDIAMAN_")}
    log = (data / "server.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "tests.e2e.watch.server", str(data), str(port), state],
        cwd=ROOT,
        env={**env, "PYTHONPATH": str(ROOT / "src")},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        for _ in range(240):
            if proc.poll() is not None:
                break
            # A bare connect: a test's own name lookup is kept from leaving this machine.
            with socket.socket() as knock:
                if knock.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.25)
        if proc.poll() is not None or not (data / "people.json").exists():
            tail = (data / "server.log").read_text()[-3000:]
            raise RuntimeError(f"the stand-in app did not come up:\n{tail}")
        people = json.loads((data / "people.json").read_text())
        yield WatchApp(f"http://127.0.0.1:{port}", data, people)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.close()
