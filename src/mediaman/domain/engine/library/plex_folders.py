"""Which folder of Plex's is which of mediaman's, library by library.

A folder of Plex's is mapped onto a library's root folder only where nothing says that both see
the library at the same paths, and where no second folder of Plex's would land in the same place:
a path that is mapped wrongly is another title's file. What was decided stays until what it was
decided from changes, and a mapping in use until something shows it wrong, so that a disk that is
out for a while changes nothing.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass

from mediaman.domain.engine.library import on_disk

#: Plex's folder, and the one of mediaman's it is.
type Rule = tuple[str, str]


@dataclass(frozen=True)
class Library:
    """A library's folders: Plex's own, the root folder mediaman has it in, and the one typed for
    it under Libraries & Paths."""

    plex: tuple[str, ...] = ()
    root: str | None = None
    typed: str | None = None

    @property
    def held(self) -> list[str]:
        return [folder for folder in (self.root, self.typed) if folder]


@dataclass(frozen=True)
class Decision:
    #: What it was decided from.
    library: Library
    rules: tuple[Rule, ...] = ()
    #: Whether Plex and mediaman see the library at the same paths.
    alike: bool = False
    #: Whether the next scan is to decide it again: the disks did not bear it out.
    again: bool = False


type Decisions = dict[str, Decision]


@dataclass(frozen=True)
class Evidence:
    """What the files of the titles stored so far say of a mapping."""

    #: Whether Plex's folder, the second, of the library is mediaman's, the third.
    bears_out: Callable[[str, str, str], bool]
    #: Whether the files of a library that were in the second folder are in the third; None where
    #: they are in neither.
    went: Callable[[str, str, str], bool | None]


def posix(folders: Iterable[str]) -> list[str]:
    """The folders written as POSIX paths; a Windows one cannot be mapped onto this machine."""
    return [f.rstrip("/") or "/" for f in folders if f.startswith("/")]


def plex_folder(folders: list[str], root: str) -> str | None:
    """Which of a library's folders, as Plex lists them, is the chosen *root*; None when none
    can be told. One folder is the root; of several, the one at the root's own path, else the
    one alone in sharing its last name."""
    if len(folders) == 1:
        return folders[0]
    if root in folders:
        return root
    named = [f for f in folders if posixpath.basename(f) == posixpath.basename(root)]
    return named[0] if len(named) == 1 else None


def under(path: str, folders: Iterable[str]) -> bool:
    """Whether *path* is one of *folders* or in one."""
    return any(path == f or path.startswith(f.rstrip("/") + "/") for f in folders)


class Disk:
    """What the folders are on mediaman's own disks. One whose disk does not answer is taken for
    a folder that is there, or, with *strict*, raises ``on_disk.DiskSilent``."""

    def __init__(self, *, seconds: float | None = None, strict: bool = False) -> None:
        self._seconds, self._strict = seconds, strict
        self._found: dict[str, tuple[str, bool]] = {}

    def look(self, folders: Iterable[str]) -> None:
        """Look at *folders* together, so that those on one silent disk are waited for once."""
        asked = [folder for folder in folders if folder not in self._found]
        found = on_disk.look_at_all(asked, _real, self._seconds)
        for folder in asked:
            if folder not in found and self._strict:
                raise on_disk.DiskSilent(folder)
            self._found[folder] = found.get(folder) or (folder, True)

    def has(self, folder: str) -> bool:
        self.look([folder])
        return self._found[folder][1]

    def overlap(self, one: str, other: str) -> bool:
        """Whether one of the two is the other or in it, by name or with links followed."""
        if under(one, [other]) or under(other, [one]):
            return True
        self.look([one, other])
        a, b = {one, self._found[one][0]}, {other, self._found[other][0]}
        return any(under(x, b) or under(y, a) for x in a for y in b)


def _real(folder: str) -> tuple[str, bool]:
    return os.path.realpath(folder), os.path.isdir(folder)


def decide(
    libraries: Mapping[str, Library],
    before: Decisions,
    disk: Disk,
    evidence: Evidence | None = None,
) -> Decisions:
    """How each library's folders are mapped now, from what was decided *before*. Without
    *evidence* a mapping is taken as it reads."""
    asked = {f for lib in libraries.values() for f in (*lib.plex, *lib.held)}
    if not all(_alike_by_name(lib) for lib in libraries.values()):
        disk.look(sorted(asked))
    kept: dict[str, list[Rule]] = {}
    new: dict[str, Rule] = {}
    alike: set[str] = set()
    again: set[str] = set()
    for key, lib in libraries.items():
        was = before.get(key)
        same = was is not None and was.library == lib
        if was is not None and same and was.alike:
            alike.add(key)
            continue
        kept[key] = []
        for theirs, mine in was.rules if was else ():
            onto, unsure = _in_use(key, (theirs, mine), libraries, disk, evidence)
            if onto is not None:
                kept[key].append((theirs, onto))
            if unsure:
                again.add(key)
        rest = [f for f in lib.plex if f not in {theirs for theirs, _ in kept[key]}]
        if lib.root is None or not rest or lib.root in {mine for _, mine in kept[key]}:
            continue
        if any(disk.overlap(f, held) for f in lib.plex for held in lib.held):
            if not kept[key]:
                alike.add(key)
            continue
        told = plex_folder(rest, lib.root)
        if told is None:
            continue
        # Plex's path is a folder here too: the same one, unless it is another library's.
        others = [h for other, o in libraries.items() if other != key for h in o.held]
        if disk.has(told) and not any(disk.overlap(told, h) for h in others):
            if not kept[key]:
                alike.add(key)
        elif evidence is not None and not evidence.bears_out(key, told, lib.root):
            again.add(key)
        else:
            new[key] = (told, lib.root)
    _drop_clashes(new, kept, before, alike, libraries, disk)
    return {
        key: Decision(
            lib,
            tuple(sorted({*kept.get(key, ()), *([new[key]] if key in new else ())})),
            key in alike,
            key in again,
        )
        for key, lib in libraries.items()
    }


def _alike_by_name(lib: Library) -> bool:
    return (
        not lib.plex
        or not lib.root
        or any(under(f, [held]) or under(held, [f]) for f in lib.plex for held in lib.held)
    )


def _in_use(
    key: str,
    rule: Rule,
    libraries: Mapping[str, Library],
    disk: Disk,
    evidence: Evidence | None,
) -> tuple[str | None, bool]:
    """The folder a mapping in use is onto now, None where it ends, and whether to look again."""
    theirs, mine = rule
    lib = libraries[key]
    # A library Plex names no folder of says nothing against it.
    if lib.plex and theirs not in lib.plex:
        return None, False
    if any(disk.overlap(f, mine) for f in lib.plex):
        return None, False
    if lib.root is None:
        # It ends where its folder was given to a library Plex keeps elsewhere.
        taken = any(o.root == mine and theirs not in o.plex for o in libraries.values())
        return None if taken else mine, False
    if lib.root == mine:
        return mine, False
    went = True if evidence is None else evidence.went(key, mine, lib.root)
    if not went:
        return mine, went is None
    return None if any(disk.overlap(f, lib.root) for f in lib.plex) else lib.root, False


def _drop_clashes(
    new: dict[str, Rule],
    kept: dict[str, list[Rule]],
    before: Decisions,
    alike: set[str],
    libraries: Mapping[str, Library],
    disk: Disk,
) -> None:
    """Take out each mapping that another speaks against: one folder of Plex's has one place, and
    no two of them have the same. One in use goes before a new one; of two new, neither stays."""
    in_use = set(mapped_onto(before))
    for rules in kept.values():
        places = {
            theirs: {m for o in kept.values() for t, m in o if t == theirs} for theirs, _ in rules
        }
        rules[:] = [(t, m) for t, m in rules if len(places[t]) == 1 or m in in_use]
    same_paths = [f for key in alike for f in libraries[key].plex]
    while new:
        rules = [*new.values(), *(rule for some in kept.values() for rule in some)]
        sources = {theirs for theirs, _ in rules}
        unmapped = {f for lib in libraries.values() for f in lib.plex} - sources
        clashing = [
            key
            for key, (theirs, mine) in new.items()
            if any((t == theirs) != (m == mine) for t, m in rules)
            or any(disk.overlap(f, mine) for f in unmapped)
            or any(disk.overlap(f, theirs) for f in same_paths)
        ]
        if not clashing:
            return
        for key in clashing:
            del new[key]


def rules(decisions: Decisions) -> list[Rule]:
    """How Plex's paths are mapped; none where nothing is. A folder both see at the same path is
    a rule too, as it may be inside one they do not."""
    found = {theirs: mine for d in decisions.values() for theirs, mine in d.rules}
    if not found:
        return []
    alike = {f: f for d in decisions.values() if d.alike for f in d.library.plex}
    return sorted((alike | found).items())


def back(decisions: Decisions) -> list[Rule]:
    """``(mediaman's folder, Plex's)``, to ask Plex for a folder: a library that is not mapped,
    though Plex sees it elsewhere, still has the folder that would be its root."""
    found = {(mine, theirs) for d in decisions.values() for theirs, mine in d.rules}
    for decision in decisions.values():
        lib = decision.library
        if lib.root and not decision.rules and not decision.alike:
            theirs = plex_folder(list(lib.plex), lib.root)
            found |= {(lib.root, theirs)} if theirs else set()
    return sorted(found)


def mapped_onto(decisions: Decisions) -> list[str]:
    """The folders of mediaman's that a folder of Plex's is mapped onto."""
    return sorted({mine for d in decisions.values() for _, mine in d.rules})


def moved_folders(before: Decisions, now: Decisions) -> dict[str, str]:
    """Where the files in each folder something was mapped onto are now, for those whose library
    has another folder; one that a library is still mapped onto is not among them."""
    still = set(mapped_onto(now))
    found: dict[str, set[str]] = {}
    for key, was in before.items():
        there = dict(now[key].rules) if key in now else {}
        for theirs, mine in was.rules:
            onto = there.get(theirs) or (min(there.values()) if len(there) == 1 else None)
            if onto and mine not in still:
                found.setdefault(mine, set()).add(onto)
    return {old: min(new) for old, new in found.items() if len(new) == 1}


def read(kept: Mapping[str, object]) -> Decisions:
    """Decisions as ``written`` wrote them; one that cannot be read is left out."""
    found: Decisions = {}
    for key, one in kept.items():
        try:
            lib = one["library"]  # type: ignore[index]
            found[key] = Decision(
                Library(tuple(map(str, lib["plex"])), lib["root"], lib["typed"]),
                tuple((str(theirs), str(mine)) for theirs, mine in one["rules"]),  # type: ignore[index]
                bool(one["alike"]),  # type: ignore[index]
                bool(one["again"]),  # type: ignore[index]
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def written(decisions: Decisions) -> dict[str, object]:
    return {key: asdict(decision) for key, decision in decisions.items()}
