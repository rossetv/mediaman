"""The codes TVs show to be paired, kept in memory and only as keyed hashes."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from mediaman.platform.rate_limit.ip_resolver import Seen, unmap_ipv4

CODE_SECONDS = 300.0
MAX_OPEN = 100


@dataclass(frozen=True)
class Asked:
    """A TV that shows a code."""

    #: Hash of the token the TV will hold once its code is entered.
    token_hash: str
    #: The TV's row, where it was paired when it asked.
    tv_id: int | None
    #: The block of addresses it asked from, within the wider one a single line may hold.
    block: tuple[str, str]
    #: Its own address, where that is known.
    seen: Seen | None
    expires: float


@dataclass(frozen=True)
class Needed:
    """The pairing needs the number the TV shows."""

    expires_in_s: int


class WrongNumber:
    """The number was not the TV's, and the code has ended."""


def _block(address: str) -> tuple[str, str]:
    try:
        ip = unmap_ipv4(ipaddress.ip_address(address))
    except ValueError:
        return address, address
    wide, narrow = (48, 64) if ip.version == 6 else (16, 24)
    return (
        str(ipaddress.ip_network(f"{ip}/{wide}", strict=False)),
        str(ipaddress.ip_network(f"{ip}/{narrow}", strict=False)),
    )


class PairingCodes:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # Six digits are soon guessed from a plain hash.
        self._key = secrets.token_bytes(32)
        self._open: dict[str, Asked] = {}
        # Those of them being paired right now; they neither run out nor give way.
        self._claimed: set[str] = set()
        # Those of them whose TV stopped showing them meanwhile: they end should the pairing fail.
        self._dropped: set[str] = set()
        # The number a TV shows, by its code; kept as long as the code.
        self._numbers: dict[str, str] = {}
        # By token: why the code of a TV was ended from a phone, until it would have run out.
        self._ended: dict[str, tuple[str, float]] = {}
        # Tokens a TV asked for with a code that joined a person to it, which it goes on without.
        self._joined: dict[str, float] = {}

    def _hash(self, code: str) -> str:
        return hmac.new(self._key, code.encode(), hashlib.sha256).hexdigest()

    def _prune(self) -> None:
        now = self._clock()
        self._open = {
            key: a for key, a in self._open.items() if a.expires > now or key in self._claimed
        }
        self._numbers = {k: n for k, n in self._numbers.items() if k in self._open}
        self._ended = {t: e for t, e in self._ended.items() if e[1] > now}

    def issue(
        self, token_hash: str, tv_id: int | None, address: str, seen: Seen | None = None
    ) -> str:
        """Return a new code for the TV; a paired TV's last one ends.

        Past the limit the oldest code of the block of addresses that has the most open, within the
        line that has, gives way, so that whoever asks for many ends their own first and keeps
        nobody from pairing.
        """
        with self._lock:
            self._prune()
            if tv_id is not None:
                self._open = {
                    key: a
                    for key, a in self._open.items()
                    if a.tv_id != tv_id or key in self._claimed
                }
            block = _block(address)
            if len(self._open) >= MAX_OPEN:
                # Kept in the order they were asked for in.
                may_go = {k: a.block for k, a in self._open.items() if k not in self._claimed}
                lines = Counter(line for line, _ in [*may_go.values(), block])
                may_go = {k: b for k, b in may_go.items() if lines[b[0]] == max(lines.values())}
                held = Counter([*may_go.values(), block])
                most = max((held[b] for b in may_go.values()), default=0)
                oldest = next((k for k, b in may_go.items() if held[b] == most), None)
                if oldest is not None:
                    del self._open[oldest]
            while True:
                code = f"{secrets.randbelow(1_000_000):06d}"
                key = self._hash(code)
                if key not in self._open:
                    break
            self._numbers.pop(key, None)
            expires = self._clock() + CODE_SECONDS
            self._open[key] = Asked(token_hash, tv_id, block, seen, expires)
        return code

    def look(self, code: str) -> Asked | None:
        with self._lock:
            return self._unclaimed(self._hash(code))

    def _unclaimed(self, key: str) -> Asked | None:
        self._prune()
        return None if key in self._claimed else self._open.get(key)

    def open_for(self, code: str, *, near: bool) -> Needed | int | None:
        """What a phone that opened the code is told: the number is needed, or else how long the
        code still works; None where there is no such code. A needed number is made here."""
        with self._lock:
            key = self._hash(code)
            asked = self._unclaimed(key)
            if asked is None:
                return None
            if self._make_number(key, near=near) is None:
                return self._left(asked)
            return Needed(self._left(asked))

    def claim(
        self, code: str, *, match: str | None, near: bool
    ) -> Asked | Needed | WrongNumber | None:
        """As ``look``, for one alone, until ``end`` or ``release``; to its TV it stays open.

        Away from the TV's network, or once the code has a number, *match* must be that number;
        any other ends the code. Checked and ended in one step, so a code has one try.
        """
        with self._lock:
            key = self._hash(code)
            asked = self._unclaimed(key)
            if asked is None:
                return None
            number = self._numbers.get(key)
            if number is not None or not near:
                if match is None:
                    self._make_number(key, near=near)
                    return Needed(self._left(asked))
                if number is None or not secrets.compare_digest(
                    match.encode(errors="replace"), number.encode()
                ):
                    self._end_from_phone(key, asked, "wrong")
                    return WrongNumber()
            self._claimed.add(key)
            return asked

    def stop(self, code: str) -> bool:
        """End the code, as the person at the phone did not start this pairing."""
        with self._lock:
            key = self._hash(code)
            asked = self._unclaimed(key)
            if asked is None:
                return False
            self._end_from_phone(key, asked, "stopped")
            return True

    def number_of(self, token_hash: str) -> str | None:
        """The number the TV that holds the token is to show, where its code has one."""
        with self._lock:
            self._prune()
            for key, asked in self._open.items():
                if asked.token_hash == token_hash and key in self._numbers:
                    return self._numbers[key]
        return None

    def why_ended(self, token_hash: str) -> str | None:
        """``wrong`` or ``stopped`` where a phone ended the code of the TV that holds the token."""
        with self._lock:
            self._prune()
            ended = self._ended.get(token_hash)
        return None if ended is None else ended[0]

    def _make_number(self, key: str, *, near: bool) -> str | None:
        if not near and key not in self._numbers:
            self._numbers[key] = str(10 + secrets.randbelow(90))
        return self._numbers.get(key)

    def _left(self, asked: Asked) -> int:
        return max(1, math.ceil(asked.expires - self._clock()))

    def _end_from_phone(self, key: str, asked: Asked, why: str) -> None:
        del self._open[key]
        self._numbers.pop(key, None)
        self._ended[asked.token_hash] = (why, asked.expires)

    def end(self, code: str) -> None:
        with self._lock:
            key = self._hash(code)
            self._claimed.discard(key)
            self._dropped.discard(key)
            self._open.pop(key, None)
            self._numbers.pop(key, None)

    def drop(self, token_hash: str) -> None:
        """End the code of the TV that holds the token, as it stops showing it; one being paired
        right now is left to its pairing, and ends with it."""
        with self._lock:
            for key, a in self._open.items():
                if a.token_hash == token_hash and key in self._claimed:
                    self._dropped.add(key)
            self._open = {
                key: a
                for key, a in self._open.items()
                if a.token_hash != token_hash or key in self._claimed
            }

    def release(self, code: str) -> None:
        with self._lock:
            key = self._hash(code)
            self._claimed.discard(key)
            if key in self._dropped:
                self._dropped.discard(key)
                self._open.pop(key, None)

    def joined(self, token_hash: str) -> None:
        """Tell the TV that asked for the token that its code was used and its own token stands."""
        with self._lock:
            now = self._clock()
            self._joined = {k: t for k, t in self._joined.items() if t > now}
            if len(self._joined) < MAX_OPEN:
                self._joined[token_hash] = now + CODE_SECONDS

    def was_joined(self, token_hash: str) -> bool:
        with self._lock:
            return self._joined.get(token_hash, 0.0) > self._clock()

    def seconds_left(self, token_hash: str) -> int | None:
        """How long the code of the TV that holds the token still works; None once it does not."""
        with self._lock:
            self._prune()
            for asked in self._open.values():
                if asked.token_hash == token_hash:
                    return self._left(asked)
        return None


_codes = PairingCodes()


def get_codes() -> PairingCodes:
    return _codes
