"""The engine's stored indexer-status fields match the in-memory status record."""

from __future__ import annotations

import dataclasses

from mediaman.domain.engine.config_store import STATUS_FIELDS
from mediaman.domain.engine.indexers.status import IndexerStatus


def test_status_fields_are_the_fields_of_indexer_status_with_its_defaults():
    defaults = {f.name: f.default for f in dataclasses.fields(IndexerStatus)}

    assert defaults == STATUS_FIELDS
