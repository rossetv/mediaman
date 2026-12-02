"""Path parameters that name a database row."""

from __future__ import annotations

from typing import Annotated

from fastapi import Path

#: The largest whole number SQLite takes: an id past it is refused as malformed rather than
#: failing when it is bound.
ID_MAX = 2**63 - 1

#: A row id from the address.
RowId = Annotated[int, Path(ge=1, le=ID_MAX)]
