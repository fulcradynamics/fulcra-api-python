"""
Records: fetching, validating and recording them.

`Records` is the ``records`` namespace of `FulcraAPI` and `AsyncFulcraAPI`
(see `_namespace`); a group participant gets the read-only `RecordsReader`.
"""

import json
from datetime import datetime
from typing import Iterable, Optional
from uuid import UUID

import jsonschema

from .. import record_validation
from ..exceptions import FulcraAPIError
from ._catalog import Catalog
from ._common import _validation_message
from ._namespace import AnyC, C, Namespace, operation
from ._tags import Tags
from ._transport import Request, Steps

# --- PromQL ------------------------------------------------------------------


def build_v1_promql(
    data_type_id: str,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    *,
    latest: bool = False,
) -> str:
    """
    Build a PromQL query selecting a data type's records.

    A user-defined type's id (``Event/<uuid>``) can't be a PromQL metric name,
    which can't contain ``/``, so it's selected with a ``__name__`` matcher
    (``{__name__="Event/<uuid>"}``) instead.

    With ``latest=True``, emits a bare instant vector (just the selector), which
    the v1 records endpoint evaluates as the single most recent record.

    Otherwise encodes the window as a range vector anchored at the end time
    (``Type[<duration>s] @ <end_unix_ts>``), which the v1 records endpoint
    evaluates as records overlapping [start_time, end_time). Pre-epoch endpoints
    use an epoch anchor plus offset to avoid the backend's negative-time getter.
    """
    selector = f'{{__name__="{data_type_id}"}}' if "/" in data_type_id else data_type_id
    if latest:
        return selector
    duration = max(1, int((end_time - start_time).total_seconds()))
    timestamp = int(end_time.timestamp())
    if timestamp < 0:
        # The backend's timestamp getter panics on negative anchors. An epoch
        # anchor plus offset preserves the window without that conversion.
        # Split long offsets to avoid the parser's uint32 seconds-component limit.
        days, seconds = divmod(-timestamp, 86400)
        offset = (f"{days}d" if days else "") + (f"{seconds}s" if seconds else "")
        return f"{selector}[{duration}s] @ 0 offset {offset}"
    return f"{selector}[{duration}s] @ {timestamp}"


# --- errors ------------------------------------------------------------------


class SchemaNotFoundError(ValueError):
    """The data type's record schema couldn't be found, so records can't be checked."""


class RecordValidationError(ValueError):
    """A record doesn't match its data type's schema.

    ``index`` is the 0-based position of the first failing record.
    """

    def __init__(self, index: int, message: str):
        super().__init__(f"Validation error in record {index + 1}: {message}")
        self.index = index
        self.message = message


# --- the namespace -----------------------------------------------------------


def _query_v1(client, query: str, fulcra_userid: Optional[str]) -> Steps[bytes]:
    params = {"q": query}
    if fulcra_userid:
        params["fulcra_userid"] = fulcra_userid
    response = yield Request("/data/v1/records", query=params)
    return response.content


class RecordsReader(Namespace[AnyC]):
    """Reading records: what a group participant's ``records`` offers."""

    @operation
    def get(
        self,
        data_type: dict,
        start_time: datetime | None,
        end_time: datetime | None,
        *,
        latest: bool = False,
    ) -> Steps[list[dict]]:
        """
        Fetch records of one resolved catalog entry.

        Dispatches to the right endpoint based on the entry's api_version and
        record type, and returns a list of record dicts. With ``latest=True``,
        returns only the single most recent record (and start_time/end_time
        are ignored).

        Params:
            data_type: A resolved catalog entry (see `FulcraAPI.resolve_data_type`).
            start_time: Start of the time window (ignored when latest=True).
            end_time: End of the time window (ignored when latest=True).
            latest: Return only the most recent record instead of a window.

        Raises:
            ValueError: If the entry can't be mapped to an endpoint (unsupported
                api_version/record type, a malformed annotation shorthand, a v1
                type queried through a group participant, or latest requested
                for a non-v1 type -- only v1 has a latest-record query).
        """
        client = self._client
        api_version = data_type["api_version"]
        record_type = data_type.get("record_spec", {}).get("type")

        # Only the v1 endpoint can return a single latest record; v0 and v1alpha1
        # require a real time window.
        if latest and api_version != "v1":
            raise ValueError(
                "Fetching the latest record is only supported for v1 data types; "
                f"provide a time range instead (data type '{data_type['id']}')."
            )

        # A custom type's shorthand, "<Base Type>/<UUID>": a user-configured
        # annotation (v1alpha1) or a user-defined type (v1).
        annotation_id = None
        parts = data_type["id"].split("/", maxsplit=2)
        base_type = parts[0]
        if len(parts) > 1:
            try:
                annotation_id = UUID(parts[1])
            except ValueError:
                raise ValueError(
                    f"Custom data type '{data_type['id']}' must be written "
                    "<Base Type>/<UUID>"
                )

        owner = client._owner_scope(data_type)

        if api_version == "v0" and record_type == "metric":
            params = {
                "start_time": start_time,
                "end_time": end_time,
                "metric": data_type["id"],
            }
            response = yield Request(
                client._v0_data_path("metric_samples", owner), query=params
            )
            return json.loads(response.content)

        if api_version == "v1alpha1" and record_type in ("metric", "event"):
            path = f"{record_type}/{base_type}"
            if annotation_id:
                path = f"{path}/{annotation_id}"
            params = {"start_time": start_time, "end_time": end_time}
            if owner is not None:
                params["fulcra_userid"] = owner
            response = yield Request(
                f"/data/v1alpha1/{path}", query=client._v1alpha1_query(params)
            )
            return json.loads(response.content)

        if api_version == "v1" and record_type in ("metric", "event"):
            if not client._supports_v1_records:
                raise ValueError(
                    "Group participant queries are not supported for v1 data types."
                )
            # the full id: a user-defined type (Event/<uuid>) is its own data
            # type, not its base type
            query = build_v1_promql(
                data_type["id"], start_time, end_time, latest=latest
            )
            resp = yield from _query_v1(client, query, owner)
            # The v1 records endpoint streams JSONL (one record per line).
            return [json.loads(line) for line in resp.splitlines() if line.strip()]

        raise ValueError(
            f"Could not derive API endpoint for data type '{data_type['id']}'"
        )


class Records(RecordsReader[C]):
    """A user's records: ``client.records``."""

    @operation
    def query(self, query: str, fulcra_userid: Optional[str] = None) -> Steps[bytes]:
        """
        Records selected by a PromQL query (e.g. ``"HeartRate[1h] @ 1717200000"``),
        as raw JSON lines (see `build_v1_promql`).

        Params:
            query: The PromQL query.
            fulcra_userid: Query another user's data (requires an active
                datashare from that user).
        """
        return (yield from _query_v1(self._client, query, fulcra_userid))

    @operation
    def upload(
        self,
        data_type_id: str,
        records: list[dict],
        api_version: str,
        *,
        delivery: str | None = None,
    ) -> Steps[dict]:
        """
        Upload records to a data type, by its id, as they are: no tags or
        sources added and no validation (see `record` for those).

        Params:
            data_type_id: The Fulcra data type to record (e.g. "NumericAnnotation").
            records: The records (their fields depend on the data type).
            api_version: The data type's API version.
            delivery: How the server delivers the records. None (the default) or
                "batch" queues them for batch ingestion. "immediate" takes exactly
                one record of a v1 data type: the server validates it up front
                (rejecting an invalid record with a 422) and delivers it straight
                to processing and to user-facing events such as webhooks.

        Returns:
            ``{"upload_id": ...}``

        Raises:
            ValueError: If delivery is "immediate" and there isn't exactly one
                record, or delivery isn't one of the values above.
        """
        query = {"api_version": api_version}
        if delivery is not None:
            if delivery not in ("batch", "immediate"):
                raise ValueError(
                    f"delivery must be 'batch' or 'immediate', not {delivery!r}"
                )
            if delivery == "immediate" and len(records) != 1:
                raise ValueError(
                    "Immediate delivery takes exactly one record; "
                    f"got {len(records)}."
                )
            query["delivery"] = delivery
        response = yield Request(
            f"/ingest/v1/record/{data_type_id}",
            method="POST",
            query=query,
            data=records,
            content_type="application/x-jsonl",
        )
        return json.loads(response.content)

    @operation
    def validate(
        self,
        data_type_id: str,
        records: list[dict],
        api_version: str = "v1alpha1",
        *,
        allow_unknown_fields: bool = False,
    ) -> Steps[list[tuple[int, str, jsonschema.ValidationError]]]:
        """
        Check records against the schema of a data type, by its id.

        Beyond the schema itself, this checks what would otherwise be lost
        after upload: date-time values are checked the way the ETL for
        `api_version` parses them, and fields the data type doesn't declare
        (which the ETL drops) are errors unless `allow_unknown_fields` is set.
        Use `record_validation.is_unknown_fields_error` to tell those apart.

        Returns:
            ``(record_index, message, validation_error)`` for each error, a
            record's most relevant error first; empty if all are valid.

        Raises:
            FulcraAPIError: If the schema can't be fetched.
        """
        schema = yield from Catalog.schema.steps(
            self._client.catalog, data_type_id, api_version
        )
        if not allow_unknown_fields:
            schema = record_validation.strict_schema(schema)
        validator = jsonschema.validators.validator_for(schema)(
            schema,
            format_checker=record_validation.record_format_checker(api_version),
        )

        def rank(e: jsonschema.ValidationError):
            # sorted highest first: real problems before unknown fields, then
            # jsonschema's own relevance (higher is more relevant)
            known = not record_validation.is_unknown_fields_error(e)
            return (known, jsonschema.exceptions.relevance(e))

        errors = []
        for idx, record in enumerate(records):
            for e in sorted(validator.iter_errors(record), key=rank, reverse=True):
                errors.append((idx, _validation_message(e), e))
        return errors

    @operation
    def record(
        self,
        data_type: dict,
        records: list[dict],
        *,
        tags: Iterable[str] = (),
        sources: Iterable[str] = (),
        validate: bool = True,
        delivery: str | None = None,
    ) -> Steps[dict]:
        """
        Record records of one resolved catalog entry.

        Routes a user-configured annotation (v1alpha1 ``<Base Type>/<UUID>``)
        to its base type with an annotation source, resolves tag names to tag
        ids, merges tags and sources into every record (modifying them in
        place), checks the records against the data type's schema, and
        uploads them.

        Params:
            data_type: A resolved catalog entry (see `FulcraAPI.resolve_data_type`).
            records: The records to record.
            tags: Tag names to add to every record.
            sources: Sources to add to every record, in order, after any it has.
            validate: Check the records against the data type's schema first.
            delivery: "immediate", "batch", or None to choose: immediate for a
                single record of a v1 data type, batch otherwise.

        Returns:
            ``{"upload_id", "data_type", "record_count", "delivery", "warnings"}``,
            where ``data_type`` is the type the records were sent to and
            ``warnings`` lists fields that aren't part of the data type and
            will be dropped.

        Raises:
            ValueError: No records, or immediate delivery asked for more than
                one record or a non-v1 data type.
            RecordValidationError: A record doesn't match the schema.
            SchemaNotFoundError: The data type has no schema to validate against.
            FulcraAPIError: Any other API failure.
        """
        if not records:
            raise ValueError("No records to record.")

        api_version = data_type["api_version"]
        if delivery is None:
            delivery = (
                "immediate" if api_version == "v1" and len(records) == 1 else "batch"
            )
        elif delivery == "immediate":
            if api_version != "v1":
                raise ValueError(
                    "Immediate delivery is only supported for v1 data types, "
                    f"not {data_type['id']} ({api_version})."
                )
            if len(records) != 1:
                raise ValueError(
                    "Immediate delivery takes exactly one record; "
                    f"got {len(records)}."
                )
        elif delivery != "batch":
            raise ValueError(
                f"delivery must be 'batch' or 'immediate', not {delivery!r}"
            )

        # v1 types (e.g. "Event/<uuid>") go directly to that endpoint, but
        # v1alpha1 annotations go to their base type, marked with an
        # annotation source.
        target_type = data_type["id"]
        sources_to_add = list(sources)
        if "/" in data_type["id"] and api_version != "v1":
            target_type, annotation_uuid = data_type["id"].split("/", maxsplit=1)
            sources_to_add.append(
                f"com.fulcradynamics.annotation.{annotation_uuid.lower()}"
            )

        tag_ids = []
        if tags:
            found = yield from Tags.create_many.steps(self._client.tags, list(tags))
            tag_ids = [t["id"] for t in found]

        # Remove from each record what we're about to add, then append ours.
        for rec in records:
            if tag_ids:
                existing = [t for t in rec.get("tags", []) if t not in tag_ids]
                rec["tags"] = existing + tag_ids
            if sources_to_add:
                existing = [
                    s for s in rec.get("sources", []) if s not in sources_to_add
                ]
                rec["sources"] = existing + sources_to_add

        warnings = []
        if validate:
            warnings = yield from self._check(data_type, records)

        # Batch is the server's default, so only immediate is spelled out.
        response = yield from Records.upload.steps(
            self,
            target_type,
            records,
            api_version,
            delivery="immediate" if delivery == "immediate" else None,
        )
        return {
            "upload_id": response.get("upload_id"),
            "data_type": target_type,
            "record_count": len(records),
            "delivery": delivery,
            "warnings": warnings,
        }

    def _check(self, data_type: dict, records: list[dict]) -> Steps[list[str]]:
        """Check records against the schema; return warnings for unknown fields."""
        try:
            validation_errors = yield from Records.validate.steps(
                self, data_type["id"], records, api_version=data_type["api_version"]
            )
        except FulcraAPIError as exc:
            if exc.status_code == 404:
                raise SchemaNotFoundError(f"Schema not found for {data_type['id']}.")
            raise

        errors = [
            e
            for e in validation_errors
            if not record_validation.is_unknown_fields_error(e[2])
        ]
        if errors:
            index, message, _ = errors[0]
            raise RecordValidationError(index, message)

        # Unknown fields don't stop the upload: the record is kept without them.
        warnings = []
        warned = set()
        for index, _, error in validation_errors:
            for field in record_validation.unknown_fields(error):
                if field in warned:
                    continue
                warned.add(field)
                declared = ", ".join(sorted(error.schema.get("properties", {})))
                warnings.append(
                    f"record {index + 1}: field {field!r} isn't part of "
                    f"{data_type['id']} and will be dropped; its fields are: "
                    f"{declared}"
                )
        return warnings
