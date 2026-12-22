"""Custom data types: what to know about them, without asking the API.

Creating and changing them is now the clients' ``data_types`` namespace
(``client.data_types.create(...)``, on `FulcraAPI` and `AsyncFulcraAPI`);
the functions here that did that take a ``FulcraAPI`` as their first
argument and call it.
"""

import json
from uuid import UUID

from typing_extensions import deprecated

V1_BASE_TYPES = ("Event", "Metric")

# Fields every record of a v1 base type has; a custom type's own fields are
# the rest of its schema
_EVENT_FIELDS = frozenset({"id", "start_time", "end_time", "tags", "sources"})
V1_BASE_FIELDS = {"Event": _EVENT_FIELDS, "Metric": _EVENT_FIELDS | {"value", "unit"}}

# The v1alpha1 base types a user-defined annotation is built on
ANNOTATION_BASE_TYPES = (
    "MomentAnnotation",
    "DurationAnnotation",
    "BooleanAnnotation",
    "NumericAnnotation",
    "ScaleAnnotation",
)


def is_v1_base_type(name: str) -> bool:
    """Whether ``name`` is a v1 custom base type (``Event`` or ``Metric``)."""
    return name in V1_BASE_TYPES


# The catalog category of user-defined data types. The server sends
# "user_configured" today; "user_defined" replaces it (PLAT-375). Treat the two
# as one category so filters work before, during and after the rename.
USER_DEFINED_CATEGORIES = frozenset({"user_defined", "user_configured"})


def is_user_defined(entry: dict) -> bool:
    """Whether a catalog entry is a user-defined data type (yours or shared)."""
    return bool(USER_DEFINED_CATEGORIES.intersection(entry.get("categories") or []))


def has_category(entry: dict, category: str) -> bool:
    """Whether a catalog entry is in ``category``, with either name of the
    user-defined category matching both."""
    if category in USER_DEFINED_CATEGORIES:
        return is_user_defined(entry)
    return category in (entry.get("categories") or [])


def _split_shorthand(data_type_id: str, base_types: tuple[str, ...]) -> tuple[str, str] | None:
    """(base type, UUID) for an id that is exactly ``<base>/<UUID>`` with
    ``<base>`` in ``base_types``, else None. Nothing may follow the UUID: an id
    like ``Event/<uuid>/extra`` must not stand in for ``Event/<uuid>``."""
    base_type, sep, rest = data_type_id.partition("/")
    if not sep or base_type not in base_types:
        return None
    try:
        return base_type, str(UUID(rest))
    except ValueError:
        return None


def parse_v1_shorthand(data_type_id: str) -> tuple[str, str]:
    """Split a ``"<BaseType>/<UUID>"`` id into its base type and UUID string.

    Raises:
        ValueError: If the id isn't exactly ``<Event|Metric>/<UUID>``.
    """
    parsed = _split_shorthand(data_type_id, V1_BASE_TYPES)
    if parsed is None:
        raise ValueError("v1 data type id must be <Event|Metric>/<UUID>")
    return parsed


def parse_annotation_shorthand(data_type_id: str) -> tuple[str, str]:
    """Split a ``"<AnnotationType>/<UUID>"`` id (e.g. ``MomentAnnotation/<UUID>``)
    into its base type and UUID string.

    Raises:
        ValueError: If the id isn't exactly ``<AnnotationType>/<UUID>``.
    """
    parsed = _split_shorthand(data_type_id, ANNOTATION_BASE_TYPES)
    if parsed is None:
        raise ValueError(
            "annotation data type id must be <AnnotationType>/<UUID>, e.g. MomentAnnotation/<UUID>"
        )
    return parsed


@deprecated(
    "fulcra_api.data_type_management.create_data_type() is deprecated; use client.data_types.create() instead."
)
def create_data_type(
    source,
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
) -> dict:
    """Create a custom data type from a resolved base-type catalog entry.

    Deprecated:
        Use `client.data_types.create()` instead.

    Dispatches to the right backend based on the base type's ``api_version``: v1
    custom types (Event / Metric) go to input-service, v1alpha1 annotations go to
    user-service. Options that don't apply to the resolved version are rejected
    with a ``ValueError`` rather than silently ignored.

    Params:
        source: A FulcraAPI to create through.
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
    return source.data_types.create(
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


@deprecated(
    "fulcra_api.data_type_management.archive_data_type() is deprecated; use client.data_types.archive() instead."
)
def archive_data_type(source, base_type: str, data_type_id: str) -> dict:
    """
    Archive (soft-delete) a v1 custom data type by marking it deprecated.

    Deprecated:
        Use `client.data_types.archive()` instead.
    """
    return source.data_types.archive(base_type, data_type_id)


@deprecated(
    "fulcra_api.data_type_management.restore_data_type() is deprecated; use client.data_types.restore() instead."
)
def restore_data_type(source, base_type: str, data_type_id: str) -> dict:
    """
    Restore an archived v1 custom data type by clearing its deprecated flag.

    Deprecated:
        Use `client.data_types.restore()` instead.
    """
    return source.data_types.restore(base_type, data_type_id)


@deprecated(
    "fulcra_api.data_type_management.add_fields() is deprecated; use client.data_types.add_fields() instead."
)
def add_fields(source, data_type: dict, new_fields: dict | str) -> dict:
    """Add optional fields to a v1 custom data type, keeping its existing ones.

    Deprecated:
        Use `client.data_types.add_fields()` instead.

    ``data_type`` is the type's catalog entry (it carries the current schema).
    Only additions are allowed: a new field may not reuse an existing name or
    be required, since records already stored don't have it. Removing,
    renaming or retyping fields would leave existing records out of step with
    the type, so this function never sends such a change.

    The API replaces a type's whole custom-fields schema on update, so this
    reads the current fields, appends the new ones and sends the result.

    Returns the updated data type's spec.
    """
    return source.data_types.add_fields(data_type, new_fields)


def _parse_fields_schema(fields_schema: dict | str) -> dict:
    """Parse and check a custom-fields JSON Schema fragment."""
    if isinstance(fields_schema, str):
        try:
            parsed = json.loads(fields_schema)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON for fields schema: {exc}")
    else:
        parsed = fields_schema
    if not isinstance(parsed, dict):
        raise ValueError("Fields schema must be a JSON object.")
    # Fulcra merges the fragment's properties into the base type's
    # schema and rejects a fragment without any
    properties = parsed.get("properties")
    if not isinstance(properties, dict) or not properties:
        raise ValueError(
            'Fields schema must define the fields to add under "properties", e.g. '
            '{"properties": {"mood": {"type": "string"}}}.'
        )
    return parsed


def _schema_json(fields_schema: dict | str) -> str:
    """Normalize a JSON Schema into the JSON *string* record_spec.schema expects.

    The API stores the additional-fields schema as JSON text, so a dict is
    serialized and a string is validated and re-serialized.
    """
    return json.dumps(_parse_fields_schema(fields_schema))


# Truthy/falsy strings accepted for a boolean annotation value. Mirrors the set
# click's BoolParamType recognizes, so the CLI behaves the same after the coercion
# moved off click's param types and into this front-end-agnostic module.
_TRUE_STRINGS = {"1", "true", "t", "yes", "y", "on"}
_FALSE_STRINGS = {"0", "false", "f", "no", "n", "off"}


def _parse_bool(value: str) -> bool:
    """Parse a boolean annotation value string, raising ValueError if unrecognized."""
    normalized = value.strip().lower()
    if normalized in _TRUE_STRINGS:
        return True
    if normalized in _FALSE_STRINGS:
        return False
    raise ValueError(f"'{value}' is not a valid boolean value.")


def _parse_float(value: str) -> float:
    """Parse a numeric annotation value string, raising ValueError if invalid."""
    try:
        return float(value)
    except ValueError:
        raise ValueError(f"'{value}' is not a valid numeric value.")
