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

from mediaman.domain.engine.clients.path_mapping import PathMapper

#: Plex's folder, and the one of mediaman's it is.
type Rule = tuple[str, str]


@dataclass(frozen=True)
class Library:
    """A library's folders: Plex's own, the root folder mediaman has it in, and the one typed for
    it under Libraries. One on several disks has *more* folders of mediaman's besides, and *told*
    are Plex's names for folders that were set, which need no finding."""

    plex: tuple[str, ...] = ()
    root: str | None = None
    typed: str | None = None
    more: tuple[str, ...] = ()
    told: tuple[Rule, ...] = ()

    @property
    def several(self) -> bool:
        """Whether each folder of Plex's is mapped by itself."""
        return bool(self.more or self.told)

    @property
    def roots(self) -> tuple[str, ...]:
        return (*((self.root,) if self.root else ()), *self.more)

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
        if lib.plex and lib.several:
            mapped = {mine for _, mine in self.rules}
            return not self.lost and all(
                root in mapped or any(overlap(f, root) for f in lib.plex) for root in lib.roots
            )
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
    or names none, and keeps nothing of it where that folder is mapped onto. A rule that was told
    holds while it is told."""
    now: Decisions = {}
    for key, lib in libraries.items():
        was = before.get(key)
        if was is not None and was.library == lib:
            now[key] = was
            continue
        found = tuple(
            (theirs, mine)
            for theirs, mine in (was.rules if was else ())
            if (not lib.plex or theirs in lib.plex)
            and not any(overlap(f, mine) for f in lib.plex)
            and not any(_clash((theirs, mine), rule) for rule in lib.told)
            and (was is None or (theirs, mine) not in was.library.told)
        )
        now[key] = Decision(lib, tuple(sorted({*lib.told, *found})))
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
        if lib.several:
            if found.held:
                now[key] = _each(was, found, now, key)
            continue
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


def _each(was: Decision, found: Found, now: Decisions, key: str) -> Decision:
    """The library *key* on several disks: each folder of Plex's onto the one of mediaman's whose
    files it lists, where no other says the same of either. What was mapped before stays."""
    lib = was.library
    held = [folder for folder in (*lib.roots, lib.typed) if folder]
    pairs = {
        (theirs, mine)
        for theirs, mines in found.held.items()
        for mine in mines
        if mine in lib.roots
        and not any(overlap(theirs, folder) for folder in held)
        and not any(overlap(f, mine) for f in lib.plex)
    }
    taken = [*lib.told, *(r for k, d in now.items() if k != key for r in d.rules)]
    fresh = {p for p in pairs if not any(_clash(p, other) for other in (*pairs, *taken))}
    kept = {rule for rule in was.rules if not any(_clash(rule, new) for new in fresh)}
    rules = tuple(sorted(fresh | kept))
    holds = any(mine in found.held.get(theirs, ()) for theirs, mine in rules)
    return Decision(lib, rules, alike=found.there, lost=not (found.there or holds or lib.told))


def _clash(one: Rule, other: Rule) -> bool:
    """Whether one folder would have two places, or two folders the same."""
    return (one[0] == other[0]) != (one[1] == other[1])


def mapper_of(decisions: Decisions, library: str) -> PathMapper:
    """Maps a path as Plex names it in the library, by the library's own folders alone."""
    return PathMapper(decisions[library].rules if library in decisions else ())


class ByFolder(PathMapper):
    """Maps a path as Plex names it where its library is not known: as the library does that Plex
    keeps in the folder it is in, the innermost of several."""

    def __init__(self, decisions: Decisions) -> None:
        super().__init__(())
        self._decisions = decisions

    def map(self, remote_path: str) -> str:
        path = super().map(remote_path)  # refuses one that climbs out of its folder
        inside = {
            key: max(map(len, holding))
            for key, d in self._decisions.items()
            if (holding := [f for f in _named(d) if under(path, [f])])
        }
        found = set()
        for key, length in inside.items():
            decision = self._decisions[key]
            if length < max(inside.values()):
                continue
            if any(under(path, [theirs]) for theirs, _ in decision.rules):
                found.add(PathMapper(decision.rules).map(path))
            elif decision.alike:
                found.add(path)
        return found.pop() if len(found) == 1 else path


def _named(decision: Decision) -> list[str]:
    return [*decision.library.plex, *(theirs for theirs, _ in decision.rules)]


def as_they_read(
    decisions: Decisions, is_same: Callable[[str, str], bool], *, inside: bool = False
) -> Decisions:
    """*decisions*, with a library nothing is found out of yet in the folder that reads as its
    root: good enough to look for a file, never to say which one it is. So is one both see alike,
    where its root folder *is_same* as Plex's, by a link. *inside*: also where one of the two
    folders is in the other. A folder of Plex's that mediaman has the library in as well is that
    one, though another disk's folder bears its name."""
    guessed = {
        key: (theirs, d.library.root)
        for key, d in decisions.items()
        if d.library.root
        and not d.rules
        and (theirs := plex_folder(list(d.library.plex), d.library.root))
        and theirs not in d.library.more
        and (is_same(theirs, d.library.root) if d.alike else inside or not d.library.overlaps)
    }
    known = {*guessed.values(), *(rule for d in decisions.values() for rule in d.rules)}
    return decisions | {
        key: replace(decisions[key], rules=(guess,))
        for key, guess in guessed.items()
        if not any(_clash(guess, rule) for rule in known)
    }


def mover(before: Decisions, now: Decisions) -> Callable[[str | None, str], str]:
    """Maps a path stored of a library, the first, while *before* held to where mediaman has the
    file by *now*. One mapped already stays unless mediaman's own folder of the library changed.
    Without a library it goes where the library whose folder it is in does."""

    def of(library: str, path: str) -> str | None:
        """Where a path mapped already is now; None for one that is not."""
        was = before.get(library)
        if was is None or not under(path, [mine for _, mine in was.rules]):
            return None
        there = dict(now[library].rules) if library in now else {}
        # On several disks a folder Plex lists no more is a disk that left, not a folder moved.
        several = was.library.several or (library in now and now[library].library.several)
        only = next(iter(there.values())) if len(there) == 1 and not several else None
        gone_to = [(mine, there.get(theirs) or only or mine) for theirs, mine in was.rules]
        return PathMapper(gone_to).map(path)

    def move(library: str | None, path: str) -> str:
        if library is not None:
            there = of(library, path)
            return mapper_of(now, library).map(path) if there is None else there
        found = {there for key in before if (there := of(key, path)) is not None}
        return found.pop() if len(found) == 1 else path if found else ByFolder(now).map(path)

    return move


def read(kept: Mapping[str, object]) -> Decisions:
    """Decisions as ``written`` wrote them; one that cannot be read is left out."""
    found: Decisions = {}
    for key, one in kept.items():
        try:
            lib = one["library"]  # type: ignore[index]
            found[key] = Decision(
                Library(
                    tuple(map(str, lib["plex"])),
                    lib["root"],
                    lib["typed"],
                    tuple(map(str, lib.get("more", ()))),
                    tuple((str(theirs), str(mine)) for theirs, mine in lib.get("told", ())),
                ),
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
