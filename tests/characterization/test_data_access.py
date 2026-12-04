"""Characterization: the data-access methods (v0 data and v1alpha1 annotations),
on the client and through a group participant."""

import datetime

import pytest

from .conftest import Case, case_ids
from .harness import OTHER_USER_ID, USER_ID, jsonl

START = "2026-06-01T00:00:00Z"
END = "2026-06-02T00:00:00Z"
GROUP = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PARTICIPANT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"

V0 = rf"/data/v0/{USER_ID}/(\w+)"
V0_OTHER = rf"/data/v0/{OTHER_USER_ID}/(\w+)"
V0_POOL = rf"/data/v0/pool/{GROUP}/participant/{PARTICIPANT}/(\w+)"
ROWS = [{"time": "2026-06-01T00:00:00Z", "value": 1}]
NDJSON = jsonl(ROWS)


def participant(api):
    return api.group_participant(GROUP, PARTICIPANT)


CASES = [
    # --- v0, own data, list-of-dict results
    Case(
        "apple_workouts",
        lambda api: api.apple_workouts(START, END),
        [("GET", V0, ROWS)],
    ),
    Case(
        "apple_workouts_other_user",
        lambda api: api.apple_workouts(START, END, fulcra_userid=OTHER_USER_ID),
        [("GET", V0_OTHER, ROWS)],
    ),
    Case(
        "apple_workouts_datetime_args",
        lambda api: api.apple_workouts(
            datetime.datetime(2026, 6, 1, tzinfo=datetime.timezone.utc),
            datetime.datetime(2026, 6, 2, tzinfo=datetime.timezone.utc),
        ),
        [("GET", V0, ROWS)],
    ),
    Case(
        "metric_samples",
        lambda api: api.metric_samples(START, END, "StepCount"),
        [("GET", V0, ROWS)],
    ),
    Case(
        "gmaps_location_updates",
        lambda api: api.gmaps_location_updates(START, END, fulcra_source_id="src-1"),
        [("GET", V0, ROWS)],
    ),
    Case(
        "apple_location_updates",
        lambda api: api.apple_location_updates(START, END),
        [("GET", V0, ROWS)],
    ),
    Case(
        "apple_location_visits",
        lambda api: api.apple_location_visits(START, END),
        [("GET", V0, ROWS)],
    ),
    Case(
        "location_time_series",
        lambda api: api.location_time_series(
            START, END, change_meters=50.5, reverse_geocode=True
        ),
        [("GET", V0, ROWS)],
    ),
    Case(
        "location_at_time",
        lambda api: api.location_at_time(START, include_after=True),
        [("GET", V0, ROWS)],
    ),
    # --- v0 "rows" variants (ndjson)
    Case(
        "metric_time_series_rows",
        lambda api: api.metric_time_series_rows(
            START,
            END,
            "HeartRate",
            sample_rate=0.5,
            replace_nulls=True,
            calculations=["max", "min"],
        ),
        [("GET", V0, NDJSON)],
    ),
    Case(
        "sleep_cycles_rows",
        lambda api: api.sleep_cycles_rows(
            START, END, cycle_gap="2h", stages=[1, 2], gap_stages=[0]
        ),
        [("GET", V0, NDJSON)],
    ),
    Case(
        "sleep_cycles_rows_defaults",
        lambda api: api.sleep_cycles_rows(START, END),
        [("GET", V0, NDJSON)],
    ),
    Case(
        "sleep_stages_rows",
        lambda api: api.sleep_stages_rows(
            START,
            END,
            merge_overlapping=False,
            merge_contiguous=None,
            clip_to_range=False,
        ),
        [("GET", V0, NDJSON)],
    ),
    Case(
        "sleep_agg_rows",
        lambda api: api.sleep_agg_rows(
            START, END, agg_functions=["sum", "mean"], tz="America/New_York"
        ),
        [("GET", V0, NDJSON)],
    ),
    Case(
        "sleep_agg_rows_defaults",
        lambda api: api.sleep_agg_rows(START, END),
        [("GET", V0, NDJSON)],
    ),
    # --- v1alpha1 annotations
    Case(
        "moment_annotations",
        lambda api: api.moment_annotations(START, END, source="src-1"),
        [("GET", "/data/v1alpha1/event/MomentAnnotation", ROWS)],
    ),
    Case(
        "duration_annotations",
        lambda api: api.duration_annotations(START, END),
        [("GET", "/data/v1alpha1/event/DurationAnnotation", ROWS)],
    ),
    Case(
        "boolean_annotations_other_user",
        lambda api: api.boolean_annotations(START, END, fulcra_userid=OTHER_USER_ID),
        [("GET", "/data/v1alpha1/metric/BooleanAnnotation", ROWS)],
    ),
    Case(
        "numeric_annotations",
        lambda api: api.numeric_annotations(START, END, source="src-1"),
        [("GET", "/data/v1alpha1/metric/NumericAnnotation", ROWS)],
    ),
    Case(
        "scale_annotations",
        lambda api: api.scale_annotations(START, END),
        [("GET", "/data/v1alpha1/metric/ScaleAnnotation", ROWS)],
    ),
    # --- the same through a group participant
    Case(
        "participant_metric_samples",
        lambda api: participant(api).metric_samples(START, END, "StepCount"),
        [("GET", V0_POOL, ROWS)],
    ),
    Case(
        "participant_rejects_fulcra_userid",
        lambda api: participant(api).metric_samples(
            START, END, "StepCount", fulcra_userid=OTHER_USER_ID
        ),
    ),
    Case(
        "participant_sleep_agg_rows",
        lambda api: participant(api).sleep_agg_rows(START, END),
        [("GET", V0_POOL, NDJSON)],
    ),
    Case(
        "participant_moment_annotations",
        lambda api: participant(api).moment_annotations(START, END, source="src-1"),
        [("GET", "/data/v1alpha1/event/MomentAnnotation", ROWS)],
    ),
    Case(
        "participant_annotations_reject_fulcra_userid",
        lambda api: participant(api).numeric_annotations(
            START, END, fulcra_userid=OTHER_USER_ID
        ),
    ),
    Case(
        "participant_v1alpha1_api_path",
        lambda api: participant(api).fulcra_v1alpha1_api_path(
            "metric/HeartRate", {"start_time": START}
        ),
        [("GET", "/data/v1alpha1/metric/HeartRate", ROWS)],
    ),
    Case(
        "participant_get_metadata",
        lambda api: participant(api).get_metadata(),
        [
            (
                "GET",
                rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata",
                {"a": 1},
            )
        ],
    ),
    Case(
        "participant_set_metadata",
        lambda api: participant(api).set_metadata({"a": 1}),
        [("PUT", rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata", 204)],
    ),
    Case(
        "participant_update_metadata",
        lambda api: participant(api).update_metadata({"b": 2}),
        [
            (
                "PATCH",
                rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata",
                204,
            )
        ],
    ),
]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", CASES, ids=case_ids(CASES))
def test_data_access(case, kind, run_case):
    # Group participants are reached through FulcraAPI only.
    if kind == "async" and case.name.startswith("participant"):
        pytest.skip("AsyncFulcraAPI has no group participants")
    run_case(case, kind)


# --- DataFrame-returning methods (need the optional pandas extra) ----------


def _arrow() -> bytes:
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    import io

    frame = pd.DataFrame(
        {
            "time": pd.to_datetime(["2026-06-01T00:00:00Z", "2026-06-01T00:01:00Z"]),
            "value": [1.0, 2.0],
        }
    )
    buf = io.BytesIO()
    frame.to_feather(buf)
    return buf.getvalue()


DATAFRAME_CASES = [
    Case(
        "metric_time_series",
        lambda api: api.metric_time_series(
            START, END, "HeartRate", calculations=["mean"]
        ),
        [("GET", V0, lambda _: _arrow())],
    ),
    Case(
        "sleep_cycles",
        lambda api: api.sleep_cycles(START, END),
        [("GET", V0, lambda _: _arrow())],
    ),
    Case(
        "sleep_stages",
        lambda api: api.sleep_stages(START, END, stages=[3]),
        [("GET", V0, lambda _: _arrow())],
    ),
    Case(
        "sleep_agg",
        lambda api: api.sleep_agg(START, END, period="1w", mode="start"),
        [("GET", V0, lambda _: _arrow())],
    ),
    Case(
        "participant_metric_time_series",
        lambda api: participant(api).metric_time_series(START, END, "StepCount"),
        [("GET", V0_POOL, lambda _: _arrow())],
    ),
]


@pytest.mark.parametrize("case", DATAFRAME_CASES, ids=case_ids(DATAFRAME_CASES))
def test_dataframe_access(case, run_case):
    pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    run_case(case)
