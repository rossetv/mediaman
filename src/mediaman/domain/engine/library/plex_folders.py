"""Which folder of Plex's is which of mediaman's, library by library.

A library whose files are at the paths Plex gives is never touched. For one whose files are not,
a folder of Plex's is mapped onto the root folder only once files Plex lists in it were found
there, as a path that is mapped wrongly is another title's file. It stays so while Plex keeps the
library in it. What nothing was found for is asked again at the next scan.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import NamedTuple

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
    def overlaps(self) -> bool:
        """Whether a folder of Plex's is, by its name, one mediaman has the library in, or one of
        the two is inside the other."""
        held = [folder for folder in (self.root, self.typed) if folder]
        return any(overlap(f, h) for f in self.plex for h in held)


@dataclass(frozen=True)
class Decision:
    #: What it was decided from.
    library: Library
    rules: tuple[Rule, ...] = ()
    #: Whether the library's files were found where Plex says they are: both see them alike.
    alike: bool = False
    #: Whether files Plex lists were looked for in vain: its titles cannot be placed.
    lost: bool = False
    #: The folder of mediaman's they were found in, where the library may not be mapped onto it.
    found_in: str | None = None

    @property
    def settled(self) -> bool:
        lib = self.library
        return not lib.plex or (
            not self.lost
            and (
                self.alike
                or lib.root is None
                or lib.root in lib.plex
                or any(mine == lib.root for _, mine in self.rules)
            )
        )


type Decisions = dict[str, Decision]


class Found(NamedTuple):
    """Where files Plex lists in a library are."""

    #: Whether any is at the very path Plex gives.
    there: bool
    #: For each of Plex's folders files are listed in, the folders of mediaman's that hold them:
    #: the root folder, and those it is mapped onto.
    held: Mapping[str, Collection[str]]


def posix(folders: Iterable[str]) -> list[str]:
    """The folders written as POSIX paths; a Windows one cannot be mapped onto this machine."""
    return [f.rstrip("/") or "/" for f in folders if f.startswith("/")]


def plex_folder(folders: list[str], root: str) -> str | None:
    """Which of a library's folders, as Plex lists them, reads as the chosen *root*; None when
    none does. One folder is the root; of several, the one at the root's own path, else the one
    alone in sharing its last name."""
    if len(folders) == 1:
        return folders[0]
    if root in folders:
        return root
    named = [f for f in folders if posixpath.basename(f) == posixpath.basename(root)]
    return named[0] if len(named) == 1 else None


def under(path: str, folders: Iterable[str]) -> bool:
    """Whether *path* is one of *folders* or in one."""
    return any(path == f or path.startswith(f.rstrip("/") + "/") for f in folders)


def overlap(one: str, other: str) -> bool:
    return under(one, [other]) or under(other, [one])


def in_force(libraries: Mapping[str, Library], before: Decisions) -> Decisions:
    """What still holds of *before*: a mapping does while Plex keeps the library in its folder,
    or names none, and keeps nothing of it where that folder is mapped onto."""
    now: Decisions = {}
    for key, lib in libraries.items():
        was = before.get(key, Decision(lib))
        now[key] = (
            was
            if was.library == lib
            else Decision(
                lib,
                tuple(
                    (theirs, mine)
                    for theirs, mine in was.rules
                    if (not lib.plex or theirs in lib.plex)
                    and not any(overlap(f, mine) for f in lib.plex)
                ),
            )
        )
    return now


def decide(
    libraries: Mapping[str, Library],
    before: Decisions,
    look: Callable[[Decisions], Mapping[str, Found]],
) -> Decisions:
    """How each library's folders are mapped now. *look* tells where files Plex lists in each
    library given are, leaving out one Plex or a disk does not answer for. Only those with
    something to find out are asked of: not settled, or mapped from other folders than now."""
    now = in_force(libraries, before)
    asked = {
        key: was
        for key, was in now.items()
        if not was.settled
        or (was.rules and not (key in before and before[key].library == was.library))
    }
    new: dict[str, Rule] = {}
    for key, found in look(asked).items() if asked else ():
        was, lib = asked[key], asked[key].library
        in_root = [f for f, held in found.held.items() if lib.root in held]
        if found.there and not was.rules:
            now[key] = Decision(lib, alike=True)
        elif not found.held:
            continue
        elif not found.there and len(in_root) == 1 and lib.root and not lib.overlaps:
            new[key] = in_root[0], lib.root
        else:
            holds = any(mine in found.held.get(theirs, ()) for theirs, mine in was.rules)
            now[key] = replace(was, lost=not holds, found_in=lib.root if in_root else None)
    for key, rule in new.items():
        rivals = [r for k, r in new.items() if k != key]
        # One whose library has another root folder by now makes way.
        rivals += [r for k, d in now.items() if k != key for r in d.rules if r[1] == d.library.root]
        if any(_clash(rule, other) for other in rivals):
            now[key] = replace(now[key], lost=not now[key].rules)
            continue
        for k, d in now.items():
            now[k] = replace(d, rules=tuple(r for r in d.rules if not _clash(rule, r)))
        now[key] = Decision(libraries[key], tuple(sorted({*now[key].rules, rule})))
    return now


def _clash(one: Rule, other: Rule) -> bool:
    """Whether one folder would have two places, or two folders the same."""
    return (one[0] == other[0]) != (one[1] == other[1])


def rules(decisions: Decisions) -> list[Rule]:
    """How Plex's paths are mapped; none where nothing is. A folder both see at the same path is
    a rule too, as it may be inside one they do not."""
    found = {theirs: mine for d in decisions.values() for theirs, mine in d.rules}
    if not found:
        return []
    alike = {f: f for d in decisions.values() if d.alike for f in d.library.plex}
    return sorted((alike | found).items())


def as_it_reads(decisions: Decisions, *, inside: bool = False) -> list[Rule]:
    """``rules``, and for a library nothing is found out of yet the folder that reads as its root:
    good enough to look for a file, never to say which one it is. *inside*: also where one of the
    two folders is in the other."""
    guessed = {
        (theirs, d.library.root)
        for d in decisions.values()
        if d.library.root
        and not d.alike
        and not d.rules
        and (inside or not d.library.overlaps)
        and (theirs := plex_folder(list(d.library.plex), d.library.root))
    }
    known = rules(decisions)
    return known + sorted(
        g for g in guessed if g not in known and not any(_clash(g, r) for r in guessed | {*known})
    )


def moved_folders(before: Decisions, now: Decisions) -> dict[str, str]:
    """Where the files in each folder something was mapped onto are, where that changed."""
    places = {theirs: mine for d in now.values() for theirs, mine in d.rules}
    found: dict[str, set[str]] = {}
    for key, was in before.items():
        own = [mine for _, mine in now[key].rules] if key in now else []
        for theirs, mine in was.rules:
            onto = places.get(theirs) or (own[0] if len(own) == 1 else None)
            if onto and onto != mine:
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
                bool(one["lost"]),  # type: ignore[index]
                one["found_in"],  # type: ignore[index]
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def written(decisions: Decisions) -> dict[str, object]:
    return {key: asdict(decision) for key, decision in decisions.items()}
