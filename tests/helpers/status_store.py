"""Indexer health kept in memory, for tests."""

from __future__ import annotations

from mediaman.domain.engine.indexers.status import IndexerStatus


class InMemoryStatusStore:
    def __init__(self) -> None:
        self._data: dict[int, IndexerStatus] = {}

    def get(self, indexer_id: int) -> IndexerStatus | None:
        return self._data.get(indexer_id)

    def put(self, indexer_id: int, status: IndexerStatus) -> None:
        self._data[indexer_id] = status
