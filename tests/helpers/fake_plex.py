"""plex.tv and one Plex server, faked at the transport, below the SSRF guard and the size cap.

``FakePlex`` links and signs in. ``FakeMediaPlex`` also has libraries of real files on disk, and
keeps, drops and marks them as Plex Media Server was seen to.
"""

from __future__ import annotations

import base64
import io
import itertools
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

import requests

SERVER_ID = "srv-1"
TOKEN = "user-token-abc123"
SERVER = "http://plex.lan:32400"


def response(status: int, body: object) -> requests.Response:
    if not isinstance(body, bytes):
        body = body if isinstance(body, str) else json.dumps(body)
        body = body.encode()
    raw = body
    resp = requests.Response()
    resp.status_code = status
    resp.raw = io.BytesIO(raw)
    return resp


class FakePlex:
    """Answers by (method, path); anything else fails the test. Change ``answers`` to vary."""

    def __init__(self) -> None:
        self.approved = False
        self.history_rows: list[dict[str, str]] = []
        self.calls: list[tuple[str, str, dict[str, str], dict[str, list[str]]]] = []
        self.user: dict[str, object] = {"id": 4242, "username": "amyplex", "restricted": False}
        self.resource: dict[str, object] = {
            "clientIdentifier": SERVER_ID,
            "provides": "server",
            "owned": False,
            "home": False,
            "accessToken": "server-access-token",
        }
        self.answers: dict[tuple[str, str], tuple[int, object] | Exception] = {}
        self.server_id = SERVER_ID
        # Runs before each answer, to take its time or to wait.
        self.on_call = lambda method, where, query: None

    def install(self, monkeypatch) -> FakePlex:
        monkeypatch.setattr("mediaman.platform.http.client._core._dispatch", self.dispatch)
        return self

    def paths(self) -> list[tuple[str, str]]:
        return [(method, url) for method, url, _, _ in self.calls]

    def signed_out(self) -> int:
        return sum(1 for m, p in self.paths() if m == "DELETE" and p.endswith("/users/signout"))

    def dispatch(self, caller, method, url, *, headers, params, **_kwargs):
        parts = urlsplit(url)
        where = f"{parts.scheme}://{parts.netloc}{parts.path}"
        query = parse_qs(parts.query)
        self.calls.append((method, where, dict(headers or {}), query))
        self.on_call(method, where, query)
        answer = self.answers.get((method, where)) or self._default(method, where, query)
        if isinstance(answer, Exception):
            raise answer
        return response(*answer)

    def _default(self, method, where, query):
        tv = "https://plex.tv/api/v2"
        if (method, where) == ("POST", f"{tv}/pins"):
            return 201, {"id": 77, "code": "strongcode", "expiresIn": 1800, "authToken": None}
        if (method, where) == ("GET", f"{tv}/pins/77"):
            return 200, {"id": 77, "authToken": TOKEN if self.approved else None}
        if (method, where) == ("GET", f"{tv}/user"):
            return 200, self.user
        if (method, where) == ("GET", f"{tv}/resources"):
            return 200, [{"clientIdentifier": "other", "provides": "client"}, self.resource]
        if (method, where) == ("DELETE", f"{tv}/users/signout"):
            return 204, ""
        if (method, where) == ("GET", f"{SERVER}/identity"):
            return 200, f'<MediaContainer machineIdentifier="{self.server_id}"/>'
        if (method, where) == ("GET", f"{SERVER}/status/sessions/history/all"):
            start = int(query["X-Plex-Container-Start"][0])
            size = int(query["X-Plex-Container-Size"][0])
            rows = "".join(
                "<Video " + " ".join(f'{k}="{v}"' for k, v in row.items()) + "/>"
                for row in self.history_rows[start : start + size]
            )
            return 200, f"<MediaContainer>{rows}</MediaContainer>"
        raise AssertionError(f"unexpected call {method} {where}")


_VIDEO_SUFFIXES = (".mkv", ".mp4", ".avi", ".m4v")
_EPISODE_RE = re.compile(r"[Ss](\d+)((?:-?[Ee]\d+)+)")
_TYPES = {"1": "movie", "2": "show", "3": "season", "4": "episode"}


@dataclass
class Media:
    """One version of a title: one file."""

    id: int
    file: str
    size: int
    #: In the library's trash.
    deleted: bool = False


@dataclass
class Item:
    """A film or an episode. *identity* is what Plex tells it from another by."""

    key: str
    section: str
    identity: tuple
    title: str
    year: int | None
    added_at: int
    media: list[Media] = field(default_factory=list)
    view_offset: int = 0
    view_count: int = 0
    #: A person chose its match, so Plex's own match of a copy is another item.
    by_hand: bool = False
    ids: list[str] = field(default_factory=list)


@dataclass
class Group:
    """A show or a season, there while it has an episode."""

    key: str
    section: str
    identity: tuple
    added_at: int


@dataclass
class Section:
    key: str
    type: str
    title: str
    folders: list[str]
    agent: str
    refreshing: bool = False


def _within(path: str, folder: str) -> bool:
    return path.startswith(folder.rstrip("/") + "/")


class FakeMediaPlex(FakePlex):
    """Plex with libraries over folders of this machine, which it reads when asked to scan.

    A film is told by the folder it is in, or its file's name; an episode by its show's folder and
    ``S01E02`` in the name, of which ``S01E01-E02`` is two that share the file. Automatic emptying is on, as Plex has it, until a test or a client
    turns it off.
    """

    def __init__(self) -> None:
        super().__init__()
        self.auto_empty = True
        self.sections: dict[str, Section] = {}
        self.items: dict[str, Item] = {}
        self.groups: dict[tuple, Group] = {}
        #: What was watched of a title that was dropped: (view offset, view count).
        self.forgotten: dict[tuple, tuple[int, int]] = {}
        self._keys = itertools.count(100)
        self._clock = itertools.count(1_600_000_000)
        self._headers: dict[str, str] = {}

    def install(self, monkeypatch) -> FakeMediaPlex:
        super().install(monkeypatch)

        def request(session, method, url, *, headers=None, params=None, **kwargs):
            sent = {**session.headers, **(headers or {})}
            return self.dispatch(session, method, url, headers=sent, params=params)

        monkeypatch.setattr(requests.Session, "request", request)
        for module in (
            "mediaman.platform.http.client._core",
            "mediaman.domain.library.metadata.plex",
            "mediaman.domain.library.metadata._plex_session",
        ):
            monkeypatch.setattr(
                f"{module}.resolve_safe_outbound_url", lambda url, **kwargs: (True, None, None)
            )
        return self

    def add_section(
        self, key: str, kind: str, folders: Iterable[str], *, title: str = ""
    ) -> Section:
        """A library of *kind* "movie" or "show"; no scan is run."""
        agent = f"tv.plex.agents.{'movie' if kind == 'movie' else 'series'}"
        section = Section(
            key, kind, title or f"Library {key}", [str(f) for f in folders], agent=agent
        )
        self.sections[key] = section
        return section

    def item_of(self, path: str) -> Item | None:
        """The item that has the file *path*."""
        path = str(path)
        return next((i for i in self.items.values() if any(m.file == path for m in i.media)), None)

    def scan(self, section_key: str, path: str | None = None) -> None:
        """Look at the whole library, or at one folder of it."""
        section = self.sections[section_key]
        scope = str(path).rstrip("/") if path else None

        def looked_at(file: str) -> bool:
            return scope is None or file == scope or _within(file, scope)

        # A folder that is missing, or has nothing at all in it, says nothing about its titles.
        readable = [f for f in section.folders if os.path.isdir(f) and os.listdir(f)]
        for folder in readable:
            for file in self._videos(folder):
                if looked_at(file):
                    self._found(section, folder, file)
        for item in [i for i in self.items.values() if i.section == section_key]:
            for media in list(item.media):
                if not looked_at(media.file) or not any(_within(media.file, f) for f in readable):
                    continue
                if os.path.isfile(media.file):
                    media.deleted = False
                elif not any(m is not media and os.path.isfile(m.file) for m in item.media):
                    media.deleted = True
                elif self.auto_empty and scope is not None:
                    # The scan of the old folder alone takes the title, other file and all.
                    self._drop(item)
                    break
                else:
                    item.media.remove(media)
        if self.auto_empty:
            self.empty_trash(section_key)

    def empty_trash(self, section_key: str) -> None:
        for item in [i for i in self.items.values() if i.section == section_key]:
            item.media = [m for m in item.media if not m.deleted]
            if not item.media:
                self._drop(item)

    def set_folders(self, section_key: str, folders: list[str]) -> None:
        section = self.sections[section_key]
        section.folders = list(folders)
        for item in self.items.values():
            if item.section == section_key:
                for media in item.media:
                    if not any(_within(media.file, f) for f in section.folders):
                        media.deleted = True

    def join(self, original: str, new: str) -> None:
        kept = self.items[original]
        kept.media = self.items.pop(new).media + kept.media

    def _videos(self, folder: str) -> list[str]:
        found = []
        for top, folders, files in os.walk(folder):
            folders[:] = [f for f in folders if not f.startswith(".")]
            found += [
                os.path.join(top, f)
                for f in files
                if f.lower().endswith(_VIDEO_SUFFIXES) and not f.startswith(".")
            ]
        return sorted(found)

    def _found(self, section: Section, folder: str, file: str) -> None:
        have = [
            i
            for i in self.items.values()
            if i.section == section.key and any(m.file == file for m in i.media)
        ]
        parts = os.path.relpath(file, folder).split(os.sep)
        stem = os.path.splitext(parts[-1])[0]
        name = parts[0] if len(parts) > 1 else stem
        dated = re.fullmatch(r"(.*) \((\d{4})\)", name)
        title, year = (dated[1], int(dated[2])) if dated else (name, None)
        found: list[tuple[tuple, str, int | None]] = [((name,), title, year)]
        if section.type == "show":
            numbered = _EPISODE_RE.search(stem)
            if numbered is None:
                return
            season = int(numbered[1])
            numbers = [int(n) for n in re.findall(r"\d+", numbered[2])]
            found = [((name, season, n), f"Episode {n}", None) for n in numbers]
        if len(have) >= len(found):
            return
        if section.type == "show":
            for group in ((name,), (name, season)):
                self.groups.setdefault(
                    (section.key, group),
                    Group(str(next(self._keys)), section.key, group, next(self._clock)),
                )
        for identity, title, year in found:
            if not any(i.identity == identity for i in have):
                self._add(section, identity, title, year, file)

    def _add(
        self, section: Section, identity: tuple, title: str, year: int | None, file: str
    ) -> None:
        item = next(
            (
                i
                for i in self.items.values()
                if i.section == section.key and i.identity == identity and not i.by_hand
            ),
            None,
        )
        if item is None:
            item = Item(
                str(next(self._keys)), section.key, identity, title, year, next(self._clock)
            )
            item.view_offset, item.view_count = self.forgotten.pop((section.key, identity), (0, 0))
            self.items[item.key] = item
        item.media.append(Media(next(self._keys), file, os.path.getsize(file)))

    def _drop(self, item: Item) -> None:
        del self.items[item.key]
        if not item.by_hand:
            self.forgotten[item.section, item.identity] = (item.view_offset, item.view_count)
        for depth in (2, 1):
            group = item.identity[:depth]
            if not any(
                i.section == item.section and i.identity[:depth] == group
                for i in self.items.values()
            ):
                self.groups.pop((item.section, group), None)

    # What is asked over HTTP.

    def dispatch(self, caller, method, url, *, headers, params, **kwargs):
        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
        self._headers = dict(headers or {})
        return super().dispatch(caller, method, url, headers=headers, params=None)

    def _default(self, method, where, query):
        path = where.removeprefix(SERVER)
        if not where.startswith(SERVER) or path in ("/identity", "/status/sessions/history/all"):
            return super()._default(method, where, query)
        first = {key: values[0] for key, values in query.items()}
        if method == "GET":
            return self._read(path, first)
        if method == "PUT":
            return self._write(path, first, query)
        raise AssertionError(f"unexpected call {method} {where}")

    def _write(self, path, first, query):
        if path == "/:/prefs" and "autoEmptyTrash" in first:
            self.auto_empty = first["autoEmptyTrash"] not in ("0", "false")
        elif found := re.fullmatch(r"/library/sections/(\d+)", path):
            if "agent" not in first:
                return 400, ""
            assert query.get("location"), "a library was left without folders"
            self.set_folders(found[1], query["location"])
        elif found := re.fullmatch(r"/library/sections/(\d+)/emptyTrash", path):
            self.empty_trash(found[1])
        elif found := re.fullmatch(r"/library/metadata/(\d+)/merge", path):
            self.join(found[1], first["ids"])
        else:
            raise AssertionError(f"unexpected call PUT {path}")
        return 200, ""

    def _read(self, path, first):
        root = Element("MediaContainer")
        if path == "/":
            root.set("machineIdentifier", self.server_id)
            root.set("version", "1.43.6")
        elif path in ("/library", "/status/sessions"):
            pass
        elif path == "/:/prefs":
            SubElement(root, "Setting", id="autoEmptyTrash", value=str(int(self.auto_empty)))
        elif path == "/library/sections":
            for section in self.sections.values():
                node = SubElement(
                    root,
                    "Directory",
                    key=section.key,
                    type=section.type,
                    title=section.title,
                    agent=section.agent,
                    uuid=f"uuid-{section.key}",
                    refreshing=str(int(section.refreshing)),
                )
                for folder in section.folders:
                    SubElement(node, "Location", path=folder)
        elif found := re.fullmatch(r"/library/sections/(\d+)/refresh", path):
            self.scan(found[1], first.get("path"))
        elif found := re.fullmatch(r"/library/sections/(\d+)/all", path):
            self._listing(root, self.sections[found[1]], first)
        elif found := re.fullmatch(r"/services/browse(?:/(.*))?", path):
            above = base64.b64decode(found[1] or "").decode() or "/"
            if os.path.isdir(above):
                for name in sorted(os.listdir(above)):
                    if os.path.isdir(os.path.join(above, name)):
                        SubElement(root, "Path", path=os.path.join(above, name), title=name)
        elif found := re.fullmatch(r"/library/metadata/([\d,]+)(/children|/allLeaves)?", path):
            return self._metadata(root, found[1].split(","), found[2], first)
        elif found := re.fullmatch(r"/library/parts/(\d+)/\d+/file\.\w+", path):
            return self._piece(int(found[1]))
        else:
            raise AssertionError(f"unexpected call GET {path}")
        return 200, tostring(root)

    def _listing(self, root, section, query):
        kind = _TYPES.get(query.get("type", ""), section.type)
        nodes = [n for n in self._nodes(section.key, kind) if self._matches(n, query)]
        start = int(self._headers.get("X-Plex-Container-Start", 0))
        size = int(self._headers.get("X-Plex-Container-Size", len(nodes)))
        root.set("librarySectionID", section.key)
        root.set("totalSize", str(len(nodes)))
        root.extend(nodes[start : start + size])

    def _matches(self, node, query):
        if "file" in query and not any(
            query["file"] in part.get("file", "") for part in node.iter("Part")
        ):
            return False
        return "guid" not in query or node.get("guid") == query["guid"]

    def _nodes(self, section_key, kind, under=(), check=False):
        if kind in ("show", "season"):
            depth = 1 if kind == "show" else 2
            return [
                self._group_node(g, check)
                for (key, identity), g in sorted(self.groups.items())
                if key == section_key and len(identity) == depth and identity[: len(under)] == under
            ]
        return [
            self._item_node(i, check)
            for i in sorted(self.items.values(), key=lambda i: (i.identity, int(i.key)))
            if i.section == section_key and i.identity[: len(under)] == under
        ]

    def _metadata(self, root, keys, sub, query):
        check = query.get("checkFiles") == "1"
        groups = {g.key: g for g in self.groups.values()}
        for key in keys:
            if item := self.items.get(key):
                root.set("librarySectionID", item.section)
                root.append(self._item_node(item, check))
            elif group := groups.get(key):
                root.set("librarySectionID", group.section)
                if sub == "/allLeaves":
                    root.extend(self._nodes(group.section, "episode", group.identity, check))
                elif sub == "/children":
                    kind = "season" if len(group.identity) == 1 else "episode"
                    root.extend(self._nodes(group.section, kind, group.identity, check))
                else:
                    root.append(self._group_node(group, check))
        if not len(root) and sub is None:
            return 404, ""
        return 200, tostring(root)

    def _group_node(self, group, check):
        episodes = [
            i
            for i in self.items.values()
            if i.section == group.section and i.identity[: len(group.identity)] == group.identity
        ]
        show = group.identity[0]
        node = Element(
            "Directory",
            ratingKey=group.key,
            key=f"/library/metadata/{group.key}/children",
            librarySectionID=group.section,
            guid=f"plex://show/{group.key}",
            addedAt=str(group.added_at),
            leafCount=str(len(episodes)),
        )
        if len(group.identity) == 1:
            node.set("type", "show")
            node.set("title", show)
        else:
            node.set("type", "season")
            node.set("title", f"Season {group.identity[1]}")
            node.set("index", str(group.identity[1]))
            node.set("parentTitle", show)
            node.set("parentRatingKey", self.groups[group.section, (show,)].key)
        return node

    def _item_node(self, item, check):
        episode = len(item.identity) == 3
        node = Element(
            "Video",
            ratingKey=item.key,
            key=f"/library/metadata/{item.key}",
            type="episode" if episode else "movie",
            title=item.title,
            librarySectionID=item.section,
            guid=f"plex://{'episode' if episode else 'movie'}/{item.key}",
            addedAt=str(item.added_at),
            updatedAt=str(item.added_at),
            duration="6000000",
            thumb=f"/library/metadata/{item.key}/thumb/1",
            viewCount=str(item.view_count),
            viewOffset=str(item.view_offset),
        )
        if item.year:
            node.set("year", str(item.year))
        if episode:
            show, season, number = item.identity
            node.set("index", str(number))
            node.set("parentIndex", str(season))
            node.set("parentRatingKey", self.groups[item.section, (show, season)].key)
            node.set("grandparentRatingKey", self.groups[item.section, (show,)].key)
            node.set("grandparentTitle", show)
        if all(m.deleted for m in item.media):
            node.set("deletedAt", str(item.added_at))
        for media in item.media:
            suffix = os.path.splitext(media.file)[1]
            version = SubElement(node, "Media", id=str(media.id))
            part = SubElement(
                version,
                "Part",
                id=str(media.id),
                key=f"/library/parts/{media.id}/{item.added_at}/file{suffix}",
                file=media.file,
                size=str(media.size),
            )
            if media.deleted:
                version.set("deletedAt", str(item.added_at))
            if check:
                there = str(int(os.path.isfile(media.file)))
                part.set("exists", there)
                part.set("accessible", there)
        for external in item.ids:
            SubElement(node, "Guid", id=external)
        return node

    def _piece(self, media_id):
        media = next(m for i in self.items.values() for m in i.media if m.id == media_id)
        asked = re.fullmatch(r"bytes=(\d+)-(\d+)", self._headers.get("Range", ""))
        if not os.path.isfile(media.file):
            return 404, ""
        with open(media.file, "rb") as handle:
            if asked is None:
                return 200, handle.read()
            handle.seek(int(asked[1]))
            return 206, handle.read(int(asked[2]) - int(asked[1]) + 1)
