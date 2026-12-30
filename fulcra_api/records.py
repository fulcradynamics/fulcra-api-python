"""High-level record operations: fetching and recording.

These now live on the clients' ``records`` namespace, which runs the same
logic on `FulcraAPI` and `AsyncFulcraAPI`::

    fulcra.records.get(entry, start, end)          # get_records(fulcra, entry, start, end)
    fulcra.records.record(entry, [{...}])          # record(fulcra, entry, [{...}])
    participant.records.get(entry, start, end)     # through a group participant

The functions here keep the old calling convention (the source first) and
delegate to it.
"""

from datetime import datetime

from typing_extensions import deprecated

from fulcra_api.client._records import (  # noqa: F401
    RecordValidationError,
    SchemaNotFoundError,
    build_v1_promql,
)


@deprecated(
    "fulcra_api.records.get_records() is deprecated; use client.records.get() instead."
)
def get_records(
    source,
    data_type: dict,
    start_time: datetime | None,
    end_time: datetime | None,
    *,
    latest: bool = False,
) -> list[dict]:
    """
    Deprecated:
        Use `client.records.get()` instead.

    Fetch records for one resolved catalog entry, through a `FulcraAPI` or a
    `FulcraGroupParticipant`. Same as ``source.records.get(...)``.
    """
    return source.records.get(data_type, start_time, end_time, latest=latest)


@deprecated(
    "fulcra_api.records.record() is deprecated; use client.records.record() instead."
)
def record(
    source,
    data_type: dict,
    records: list[dict],
    *,
    tags=(),
    sources=(),
    validate: bool = True,
    delivery: str | None = None,
) -> dict:
    """
    Deprecated:
        Use `client.records.record()` instead.

    Record records of one resolved catalog entry through a `FulcraAPI`.
    Same as ``source.records.record(...)``.
    """
    return source.records.record(
        data_type,
        records,
        tags=tags,
        sources=sources,
        validate=validate,
        delivery=delivery,
    )
