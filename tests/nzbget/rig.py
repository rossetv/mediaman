"""One real NZBGet in a container, one real mediaman, and what a test asks and sees of them.

For a CI machine only: it starts and removes a container on the host's network. Every name,
password and video here is made up.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tests.helpers.ports import free_port
from tests.nzbget.plex import Plex
from tests.nzbget.usenet import API_KEY, Post, Usenet, video

IMAGE = (
    "nzbgetcom/nzbget:v26.3@sha256:f451d98066cbc0c108146420a61a60f7638de50e067738951461e0105eeaa56d"
)
#: Of memory, taken only as it is written to: room for what mediaman keeps free of a disk.
DISK_BYTES = 60 * 1024**3
USER, PASSWORD = "made-up", "made-up-password"

#: Unpacks as 7z does, once the file ``hold`` beside it is gone; what that file holds is said
#: first, as the unpacker's own output.
_UNPACKER = """#!/bin/sh
cat "$(dirname "$0")/hold" 2>/dev/null
while [ -e "$(dirname "$0")/hold" ]; do sleep 0.2; done
exec 7z "$@"
"""


def wait_until[T](what: str, ready: Callable[[], T], seconds: float = 60) -> T:
    ends = time.monotonic() + seconds
    while True:
        if found := ready():
            return found
        if time.monotonic() > ends:
            raise AssertionError(f"gave up waiting for {what}")
        time.sleep(0.25)


def files_of(library: Path, title: str) -> dict[str, int]:
    """Every file under the title's folder, whatever it is, with its size."""
    found = {}
    for folder in library.glob(f"{title}*"):
        for at, _, names in os.walk(folder):
            for name in names:
                try:
                    found[os.path.join(at, name)] = os.stat(os.path.join(at, name)).st_size
                except FileNotFoundError:
                    continue
    return found


def read(path: Path) -> bytes | None:
    """What the file holds; None while there is none at that name."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def copying(library: Path, title: str, film: bytes) -> bool:
    """Whether a copy of *film* is part way into the title's folder, under a name of its own."""
    return any(
        0 < size < len(film) and not at.endswith(".mkv")
        for at, size in files_of(library, title).items()
    )


def _docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr}")
    return done.stdout


def _resize(disk: Path, size: int) -> None:
    subprocess.run(["sudo", "mount", "-o", f"remount,size={size}", str(disk)], check=True)


def _mount(disk: Path, source: str = "tmpfs") -> None:
    options = f"size={DISK_BYTES},uid={os.getuid()},gid={os.getgid()},mode=755"
    subprocess.run(["sudo", "mount", "-t", "tmpfs", "-o", options, source, disk], check=True)


def _ask(
    port: int, method: str, path: str, body: object, headers: dict[str, str], seconds: float
) -> tuple[int, dict[str, Any]]:
    """The status and the JSON a server on this machine answers with."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=seconds)
    # Connected to the address itself: the tests' own name lookup sends every host off this machine.
    conn.sock = socket.socket()
    conn.sock.settimeout(seconds)
    try:
        conn.sock.connect(("127.0.0.1", port))
        sent = None if body is None else json.dumps(body).encode()
        conn.request(method, path, sent, {"Content-Type": "application/json", **headers})
        answer = conn.getresponse()
        said = answer.read()
    finally:
        conn.close()
    try:
        return answer.status, json.loads(said)
    except ValueError:
        return answer.status, {"text": said.decode(errors="replace")}


class Nzbget:
    """The container, and what it says over its own API."""

    def __init__(self, folder: Path, news_port: int, *also: Path) -> None:
        """*also* are folders outside *folder* that it sees too."""
        self.folder, self.port = folder, free_port()
        self.name = f"mediaman-test-nzbget-{self.port}"
        self.config = folder / "config"
        self.config.mkdir()
        unpacker = self.config / "unpack.sh"
        unpacker.write_text(_UNPACKER)
        unpacker.chmod(0o755)
        self.hold = self.config / "hold"
        settings = {
            "MainDir": f"{folder}/downloads",
            "DestDir": "${MainDir}/completed",
            "InterDir": "${MainDir}/intermediate",
            "ControlIP": "127.0.0.1",
            "ControlPort": str(self.port),
            "ControlUsername": USER,
            "ControlPassword": PASSWORD,
            "AuthorizedIP": "",
            "SevenZipCmd": str(unpacker),
            "Server1.Host": "127.0.0.1",
            "Server1.Port": str(news_port),
            "Server1.Encryption": "no",
            "Server1.Username": "made-up",
            "Server1.Password": "made-up",
            "Server1.Connections": "4",
        }
        sample = _docker(
            "run", "--rm", "--entrypoint", "cat", IMAGE, "/app/nzbget/share/nzbget/nzbget.conf"
        )
        kept = [n for n in sample.splitlines() if n.partition("=")[0] not in settings]
        lines = [*kept, *(f"{name}={value}" for name, value in settings.items())]
        (self.config / "nzbget.conf").write_text("\n".join(lines) + "\n")
        seen = [arg for at in (folder, *also) for arg in ("-v", f"{at}:{at}:rslave")]
        _docker(
            "run", "-d", "--name", self.name, "--network", "host",
            "-e", f"PUID={os.getuid()}", "-e", f"PGID={os.getgid()}",
            "-v", f"{self.config}:/config", *seen, IMAGE,
        )  # fmt: skip
        self.wait()

    def call(self, method: str, *params: object) -> Any:
        login = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        asked = {"method": method, "params": params}
        headers = {"Authorization": f"Basic {login}"}
        return _ask(self.port, "POST", "/jsonrpc", asked, headers, 10)[1]["result"]

    def wait(self) -> None:
        def answers() -> bool:
            try:
                return bool(self.call("version"))
            except (OSError, http.client.HTTPException):
                return False

        wait_until("NZBGet to answer", answers)

    def queue(self, name: str) -> dict[str, Any] | None:
        return next((g for g in self.call("listgroups") if g["NZBName"] == name), None)

    def history(self, name: str) -> dict[str, Any] | None:
        return next((h for h in self.call("history") if h["Name"] == name), None)

    def has(self, name: str) -> bool:
        return bool(self.queue(name) or self.history(name))

    def edit(self, command: str, entry: dict[str, Any]) -> None:
        assert self.call("editqueue", command, "", [entry["NZBID"]]) is True

    def stop(self) -> None:
        _docker("stop", "-t", "5", self.name)

    def start(self) -> None:
        _docker("start", self.name)
        self.wait()

    def hang(self) -> None:
        """Take calls and answer none, as a machine that is far too busy."""
        _docker("pause", self.name)

    def go_on(self) -> None:
        _docker("unpause", self.name)

    def configure(self, **options: str) -> None:
        """Start it over with these settings."""
        self.stop()
        file = self.config / "nzbget.conf"
        kept = [n for n in file.read_text().splitlines() if n.partition("=")[0] not in options]
        lines = [*kept, *(f"{name}={value}" for name, value in options.items())]
        file.write_text("\n".join(lines) + "\n")
        self.start()

    def close(self) -> None:
        print(_docker("logs", "--tail", "40", self.name, check=False))
        _docker("rm", "-f", self.name, check=False)


class Mediaman:
    """The app's process, and one admin's presses on it."""

    def __init__(self, folder: Path, usenet: Usenet, plex: Plex, **environment: str) -> None:
        self.folder, self.usenet, self.plex, self.port = folder, usenet, plex, free_port()
        self.data = folder / "data"
        self.data.mkdir()
        self.log = folder / "mediaman.log"
        self.key = secrets.token_hex(32)
        self.environment = os.environ | {
            "MEDIAMAN_ENGINE": "on",
            "MEDIAMAN_SECRET_KEY": self.key,
            "MEDIAMAN_DATA_DIR": str(self.data),
            "MEDIAMAN_PORT": str(self.port),
            "MEDIAMAN_BIND_HOST": "127.0.0.1",
            "MEDIAMAN_ALLOWED_HOSTS": "127.0.0.1",
            "MEDIAMAN_REAUTH_WINDOW_SECONDS": "3600",
            "MEDIAMAN_FORCE_SECURE_COOKIES": "false",
            "MEDIAMAN_DELETE_ROOTS": f"{folder}/films:{folder}/tv",
            **environment,
        }
        self.sessions = self._first_people()
        self.start()

    def _first_people(self) -> dict[str, str]:
        """An install whose setup is done; the sessions of Amy, an admin, and of Bob, who is none."""
        from mediaman.domain.auth.password_hash import create_user
        from mediaman.domain.auth.reauth import grant_recent_reauth
        from mediaman.domain.auth.session_store import create_session
        from mediaman.platform.crypto import encrypt_value, is_canary_valid
        from mediaman.platform.db import init_db

        conn = init_db(str(self.data / "mediaman.db"))
        assert is_canary_valid(conn, self.key)
        settings = [
            ("setup_finished", "true", 0),
            ("plex_url", self.plex.url, 0),
            ("plex_libraries", '["1", "2"]', 0),
        ]
        for name in ("tmdb_read_token", "plex_token"):
            settings.append(
                (name, encrypt_value("made-up", self.key, conn=conn, aad=name.encode()), 1)
            )
        with conn:
            conn.executemany(
                "INSERT INTO settings (key, value, encrypted, updated_at)"
                " VALUES (?, ?, ?, datetime('now'))",
                settings,
            )
        sessions = {}
        for name, role in (("amy", "admin"), ("bob", "viewer")):
            create_user(conn, name, PASSWORD, enforce_policy=False, role=role)
            sessions[name] = create_session(conn, name)
        grant_recent_reauth(conn, sessions["amy"], "amy")
        conn.commit()
        conn.close()
        return sessions

    def start(self, *how: str, under: Sequence[str] = ()) -> None:
        """Start it, *under* another command where given; *how* is one of ``tests.nzbget.app``'s."""
        self.how = how
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [*under, sys.executable, "-m", "tests.nzbget.app", self.usenet.url, *how],
                env=self.environment, stdout=log, stderr=log,
            )  # fmt: skip

        def answers() -> bool:
            assert self.process.poll() is None, self.log.read_text()[-4000:]
            try:
                return self.get("/api/engine/downloading")[0] == 200
            except (OSError, http.client.HTTPException):
                return False

        wait_until("mediaman to answer", answers)

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(30)

    def kill(self) -> None:
        self.process.kill()
        self.process.wait(30)

    def recorded(self, title: str) -> list[tuple[str, int]]:
        """The name and size of each file the database has of the film or show."""
        with contextlib.closing(sqlite3.connect(self.data / "mediaman.db", timeout=30)) as conn:
            rows = conn.execute(
                "SELECT f.relative_path, f.size_bytes FROM engine_movie_files f"
                " JOIN engine_movies t ON t.id = f.movie_id WHERE t.title = :title"
                " UNION ALL SELECT f.relative_path, f.size_bytes FROM engine_episode_files f"
                " JOIN engine_series t ON t.id = f.series_id WHERE t.title = :title",
                {"title": title},
            ).fetchall()
        return [(path.rpartition("/")[2], size) for path, size in rows]

    def has_item(self, media_id: int) -> bool:
        """Whether the library has read the film or season Plex keys so."""
        with contextlib.closing(sqlite3.connect(self.data / "mediaman.db", timeout=30)) as conn:
            found = conn.execute("SELECT 1 FROM media_items WHERE id = ?", (str(media_id),))
            return found.fetchone() is not None

    def grab_state(self, release: str) -> str | None:
        """Where the download of the release stands, as the database has it."""
        found = self._grab(release)
        return None if found is None else str(found[0])

    def grab_reason(self, release: str) -> str | None:
        """Why the download of the release stands there."""
        found = self._grab(release)
        return None if found is None else found[1]

    def _grab(self, release: str) -> tuple[str, str | None] | None:
        with contextlib.closing(sqlite3.connect(self.data / "mediaman.db", timeout=30)) as conn:
            found: tuple[str, str | None] | None = conn.execute(
                "SELECT state, last_error FROM engine_grabs WHERE release_title = ?"
                " ORDER BY id DESC",
                (release,),
            ).fetchone()
        return found

    def get(self, path: str, who: str = "amy") -> tuple[int, dict[str, Any]]:
        return self._ask("GET", path, None, who)

    def post(self, path: str, who: str = "amy", /, **body: object) -> tuple[int, dict[str, Any]]:
        return self._ask("POST", path, body, who)

    def delete(self, path: str) -> tuple[int, dict[str, Any]]:
        return self._ask("DELETE", path, None, "amy")

    def _ask(self, method: str, path: str, body: object, who: str) -> tuple[int, dict[str, Any]]:
        origin = f"http://127.0.0.1:{self.port}"
        headers = {"Cookie": f"session_token={self.sessions[who]}", "Origin": origin}
        return _ask(self.port, method, path, body, headers, 90)


class Rig:
    """The whole of it, with a library of films and one of shows on disk."""

    def __init__(self, folder: Path, *also: Path, **environment: str) -> None:
        """NZBGet sees the folders of *also*, and mediaman is started with *environment*."""
        self.folder = folder
        self.films, self.tv = folder / "films", folder / "tv"
        for made in (self.films, self.tv, folder / "downloads"):
            made.mkdir()
        # Each library and what NZBGet still fetches have a small disk of their own, which a test
        # can fill. The shows' downloads have another, so that a show is copied into its library
        # and a film only renamed. In this order each is mounted, inside what comes before it.
        self.disks = [self.films, folder / "downloads", self.tv, self.tv / ".mediaman-incoming"]
        for disk in self.disks:
            disk.mkdir(exist_ok=True)
            # Of one source, two that are as empty count as one disk, and what NZBGet fetches for any
            # other disk would need room on the films' too.
            _mount(disk, "downloads" if disk.name == "downloads" else "tmpfs")
        #: Every library folder, in whose incoming folders a download may be left.
        self.library_folders = [self.films, self.tv]
        self.usenet = Usenet()
        self.nzbget = Nzbget(folder, self.usenet.news_port, *also)
        self.plex = Plex(self.films, self.tv, self.usenet)
        self.app = Mediaman(folder, self.usenet, self.plex, **environment)

    def close(self) -> None:
        # One run some other way may be hanging on purpose, and would not stop.
        self.app.kill() if self.app.how else self.app.stop()
        self.nzbget.close()
        self.plex.close()
        self.usenet.close()
        for disk in reversed(self.disks):
            subprocess.run(["sudo", "umount", "-l", disk], check=False)

    def set_up(self) -> None:
        """Connect the libraries, NZBGet and the indexer, each as Settings does."""
        libraries = [
            {"plex_library_id": "1", "kind": "movie", "new_folder": str(self.films)},
            {"plex_library_id": "2", "kind": "tv", "new_folder": str(self.tv)},
        ]
        self.ok(self.app.post("/api/engine/quality-files", libraries=libraries))
        for root in self.ok(self.app.get("/api/engine/roots"))["roots"]:
            self.ok(self.app.post(f"/api/engine/roots/{root['id']}/connected"))
        self.ok(
            self.app.post(
                "/api/engine/clients", name="NZBGet", username=USER, password=PASSWORD,
                url=f"http://127.0.0.1:{self.nzbget.port}",
            )
        )  # fmt: skip
        # mediaman adds its categories by itself, and NZBGet restarts for it.
        wait_until(
            "NZBGet to be set up",
            lambda: (
                not {"category_missing", "nzbget_renames"}
                & {p["code"] for p in self.ok(self.app.get("/api/engine/downloading"))["problems"]}
            ),
        )
        self.ok(
            self.app.post(
                "/api/engine/indexers", name="Made up", base_url=self.usenet.url, api_key=API_KEY
            )
        )

    @staticmethod
    def ok(answer: tuple[int, dict[str, Any]]) -> dict[str, Any]:
        status, body = answer
        assert status in (200, 201, 202), f"{status}: {body}"
        return body

    # --- what a person asks and sees ---

    def get_film(self, tmdb_id: int, title: str, who: str = "amy") -> None:
        asked = {"media_type": "movie", "tmdb_id": tmdb_id, "title": title}
        self.ok(self.app.post("/api/search/download", who, **asked))

    def get_season(self, tmdb_id: int, title: str, season: int) -> None:
        self.ok(
            self.app.post(
                "/api/search/download", media_type="tv", tmdb_id=tmdb_id, title=title,
                monitored_seasons=[season], search_seasons=[season],
            )
        )  # fmt: skip

    def row(self, title: str, who: str = "amy") -> dict[str, Any] | None:
        """The title's row of Downloads."""
        items = self.ok(self.app.get("/api/downloads", who))["items"]
        # A title may be told from another of its name by its year.
        return next((i for i in items if i["title"].partition(" (")[0] == title), None)

    def press(self, title: str, action: str, **body: object) -> tuple[int, dict[str, Any]]:
        row = self.row(title)
        assert row is not None, f"{title} is not listed"
        return self.app.post(f"/api/downloads/{row['key']}/{action}", **body)

    def shows(self, title: str, state: str, seconds: float = 60) -> dict[str, Any]:
        """The title's row once it stands at *state*."""
        last: list[object] = [None]

        def there() -> dict[str, Any] | None:
            last[0] = row = self.row(title)
            return row if row and row["state"] == state else None

        try:
            return wait_until(f"{title} to be {state}", there, seconds)
        except AssertionError as exc:
            raise AssertionError(f"{exc}; it stands at {last[0]}") from None

    def wants_room(self, title: str) -> bool:
        row = self.row(title)
        return row is not None and (
            row["state"] == "waiting_for_space" or row.get("stuck") == "room"
        )

    # --- a copy that is in, and another to come ---

    def first_film(self, tmdb_id: int, title: str) -> Path:
        """A 720p copy of the film, in the library; where its file is."""
        ids = self.usenet.film(tmdb_id, title, 2012, 90)
        name = f"{title.replace(' ', '.')}.2012.720p.WEB-DL.x264-MADEUP"
        self.usenet.post(Post(name, ids, {f"{name}.mkv": video(90, "gray")}))
        self.get_film(tmdb_id, title)
        self.shows(title, "ready")
        self.nothing_left(name)
        [path] = files_of(self.films, title)
        return Path(path)

    def first_episode(self, tmdb_id: int, title: str) -> Path:
        """A 720p copy of the show's one episode, in the library; where its file is."""
        ids = self.usenet.show(tmdb_id, title, 2012, 30, {1: 1})
        name = f"{title.replace(' ', '.')}.S01E01.720p.WEB-DL.x264-MADEUP"
        self.usenet.post(Post(name, {**ids, "season": "1"}, {f"{name}.mkv": video(30, "gray")}))
        self.get_season(tmdb_id, title, 1)
        self.shows(title, "ready")
        self.nothing_left(name)
        [path] = files_of(self.tv, title)
        return Path(path)

    def post_newer(self, ids: dict[str, str], name: str, content: bytes) -> Post:
        """A release the feed lists as just posted."""
        return self.usenet.post(Post(name, ids, {f"{name}.mkv": content}, posted=datetime.now(UTC)))

    def kill_once(self, there: Callable[[], object]) -> None:
        """Kill mediaman as soon as *there*, looked at without a pause."""
        ends = time.monotonic() + 90
        while not there():
            assert time.monotonic() < ends, "the moment to kill it never came"
        self.app.kill()

    def is_whole(self, library: Path, title: str, name: str, film: bytes) -> None:
        """The title is in, once, by the disk, the database, NZBGet and the page."""
        self.shows(title, "ready", 120)
        self.nothing_left(name)
        held = [v for at, v in self.library(library).items() if at.startswith(title)]
        assert held == [film]
        [(path, size)] = files_of(library, title).items()
        assert self.app.recorded(title) == [(os.path.basename(path), size)]
        assert self.usenet.fetched[name] == 1

    # --- what is on disk ---

    @contextlib.contextmanager
    def full(self, disk: Path, free: int = 16384) -> Iterator[None]:
        """That disk with only so many bytes free."""
        for tries_left in (4, 3, 2, 1, 0):
            try:
                _resize(disk, shutil.disk_usage(disk).used + free)
                break
            except subprocess.CalledProcessError:
                # Written to since it was measured: it cannot be made smaller than it holds.
                if not tries_left:
                    raise
                time.sleep(0.3)
        try:
            yield
        finally:
            _resize(disk, DISK_BYTES)

    @contextlib.contextmanager
    def unmounted(self, library: Path) -> Iterator[None]:
        """That library as one whose disk is not mounted: its folder there, with nothing in it."""
        _mount(library)
        try:
            yield
        finally:
            subprocess.run(["sudo", "umount", "-l", library], check=True)

    def library(self, folder: Path) -> dict[str, bytes]:
        """Each video in a library, the downloads in it left out, by its path there."""
        return {
            str(p.relative_to(folder)): p.read_bytes()
            for p in folder.rglob("*.mkv")
            if ".mediaman-incoming" not in p.parts
        }

    def left_behind(self, name: str) -> list[str]:
        """What the download *name* still has in NZBGet and on disk."""
        kept = [
            *(
                at
                for library in self.library_folders
                for at in library.glob(".mediaman-incoming/*/*")
            ),
            *self.folder.glob("downloads/intermediate/*"),
        ]
        left = sorted(str(p) for p in kept if p.name.startswith(name))
        return [*left, *(["in NZBGet"] if self.nzbget.has(name) else [])]

    def nothing_left(self, name: str, seconds: float = 60) -> None:
        last: list[str] = []

        def gone() -> bool:
            last[:] = self.left_behind(name)
            return not last

        try:
            wait_until(f"nothing to be left of {name}", gone, seconds)
        except AssertionError as exc:
            raise AssertionError(f"{exc}; there is {last}") from None


def _sudo(*command: object, check: bool = True) -> None:
    subprocess.run(["sudo", *map(str, command)], check=check)


class SpareDiskRig(Rig):
    """A rig with one more disk than its libraries are on, to be added, pulled out and put back.

    mediaman offers no disk that is memory or is under /tmp, so this one is a filesystem in a
    file, mounted under /srv. Pulled out, it leaves an empty mount point that only root may write
    in, and keeps what is on it.
    """

    def __init__(self, folder: Path) -> None:
        self.image = folder / "garage.img"
        with self.image.open("wb") as image:
            image.truncate(DISK_BYTES)
        owner = f"root_owner={os.getuid()}:{os.getgid()}"
        subprocess.run(["mkfs.ext4", "-q", "-F", "-m", "0", "-E", owner, self.image], check=True)
        self.shelf = Path(f"/srv/mediaman-test-{os.getpid()}")
        self.garage = self.shelf / "garage"
        _sudo("mkdir", "-p", self.garage)
        self._plug_in()
        super().__init__(
            folder,
            self.shelf,
            MEDIAMAN_DELETE_ROOTS=f"{folder}/films:{folder}/tv:{self.garage}",
            MEDIAMAN_TEST_QUICK_DISKS="1",
        )
        self.library_folders += [self.garage / "films", self.garage / "tv"]

    def _plug_in(self) -> None:
        _sudo("mount", "-o", "loop", self.image, self.garage)

    @contextlib.contextmanager
    def unplugged(self) -> Iterator[None]:
        _sudo("umount", "-l", self.garage)
        try:
            yield
        finally:
            self._plug_in()

    def close(self) -> None:
        super().close()
        _sudo("umount", "-l", self.garage, check=False)
        _sudo("rmdir", self.garage, self.shelf, check=False)
        self.image.unlink()

    def all_measured(self) -> bool:
        """Whether every disk's speed is measured, so that no test file is written on one."""
        with contextlib.closing(sqlite3.connect(self.app.data / "mediaman.db", timeout=30)) as conn:
            found = conn.execute("SELECT COUNT(*) FROM engine_disks WHERE measured_at IS NULL")
            return bool(found.fetchone()[0] == 0)
