"""Characterization: the higher-level modules (`records`, `data_type_management`,
`connections`), which orchestrate several requests per call."""

import datetime

import pytest

from fulcra_api import connections, data_type_management, records
from fulcra_api.data_type_management import V1_BASE_FIELDS

from .conftest import Case, case_ids
from .harness import OTHER_USER_ID, THIRD_USER_ID, USER_ID, jsonl

UTC = datetime.timezone.utc
START = datetime.datetime(2026, 6, 1, tzinfo=UTC)
END = datetime.datetime(2026, 6, 2, tzinfo=UTC)
PRE_EPOCH = datetime.datetime(1960, 1, 1, tzinfo=UTC)
GROUP = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PARTICIPANT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
TYPE_UUID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
UDT = f"Event/{TYPE_UUID}"
ANNOTATION_UUID = "ffffffff-ffff-4fff-8fff-ffffffffffff"

# connections
MY_CHANNEL = "Event/c0c0c0c0-0000-4000-8000-000000000001"
THEIR_CHANNEL = "Event/c0c0c0c0-0000-4000-8000-000000000002"
THEIR_MESSAGE = "9e9e9e9e-0000-4000-8000-000000000001"
MY_MESSAGE = "9e9e9e9e-0000-4000-8000-000000000002"
NEW_RECORD_ID = "7a7a7a7a-0000-4000-8000-000000000001"

# A user-defined Event type's schema as the server serves it: its own fields
# plus the Event base fields every v1 record has.
SCHEMA = {
    "type": "object",
    "properties": {
        **{f: {} for f in sorted(V1_BASE_FIELDS["Event"])},
        "repo": {"type": "string"},
        "seconds": {"type": "number"},
    },
    "required": ["repo"],
}


def entry(id, api_version="v1", type="event", user=USER_ID, **extra):
    return {
        "id": id,
        "api_version": api_version,
        "fulcra_userid": user,
        "record_spec": {"type": type},
        **extra,
    }


def participant(api):
    return api.group_participant(GROUP, PARTICIPANT)


RECORD_CASES = [
    # --- get_records
    Case(
        "get_records_v0_metric",
        lambda api: records.get_records(
            api, entry("StepCount", "v0", "metric"), START, END
        ),
        [("GET", rf"/data/v0/{USER_ID}/metric_samples", [{"value": 1}])],
    ),
    Case(
        "get_records_v0_metric_other_user",
        lambda api: records.get_records(
            api, entry("StepCount", "v0", "metric", user=OTHER_USER_ID), START, END
        ),
        [("GET", rf"/data/v0/{OTHER_USER_ID}/metric_samples", [{"value": 1}])],
    ),
    Case(
        "get_records_v1alpha1_event",
        lambda api: records.get_records(
            api, entry("MomentAnnotation", "v1alpha1"), START, END
        ),
        [("GET", "/data/v1alpha1/event/MomentAnnotation", [{"id": 1}])],
    ),
    Case(
        "get_records_v1alpha1_annotation_shorthand",
        lambda api: records.get_records(
            api,
            entry(
                f"NumericAnnotation/{ANNOTATION_UUID}",
                "v1alpha1",
                "metric",
                user=OTHER_USER_ID,
            ),
            START,
            END,
        ),
        [
            (
                "GET",
                rf"/data/v1alpha1/metric/NumericAnnotation/{ANNOTATION_UUID}",
                [{"id": 1}],
            )
        ],
    ),
    Case(
        "get_records_bad_shorthand",
        lambda api: records.get_records(api, entry("Event/not-a-uuid"), START, END),
    ),
    Case(
        "get_records_v1_window",
        lambda api: records.get_records(
            api, entry("HeartRate", type="metric"), START, END
        ),
        [("GET", "/data/v1/records", jsonl([{"value": 60}, {"value": 61}]))],
    ),
    Case(
        "get_records_v1_udt_other_user",
        lambda api: records.get_records(
            api, entry(UDT, user=OTHER_USER_ID), START, END
        ),
        [("GET", "/data/v1/records", jsonl([{"repo": "a"}]))],
    ),
    Case(
        "get_records_v1_latest",
        lambda api: records.get_records(api, entry(UDT), None, None, latest=True),
        [("GET", "/data/v1/records", jsonl([{"repo": "a"}]))],
    ),
    Case(
        "get_records_v1_pre_epoch",
        lambda api: records.get_records(
            api,
            entry("HeartRate", type="metric"),
            PRE_EPOCH,
            PRE_EPOCH + datetime.timedelta(days=400, seconds=5),
        ),
        [("GET", "/data/v1/records", b"")],
    ),
    Case(
        "get_records_latest_non_v1",
        lambda api: records.get_records(
            api, entry("MomentAnnotation", "v1alpha1"), None, None, latest=True
        ),
    ),
    Case(
        "get_records_unsupported",
        lambda api: records.get_records(api, entry("Thing", "v0", "event"), START, END),
    ),
    Case(
        "get_records_participant_v1alpha1",
        lambda api: records.get_records(
            participant(api),
            entry("MomentAnnotation", "v1alpha1", user=OTHER_USER_ID),
            START,
            END,
        ),
        [("GET", "/data/v1alpha1/event/MomentAnnotation", [{"id": 1}])],
    ),
    Case(
        "get_records_participant_v0",
        lambda api: records.get_records(
            participant(api),
            entry("StepCount", "v0", "metric", user=OTHER_USER_ID),
            START,
            END,
        ),
        [
            (
                "GET",
                rf"/data/v0/pool/{GROUP}/participant/{PARTICIPANT}/metric_samples",
                [{"value": 1}],
            )
        ],
    ),
    Case(
        "get_records_participant_v1",
        lambda api: records.get_records(participant(api), entry(UDT), START, END),
    ),
    # --- record
    Case(
        "record_v1_single_is_immediate",
        lambda api: records.record(api, entry(UDT), [{"repo": "a"}]),
        [
            ("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA),
            ("POST", rf"/ingest/v1/record/{UDT}", {"upload_id": "up-1"}),
        ],
    ),
    Case(
        "record_v1_many_with_tags_sources_unknown_field",
        lambda api: records.record(
            api,
            entry(UDT),
            [
                {"repo": "a", "tags": ["t9"]},
                {"repo": "b", "extra": 1, "sources": ["s0", "s1"]},
            ],
            tags=["a", "b"],
            sources=["s1"],
        ),
        [
            ("GET", "/user/v1alpha1/tag", [{"id": "t1", "name": "a"}]),
            ("POST", "/user/v1alpha1/tag", {"id": "t2", "name": "b"}),
            ("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA),
            ("POST", rf"/ingest/v1/record/{UDT}", {"upload_id": "up-1"}),
        ],
    ),
    Case(
        "record_v1_forced_batch",
        lambda api: records.record(
            api, entry(UDT), [{"repo": "a"}], delivery="batch", validate=False
        ),
        [("POST", rf"/ingest/v1/record/{UDT}", {"upload_id": "up-1"})],
    ),
    Case(
        "record_v1alpha1_annotation_routes_to_base_type",
        lambda api: records.record(
            api,
            entry(f"NumericAnnotation/{ANNOTATION_UUID.upper()}", "v1alpha1", "metric"),
            [{"value": 3}],
        ),
        [
            (
                "GET",
                rf"/data/v1/catalog/NumericAnnotation/{ANNOTATION_UUID.upper()}/v1alpha1/schema",
                {"type": "object"},
            ),
            ("POST", "/ingest/v1/record/NumericAnnotation", {"upload_id": "up-1"}),
        ],
    ),
    Case(
        "record_validation_error",
        lambda api: records.record(api, entry(UDT), [{"repo": "a"}, {"seconds": "x"}]),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA)],
    ),
    Case(
        "record_schema_not_found",
        lambda api: records.record(api, entry(UDT), [{"repo": "a"}]),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", 404)],
    ),
    Case(
        "record_schema_500",
        lambda api: records.record(api, entry(UDT), [{"repo": "a"}]),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", 500)],
    ),
    Case("record_nothing", lambda api: records.record(api, entry(UDT), [])),
    Case(
        "record_immediate_non_v1",
        lambda api: records.record(
            api, entry("MomentAnnotation", "v1alpha1"), [{}], delivery="immediate"
        ),
    ),
    Case(
        "record_immediate_many",
        lambda api: records.record(api, entry(UDT), [{}, {}], delivery="immediate"),
    ),
    Case(
        "record_bad_delivery",
        lambda api: records.record(api, entry(UDT), [{}], delivery="soon"),
    ),
]

DATA_TYPE_CASES = [
    Case(
        "create_v1_event_with_fields",
        lambda api: data_type_management.create_data_type(
            api,
            entry("Event"),
            "Build finished",
            description="One per build",
            fields_schema={
                "properties": {"repo": {"type": "string"}},
                "required": ["repo"],
            },
        ),
        [("POST", "/input/v1/data_type/Event", {"id": UDT})],
    ),
    Case(
        "create_v1_metric",
        lambda api: data_type_management.create_data_type(
            api,
            entry("Metric", type="metric"),
            "Price",
            description="d",
            unit="USD",
            aggregation="mean",
            scale={"min": 0},
            value_map={"1": "a"},
        ),
        [("POST", "/input/v1/data_type/Metric", {"id": "Metric/x"})],
    ),
    Case(
        "create_v1_missing_description",
        lambda api: data_type_management.create_data_type(api, entry("Event"), "n"),
    ),
    Case(
        "create_v1_event_with_unit",
        lambda api: data_type_management.create_data_type(
            api, entry("Event"), "n", description="d", unit="kg"
        ),
    ),
    Case(
        "create_v1alpha1_numeric_with_tags",
        lambda api: data_type_management.create_data_type(
            api,
            entry("NumericAnnotation", "v1alpha1", "metric"),
            "Weight",
            description="d",
            unit="kg",
            aggregation="mean",
            tags=["health"],
            raw_value="1.5",
        ),
        [
            ("GET", "/user/v1alpha1/tag", []),
            ("POST", "/user/v1alpha1/tag", {"id": "t1", "name": "health"}),
            ("POST", "/user/v1alpha1/annotation", {"id": "ann-1"}),
        ],
    ),
    Case(
        "create_v1alpha1_boolean",
        lambda api: data_type_management.create_data_type(
            api,
            entry("BooleanAnnotation", "v1alpha1", "metric"),
            "Ate",
            raw_value="yes",
        ),
        [("POST", "/user/v1alpha1/annotation", {"id": "ann-1"})],
    ),
    Case(
        "create_v1alpha1_scale_needs_five_labels",
        lambda api: data_type_management.create_data_type(
            api,
            entry("ScaleAnnotation", "v1alpha1", "metric"),
            "Mood",
            scale_labels=["a"],
        ),
    ),
    Case(
        "create_unknown_api_version",
        lambda api: data_type_management.create_data_type(
            api, entry("StepCount", "v0"), "n"
        ),
    ),
    Case(
        "archive_data_type",
        lambda api: data_type_management.archive_data_type(api, "Event", TYPE_UUID),
        [("PUT", rf"/input/v1/data_type/Event/{TYPE_UUID}", {"id": UDT})],
    ),
    Case(
        "restore_data_type",
        lambda api: data_type_management.restore_data_type(api, "Event", TYPE_UUID),
        [("PUT", rf"/input/v1/data_type/Event/{TYPE_UUID}", {"id": UDT})],
    ),
    Case(
        "add_fields_fetches_schema",
        lambda api: data_type_management.add_fields(
            api, entry(UDT, user=USER_ID), {"properties": {"mood": {"type": "string"}}}
        ),
        [
            (
                "GET",
                rf"/data/v1/catalog/{UDT}/v1/schema",
                {
                    **SCHEMA,
                    "properties": {
                        **SCHEMA["properties"],
                        "start_time": {"type": "string"},
                    },
                },
            ),
            ("PUT", rf"/input/v1/data_type/Event/{TYPE_UUID}", {"id": UDT}),
        ],
    ),
    Case(
        "add_fields_uses_entry_schema",
        lambda api: data_type_management.add_fields(
            api,
            entry(
                UDT,
                record_spec={
                    "type": "event",
                    "schema": '{"properties": {"repo": {"type": "string"}}}',
                },
            ),
            '{"properties": {"mood": {"type": "string"}}}',
        ),
        [("PUT", rf"/input/v1/data_type/Event/{TYPE_UUID}", {"id": UDT})],
    ),
    Case(
        "add_fields_clash",
        lambda api: data_type_management.add_fields(
            api,
            entry(UDT, record_spec={"type": "event", "schema": SCHEMA}),
            {"properties": {"repo": {"type": "string"}}},
        ),
    ),
]


# A channel's schema as the server serves it: the channel fields plus the
# Event base fields every v1 record has.
CHANNEL_SCHEMA = {
    "type": "object",
    "properties": {
        **{f: {} for f in data_type_management.V1_BASE_FIELDS["Event"]},
        **connections.CHANNEL_FIELDS["properties"],
    },
    "required": connections.CHANNEL_FIELDS.get("required", []),
}


def _shares():
    return [
        {
            "datashare_name": "connect-our-agents: me and them",
            "fulcra_data_types": [MY_CHANNEL],
            "permissions": [{"allowed_fulcra_userid": OTHER_USER_ID.upper()}],
        },
        {
            "datashare_name": "unrelated",
            "fulcra_data_types": [UDT],
            "permissions": [{"allowed_fulcra_userid": THIRD_USER_ID}],
        },
    ]


def _grants():
    return [
        {"grant_type": "self"},
        {
            "grant_type": "user",
            "sharing_fulcra_userid": OTHER_USER_ID,
            "datashare_name": "connect-our-agents: them",
            "fulcra_data_types": [THEIR_CHANNEL],
        },
    ]


def _records_for(request):
    if request.url.params.get("fulcra_userid") == OTHER_USER_ID:
        return jsonl(
            [{"id": THEIR_MESSAGE, "kind": "message", "topic": "launch", "body": "hi"}]
        )
    return jsonl([{"id": MY_MESSAGE, "kind": "message", "body": "mine"}])


CONNECTION_ROUTES = [
    ("GET", "/user/v1/datashare", _shares()),
    ("GET", "/user/v1/dataset", _grants()),
    ("GET", "/data/v1/records", _records_for),
    ("GET", rf"/data/v1/catalog/{MY_CHANNEL}/v1/schema", CHANNEL_SCHEMA),
    ("POST", rf"/ingest/v1/record/{MY_CHANNEL}", {"upload_id": "up-1"}),
]

CONNECTION_CASES = [
    Case(
        "send_message_by_user_id",
        lambda api: connections.send_agent_message(
            api,
            OTHER_USER_ID,
            sender="me-agent",
            body="hello",
            topic="launch",
            priority="P2",
            record_id=NEW_RECORD_ID,
            sources=["src"],
        ),
        CONNECTION_ROUTES,
    ),
    Case(
        "send_message_by_channel",
        lambda api: connections.send_agent_message(
            api,
            MY_CHANNEL,
            sender="me-agent",
            body="hello",
            recipients=["them-agent"],
            record_id=NEW_RECORD_ID,
        ),
        CONNECTION_ROUTES,
    ),
    Case(
        "send_reply_inherits_topic",
        lambda api: connections.send_agent_message(
            api,
            OTHER_USER_ID,
            sender="me-agent",
            body="sure",
            reply_to=THEIR_MESSAGE,
            record_id=NEW_RECORD_ID,
        ),
        CONNECTION_ROUTES,
    ),
    Case(
        "send_ack_to_own_message",
        lambda api: connections.send_agent_message(
            api,
            OTHER_USER_ID,
            sender="me-agent",
            body="seen",
            ack=MY_MESSAGE,
            record_id=NEW_RECORD_ID,
        ),
        CONNECTION_ROUTES,
    ),
    Case(
        "send_to_unknown_user",
        lambda api: connections.send_agent_message(
            api, THIRD_USER_ID, sender="me-agent", body="hello", record_id=NEW_RECORD_ID
        ),
        CONNECTION_ROUTES,
    ),
    Case(
        "send_to_non_channel",
        lambda api: connections.send_agent_message(
            api, OTHER_USER_ID, sender="me-agent", body="hello", record_id=NEW_RECORD_ID
        ),
        [
            ("GET", "/user/v1/datashare", _shares()),
            (
                "GET",
                rf"/data/v1/catalog/{MY_CHANNEL}/v1/schema",
                {"type": "object", "properties": {"body": {"type": "string"}}},
            ),
        ],
    ),
]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", RECORD_CASES, ids=case_ids(RECORD_CASES))
def test_records(case, kind, run_case):
    if kind == "async" and "participant" in case.name:
        pytest.skip("AsyncFulcraAPI has no group participants yet")
    run_case(case, kind)


# The module's functions are shims over the data_types namespace, so on the
# async client they return its coroutines: the same cases cover both.
@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", DATA_TYPE_CASES, ids=case_ids(DATA_TYPE_CASES))
def test_data_type_management(case, kind, run_case):
    run_case(case, kind)


# send_agent_message is a shim over the connections namespace too.
@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", CONNECTION_CASES, ids=case_ids(CONNECTION_CASES))
def test_connections(case, kind, run_case):
    run_case(case, kind)
