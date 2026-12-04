"""Custom data types: ``client.data_types``."""

import json
from typing import Any, Dict, List, Optional

from ..data_type_management import (
    V1_BASE_FIELDS,
    _parse_bool,
    _parse_fields_schema,
    _parse_float,
    _schema_json,
    is_v1_base_type,
    parse_v1_shorthand,
)
from ._catalog import Catalog
from ._namespace import C, Namespace, operation
from ._tags import Tags
from ._transport import Request, Steps


class DataTypes(Namespace[C]):
    """Creating and changing custom data types: v1 Event and Metric types,
    and v1alpha1 annotations."""

    @operation
    def create(
        self,
        data_type: dict,
        name: str,
        *,
        description: str | None = None,
        unit: str | None = None,
        aggregation: str | None = None,
        scale: dict | None = None,
        value_map: dict | None = None,
        fields_schema: dict | str | None = None,
        tags: list[str] | None = None,
        raw_value: str | None = None,
        scale_labels: list[str] | None = None,
    ) -> Steps[dict]:
        """Create a custom data type from a resolved base-type catalog entry.

        Dispatches to the right backend based on the base type's ``api_version``: v1
        custom types (Event / Metric) go to input-service, v1alpha1 annotations go to
        user-service. Options that don't apply to the resolved version are rejected
        with a ``ValueError`` rather than silently ignored.

        Params:
                data_type: A resolved base-type catalog entry (see
                FulcraAPI.resolve_data_type); its ``id`` is the base type and its
                ``api_version`` selects the backend.
            name: Human-readable name for the new type.
            description: Description of the type (required for v1; optional otherwise).
            unit: Unit of measurement (v1 Metric / v1alpha1 numeric annotations).
            aggregation: Metric aggregation, ``"cumulative"`` or ``"discrete"``
                (v1 Metric record spec / v1alpha1 metric kind).
            scale: v1 Metric scale as ``{"min": int, "max": int, "step": int}``.
            value_map: v1 Metric mapping of integer values to labels.
            fields_schema: v1 JSON Schema (dict or JSON string) of additional fields.
            tags: Tags to attach (v1alpha1 annotations only).
            raw_value: Default record value as an unparsed string (v1alpha1 numeric /
                boolean annotations only); coerced here per annotation type.
            scale_labels: Exactly five labels for a v1alpha1 ScaleAnnotation.

        Returns:
            The created data type's spec / annotation dict.

        Raises:
            ValueError: For an unsupported base type, a missing required description,
                an option that doesn't apply to the resolved API version, or an
                unparseable value / fields schema.
        """
        api_version = data_type.get("api_version")
        base_type = data_type["id"]

        if api_version == "v1":
            return (
                yield from self._create_v1(
                    base_type,
                    name,
                    description=description,
                    unit=unit,
                    aggregation=aggregation,
                    scale=scale,
                    value_map=value_map,
                    fields_schema=fields_schema,
                    tags=tags,
                    raw_value=raw_value,
                    scale_labels=scale_labels,
                )
            )

        if api_version == "v1alpha1":
            return (
                yield from self._create_annotation_from(
                    data_type,
                    name,
                    description=description,
                    unit=unit,
                    aggregation=aggregation,
                    scale=scale,
                    value_map=value_map,
                    fields_schema=fields_schema,
                    tags=tags,
                    raw_value=raw_value,
                    scale_labels=scale_labels,
                )
            )

        raise ValueError(f"Cannot create a data type from base type '{base_type}'.")

    def _create_v1(
        self,
        base_type: str,
        name: str,
        *,
        description: str | None,
        unit: str | None,
        aggregation: str | None,
        scale: dict | None,
        value_map: dict | None,
        fields_schema: dict | str | None,
        tags: list[str] | None,
        raw_value: str | None,
        scale_labels: list[str] | None,
    ) -> Steps[dict]:
        """Build and POST the body for a v1 custom data type (Event or Metric)."""
        if not is_v1_base_type(base_type):
            raise ValueError(
                f"'{base_type}' is not a v1 base type; expected Event or Metric."
            )

        # These options only exist for v1alpha1 annotations; there is no v1 equivalent.
        annotation_only = {
            "tags": tags,
            "value": raw_value,
            "scale labels": scale_labels,
        }
        used = [opt for opt, val in annotation_only.items() if val]
        if used:
            raise ValueError(
                f"{', '.join(used)} cannot be used with v1 data type {base_type}."
            )

        # The server currently requires a description on v1 data types; surface a
        # clear error instead of the raw 422 the missing field would otherwise cause.
        if description is None or not description.strip():
            raise ValueError("A description is required (use -d/--description).")

        # unit/aggregation/scale/value_map are part of the Metric record spec and are
        # rejected by the server (422) for any other base type
        metric_only = {
            "unit": unit,
            "aggregation": aggregation,
            "scale": scale,
            "value_map": value_map,
        }
        if base_type != "Metric":
            used = [opt for opt, val in metric_only.items() if val is not None]
            if used:
                raise ValueError(
                    f"{', '.join(used)} may only be set for the Metric base type."
                )

        record_spec: dict = {}
        if unit is not None:
            record_spec["unit"] = unit
        if aggregation is not None:
            record_spec["aggregation"] = aggregation
        if scale is not None:
            record_spec["scale"] = scale
        if value_map is not None:
            record_spec["value_map"] = value_map
        if fields_schema is not None:
            record_spec["schema"] = _schema_json(fields_schema)

        body: dict = {"name": name}
        if description is not None:
            body["description"] = description
        if record_spec:
            body["record_spec"] = record_spec

        return (yield from self._post_v1(base_type, body))

    def _create_annotation_from(
        self,
        data_type: dict,
        name: str,
        *,
        description: str | None,
        unit: str | None,
        aggregation: str | None,
        scale: dict | None,
        value_map: dict | None,
        fields_schema: dict | str | None,
        tags: list[str] | None,
        raw_value: str | None,
        scale_labels: list[str] | None,
    ) -> Steps[dict]:
        """Validate options and create a v1alpha1 annotation via user-service."""
        base_type = data_type["id"]
        scale_labels = list(scale_labels or [])
        tags = list(tags or [])

        # fields schema and the v1 Metric options have no v1alpha1 equivalent.
        if fields_schema is not None:
            raise ValueError("fields schema is only valid for v1 data types.")
        if scale is not None:
            raise ValueError("scale is only valid for v1 Metric data types.")
        if value_map is not None:
            raise ValueError("value map is only valid for v1 Metric data types.")

        # aggregation/value/unit only apply to annotations backed by a metric record.
        if data_type.get("record_spec", {}).get("type") != "metric":
            if aggregation is not None:
                # TODO: DurationAnnotation actually does support metric aggregation.
                raise ValueError(
                    f"aggregation cannot be used with base data type {base_type}."
                )
            if raw_value is not None:
                raise ValueError(
                    f"value cannot be used with base data type {base_type}."
                )
            if unit is not None:
                raise ValueError(
                    f"unit cannot be used with base data type {base_type}."
                )

        # TODO: Possibly update type metadata to be able to determine that this is a scale
        if base_type != "ScaleAnnotation" and scale_labels:
            raise ValueError(
                f"scale labels cannot be used with base data type {base_type}."
            )

        value = None
        match base_type:
            case "MomentAnnotation":
                annotation_type = "moment"
            case "DurationAnnotation":
                annotation_type = "duration"
            case "BooleanAnnotation":
                annotation_type = "boolean"
                # user-service does not accept a unit for boolean annotations
                if unit is not None:
                    raise ValueError(
                        f"unit cannot be used with base data type {base_type}."
                    )
                if raw_value is not None:
                    value = _parse_bool(raw_value)
            case "NumericAnnotation":
                annotation_type = "numeric"
                if raw_value is not None:
                    value = _parse_float(raw_value)
            case "ScaleAnnotation":
                annotation_type = "scale"
                if len(scale_labels) != 5:
                    raise ValueError(
                        "scale labels must be exactly 5 values with base data type "
                        f"{base_type}."
                    )
                # user-service does not accept a unit for scale annotations
                if unit is not None:
                    raise ValueError(
                        f"unit cannot be used with base data type {base_type}."
                    )
            case _:
                raise ValueError(f"Unsupported base type: {base_type}")

        return (
            yield from DataTypes.create_annotation.steps(
                self,
                annotation_type=annotation_type,
                name=name,
                description=description,
                tags=tags,
                metric_kind=aggregation,
                value=value,
                unit=unit,
                scale_labels=scale_labels,
            )
        )

    @operation
    def archive(self, base_type: str, data_type_id: str) -> Steps[dict]:
        """Archive (soft-delete) a v1 custom data type by marking it deprecated."""
        return (
            yield from DataTypes.update.steps(
                self, base_type, data_type_id, {"deprecated": True}
            )
        )

    @operation
    def restore(self, base_type: str, data_type_id: str) -> Steps[dict]:
        """Restore an archived v1 custom data type by clearing its deprecated flag."""
        return (
            yield from DataTypes.update.steps(
                self, base_type, data_type_id, {"deprecated": False}
            )
        )

    @operation
    def add_fields(self, data_type: dict, new_fields: dict | str) -> Steps[dict]:
        """Add optional fields to a v1 custom data type, keeping its existing ones.

        ``data_type`` is the type's catalog entry (it carries the current schema).
        Only additions are allowed: a new field may not reuse an existing name or
        be required, since records already stored don't have it. Removing,
        renaming or retyping fields would leave existing records out of step with
        the type, so this function never sends such a change.

        The API replaces a type's whole custom-fields schema on update, so this
        reads the current fields, appends the new ones and sends the result.

        Returns the updated data type's spec.
        """
        base_type, type_uuid = parse_v1_shorthand(data_type.get("id", ""))
        added = _parse_fields_schema(new_fields)
        if added.get("required"):
            raise ValueError(
                "New fields must be optional: records already stored don't have them. "
                'Leave "required" out.'
            )
        unsupported = set(added) - {"type", "properties", "required"}
        if unsupported:
            raise ValueError(
                'Only new fields under "properties" can be added; '
                f"remove {', '.join(sorted(unsupported))}."
            )

        current = (data_type.get("record_spec") or {}).get("schema")
        if current is None:
            current = yield from Catalog.schema.steps(
                self._client.catalog,
                data_type=data_type["id"],
                api_version="v1",
                fulcra_userid=data_type.get("fulcra_userid"),
            )
        if isinstance(current, str):
            current = json.loads(current)
        if not isinstance(current, dict) or not isinstance(
            current.get("properties"), dict
        ):
            raise ValueError(f"Could not read the current fields of {data_type['id']}.")

        existing = current["properties"]
        clashes = sorted(name for name in added["properties"] if name in existing)
        if clashes:
            raise ValueError(
                f"{data_type['id']} already has {', '.join(clashes)}. Existing fields "
                "can't be changed; create a new data type for that."
            )

        # The stored schema includes the base type's fields, which the server adds
        # back itself; send only the type's own fields
        base_fields = V1_BASE_FIELDS[base_type]
        properties = {
            name: spec for name, spec in existing.items() if name not in base_fields
        }
        properties.update(added["properties"])
        fragment: dict = {"properties": properties}
        required = [f for f in current.get("required") or [] if f not in base_fields]
        if required:
            fragment["required"] = required

        return (
            yield from DataTypes.update.steps(
                self,
                base_type,
                type_uuid,
                {"record_spec": {"schema": json.dumps(fragment)}},
            )
        )

    def _post_v1(self, base_type: str, body: dict) -> Steps[dict]:
        """
        Create a v1 custom data type (Event or Metric).

        The server assigns the type's UUID; the create request redirects (303)
        to the new resource, which the transport follows with a GET, so the
        created spec is returned.

        Params:
            base_type: The v1 base type ("Event" or "Metric").
            body: The create request body (name, description, record_spec, ...).

        Returns:
            The created data type's spec (including its "<BaseType>/<UUID>" id).
        """
        response = yield Request(
            f"/input/v1/data_type/{base_type}", method="POST", data=body
        )
        return json.loads(response.content)

    @operation
    def update(self, base_type: str, data_type_id: str, body: dict) -> Steps[dict]:
        """
        Update a v1 custom data type.

        Used to change metadata and to archive/restore a type via the
        ``deprecated`` field. The update redirects (303) to the resource, which
        the transport follows with a GET, so the updated spec is returned.

        Params:
            base_type: The v1 base type ("Event" or "Metric").
            data_type_id: The type's UUID.
            body: The update request body (e.g. {"deprecated": True}).

        Returns:
            The updated data type's spec.
        """
        response = yield Request(
            f"/input/v1/data_type/{base_type}/{data_type_id}", method="PUT", data=body
        )
        return json.loads(response.content)

    @operation
    def create_annotation(
        self,
        annotation_type: str,
        name: str,
        description: Optional[str],
        tags: List[str],
        metric_kind: Optional[str] = None,
        value: Optional[Any] = None,
        unit: Optional[str] = None,
        scale_labels: Optional[List[str]] = None,
    ) -> Steps[Dict]:
        """
        Create a v1alpha1 annotation (a user-configured data type) from its
        parts. `create` builds these from a base type's catalog entry, and
        checks the options first.
        """
        tag_ids = []
        if len(tags) > 0:
            found = yield from Tags.create_many.steps(self._client.tags, tags)
            tag_ids = [t["id"] for t in found]

        spec = None
        measurement_spec = None
        if annotation_type == "duration":
            measurement_spec = {
                "measurement_type": "duration",
                "value_type": "duration",
                "unit": None,
            }
        elif annotation_type == "boolean":
            measurement_spec = {
                "measurement_type": "boolean",
                "value_type": "boolean",
                "unit": None,
                "boolean": {"value": value},
            }
        elif annotation_type == "numeric":
            measurement_spec = {
                "measurement_type": "custom",
                "unit": unit,
                "custom": {"value": value},
            }
        elif annotation_type == "scale":
            spec = {
                "scale": {
                    "label_mapping": {
                        "mapping_type": "string",
                        "string": {
                            "mapping": (
                                {(i + 1): v for i, v in enumerate(scale_labels)}
                                if scale_labels
                                else None
                            )
                        },
                    }
                }
            }
            measurement_spec = {
                "measurement_type": "scale",
                "value_type": "integer",
                "unit": None,
                "scale": {"value": None, "min_allowed": 1, "max_allowed": 5},
            }

        if metric_kind is not None and measurement_spec is not None:
            measurement_spec["metric_kind"] = metric_kind

        annotation_body = {
            "name": name,
            "description": description or "",
            "annotation_type": annotation_type,
            "measurement_spec": measurement_spec,
            "tags": tag_ids,
            "spec": spec,
        }
        response = yield Request(
            "/user/v1alpha1/annotation", method="POST", data=annotation_body
        )
        return json.loads(response.content)

    @operation
    def delete_annotation(self, annotation_id: str) -> Steps[None]:
        """
        Soft-deletes a user-defined annotation by ID.

        Requires a valid access token.
        """
        yield Request(f"user/v1alpha1/annotation/{annotation_id}", method="DELETE")

    @operation
    def restore_annotation(self, annotation_id: str) -> Steps[dict]:
        """
        Restore a soft-deleted user-defined annotation by ID.

        Requires a valid access token.
        """
        response = yield Request(
            f"user/v1alpha1/annotation/{annotation_id}/cancel_deletion", method="POST"
        )
        return json.loads(response.content)
