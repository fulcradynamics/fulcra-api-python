"""Characterization: the request-level methods on `FulcraAPI`, and the
transport behavior under them (errors, token refresh, retry on 401)."""

import datetime
import inspect
import io

import httpx
import pytest

from fulcra_api.credentials import FulcraCredentials
from fulcra_api.data_type_management import V1_BASE_FIELDS

from .conftest import Case, case_ids
from .harness import OTHER_USER_ID, THIRD_USER_ID, USER_ID, Sequence, jsonl, make_jwt

START = "2026-06-01T00:00:00Z"
END = "2026-06-02T00:00:00Z"
GROUP = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PARTICIPANT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SHARE = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
FILE = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
TYPE_UUID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
UDT = f"Event/{TYPE_UUID}"

REFRESHED_TOKEN = make_jwt(
    {"exp": 4102444800, "fulcradynamics.com/userid": USER_ID, "v": 2}
)
TOKEN_ENDPOINT = (
    "POST",
    "/oauth/token",
    {"access_token": REFRESHED_TOKEN, "expires_in": 3600},
)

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


def catalog_entry(id, api_version="v1", user=USER_ID, type="event"):
    return {
        "id": id,
        "api_version": api_version,
        "fulcra_userid": user,
        "record_spec": {"type": type},
    }


def expire_token(api, server):
    api.fulcra_credentials = FulcraCredentials(
        access_token=make_jwt({"exp": 1000, "fulcradynamics.com/userid": USER_ID}),
        refresh_token="refresh-1",
    )


def with_refresh_token(api, server):
    api.fulcra_credentials.refresh_token = "refresh-1"


def raise_timeout(request):
    raise httpx.ReadTimeout("timed out", request=request)


def raise_connect_error(request):
    raise httpx.ConnectError("refused", request=request)


CASES = [
    # --- transport
    Case(
        "fulcra_api_raw",
        lambda api: api.fulcra_api("/some/path", query={"a": "1", "b": ["x", "y"]}),
        [("GET", "/some/path", b"raw bytes")],
    ),
    Case(
        "fulcra_api_relative_path",
        lambda api: api.fulcra_api("some/path"),
        [("GET", "/some/path", b"ok")],
    ),
    Case(
        "fulcra_api_post_json",
        lambda api: api.fulcra_api("/p", method="POST", data={"k": [1, 2]}),
        [("POST", "/p", b"{}")],
    ),
    Case(
        "fulcra_api_post_jsonl_single_dict",
        lambda api: api.fulcra_api(
            "/p", method="POST", data={"k": 1}, content_type="application/x-jsonl"
        ),
        [("POST", "/p", b"{}")],
    ),
    Case(
        "fulcra_api_return_http_response",
        lambda api: api.fulcra_api("/p", return_http_response=True),
        [("GET", "/p", b"body")],
    ),
    Case(
        "fulcra_api_unauthenticated",
        lambda api: api.fulcra_api("/public", authenticated=False),
        [("GET", "/public", b"ok")],
    ),
    Case(
        "error_500",
        lambda api: api.get_user_info(),
        [("GET", "/user/v1alpha1/info", httpx.Response(500, json={"detail": "boom"}))],
    ),
    Case(
        "error_404",
        lambda api: api.get_group("missing"),
        [("GET", "/user/v1/group/missing", httpx.Response(404, content=b"not found"))],
    ),
    Case(
        "error_timeout",
        lambda api: api.get_user_info(),
        [("GET", "/user/v1alpha1/info", raise_timeout)],
    ),
    Case(
        "error_connect",
        lambda api: api.get_user_info(),
        [("GET", "/user/v1alpha1/info", raise_connect_error)],
    ),
    Case(
        "refresh_before_request_when_expired",
        lambda api: api.get_user_info(),
        [TOKEN_ENDPOINT, ("GET", "/user/v1alpha1/info", {"name": "u"})],
        setup=expire_token,
    ),
    Case(
        "retry_once_after_401_with_refresh_token",
        lambda api: api.get_user_info(),
        [TOKEN_ENDPOINT, ("GET", "/user/v1alpha1/info", Sequence(401, {"name": "u"}))],
        setup=with_refresh_token,
    ),
    Case(
        "401_twice_raises",
        lambda api: api.get_user_info(),
        [TOKEN_ENDPOINT, ("GET", "/user/v1alpha1/info", 401)],
        setup=with_refresh_token,
    ),
    Case(
        "401_without_refresh_token_raises",
        lambda api: api.get_user_info(),
        [("GET", "/user/v1alpha1/info", 401)],
    ),
    Case(
        "refresh_rejected",
        lambda api: api.get_user_info(),
        [
            (
                "POST",
                "/oauth/token",
                httpx.Response(403, json={"error": "invalid_grant"}),
            )
        ],
        setup=expire_token,
    ),
    # --- raw API helpers
    Case(
        "fulcra_v1_records",
        lambda api: api.fulcra_v1_records(
            "HeartRate[3600s] @ 1780000000", fulcra_userid=OTHER_USER_ID
        ),
        [("GET", "/data/v1/records", jsonl([{"value": 1}]))],
    ),
    Case(
        "fulcra_v1alpha1_api_path",
        lambda api: api.fulcra_v1alpha1_api_path(
            "event/MomentAnnotation/x", {"start_time": START}
        ),
        [("GET", "/data/v1alpha1/event/MomentAnnotation/x", b"[]")],
    ),
    Case(
        "fulcra_v1alpha1_api_path_no_params",
        lambda api: api.fulcra_v1alpha1_api_path("event/MomentAnnotation"),
        [("GET", "/data/v1alpha1/event/MomentAnnotation", b"[]")],
    ),
    # --- user
    Case(
        "get_user_info",
        lambda api: api.get_user_info(),
        [("GET", "/user/v1alpha1/info", {"name": "u"})],
    ),
    Case(
        "update_user_preferences",
        lambda api: api.update_user_preferences({"tz": "UTC"}),
        [("POST", "/user/v1alpha1/preferences", {"tz": "UTC"})],
    ),
    Case("get_fulcra_userid", lambda api: api.get_fulcra_userid()),
    # --- calendars
    Case(
        "calendars",
        lambda api: api.calendars(),
        [("GET", rf"/data/v0/{USER_ID}/calendars", [{"id": "c"}])],
    ),
    Case(
        "calendar_events",
        lambda api: api.calendar_events(
            START, END, calendar_ids=["c1", "c2"], fulcra_userid=OTHER_USER_ID
        ),
        [("GET", rf"/data/v0/{OTHER_USER_ID}/calendar_events", [{"id": "e"}])],
    ),
    # --- catalog
    Case(
        "metrics_catalog",
        lambda api: api.metrics_catalog(),
        [("GET", "/data/v0/metrics_catalog", [{"name": "m"}])],
    ),
    Case(
        "v1_catalog",
        lambda api: api.v1_catalog(
            data_type="HeartRate", category="health", fulcra_userid=OTHER_USER_ID
        ),
        [("GET", "/data/v1/catalog", [catalog_entry("HeartRate")])],
    ),
    Case(
        "v1_catalog_no_params",
        lambda api: api.v1_catalog(),
        [("GET", "/data/v1/catalog", [])],
    ),
    Case(
        "v1_catalog_data_type",
        lambda api: api.v1_catalog_data_type(
            "HeartRate", "v1", fulcra_userid=OTHER_USER_ID
        ),
        [("GET", "/data/v1/catalog/HeartRate/v1", catalog_entry("HeartRate"))],
    ),
    Case(
        "v1_catalog_schema",
        lambda api: api.v1_catalog_schema(UDT, "v1"),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA)],
    ),
    Case(
        "annotations_catalog",
        lambda api: api.annotations_catalog(fulcra_userid=OTHER_USER_ID),
        [("GET", "/user/v1alpha1/annotation", [])],
    ),
    # --- resolve_data_type
    Case(
        "resolve_data_type_exact",
        lambda api: api.resolve_data_type(
            "HeartRate", api_version="v1", fulcra_userid=USER_ID
        ),
        [("GET", "/data/v1/catalog/HeartRate/v1", catalog_entry("HeartRate"))],
    ),
    Case(
        "resolve_data_type_filters_api_version",
        lambda api: api.resolve_data_type("HeartRate", api_version="v1"),
        [
            (
                "GET",
                "/data/v1/catalog",
                [catalog_entry("HeartRate"), catalog_entry("HeartRate", "v1alpha1")],
            )
        ],
    ),
    Case(
        "resolve_data_type_prefers_own",
        lambda api: api.resolve_data_type("HeartRate"),
        [
            (
                "GET",
                "/data/v1/catalog",
                [
                    catalog_entry("HeartRate"),
                    catalog_entry("HeartRate", user=OTHER_USER_ID),
                ],
            )
        ],
    ),
    Case(
        "resolve_data_type_ambiguous_users",
        lambda api: api.resolve_data_type("HeartRate"),
        [
            (
                "GET",
                "/data/v1/catalog",
                [
                    catalog_entry("HeartRate", user=THIRD_USER_ID),
                    catalog_entry("HeartRate", user=OTHER_USER_ID),
                ],
            )
        ],
    ),
    Case(
        "resolve_data_type_none",
        lambda api: api.resolve_data_type("Nope"),
        [("GET", "/data/v1/catalog", [])],
    ),
    Case(
        "resolve_data_type_404",
        lambda api: api.resolve_data_type(
            "Nope", api_version="v1", fulcra_userid=USER_ID
        ),
        [("GET", "/data/v1/catalog/Nope/v1", 404)],
    ),
    Case(
        "resolve_data_type_500",
        lambda api: api.resolve_data_type("HeartRate"),
        [("GET", "/data/v1/catalog", 500)],
    ),
    # --- datashares
    Case(
        "create_datashare",
        lambda api: api.create_datashare(
            "Project decisions",
            [UDT],
            allowed_user_ids=[OTHER_USER_ID],
            time_start="2026-01-01T00:00:00Z",
            time_end=datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc),
            allowed_group_ids=[GROUP],
        ),
        [("POST", "/user/v1/datashare", {"datashare": {"datashare_id": SHARE}})],
    ),
    Case(
        "create_datashare_minimal",
        lambda api: api.create_datashare("All", [], share_all_data=True),
        [("POST", "/user/v1/datashare", {"datashare": {"datashare_id": SHARE}})],
    ),
    Case(
        "create_datashare_naive_time",
        lambda api: api.create_datashare("x", [UDT], time_start="2026-01-01T00:00:00"),
    ),
    Case(
        "update_datashare_partial",
        lambda api: api.update_datashare(
            SHARE, datashare_name="Renamed", allowed_group_ids=[], time_end=None
        ),
        [("PUT", rf"/user/v1/datashare/{SHARE}", {"ok": True})],
    ),
    Case(
        "update_datashare_all",
        lambda api: api.update_datashare(
            SHARE,
            datashare_name="n",
            fulcra_data_types=[UDT],
            allowed_user_ids=[OTHER_USER_ID],
            share_all_data=False,
            time_start="2026-01-01T00:00:00+02:00",
            time_end="2026-02-01T00:00:00Z",
            allowed_group_ids=[GROUP],
        ),
        [("PUT", rf"/user/v1/datashare/{SHARE}", {"ok": True})],
    ),
    Case(
        "get_datashares",
        lambda api: api.get_datashares(),
        [("GET", "/user/v1/datashare", [{"datashare_id": SHARE}])],
    ),
    Case(
        "get_datashare",
        lambda api: api.get_datashare(SHARE),
        [("GET", rf"/user/v1/datashare/{SHARE}", {"datashare_id": SHARE})],
    ),
    Case(
        "delete_datashare",
        lambda api: api.delete_datashare(SHARE),
        [("DELETE", rf"/user/v1/datashare/{SHARE}", 204)],
    ),
    Case(
        "get_shared_datasets",
        lambda api: api.get_shared_datasets(),
        [("GET", "/user/v1/dataset", [{"grant_type": "self"}])],
    ),
    Case(
        "delete_dataset_permission",
        lambda api: api.delete_dataset_permission("grant-1"),
        [("DELETE", "/user/v1/dataset/grant-1", 204)],
    ),
    Case(
        "list_shared_data_types",
        lambda api: api.list_shared_data_types(OTHER_USER_ID, START, END),
        [
            (
                "GET",
                rf"/user/v1/shared/{OTHER_USER_ID}/data_types",
                {"all_data_types": False, "fulcra_data_types": [UDT]},
            )
        ],
    ),
    # --- data_updates
    Case(
        "data_updates",
        lambda api: api.data_updates(START, END),
        [("GET", "/data/v1/updates", {"data_types": {}})],
    ),
    Case(
        "data_updates_for_user",
        lambda api: api.data_updates(START, END, fulcra_userid=OTHER_USER_ID),
        [("GET", "/data/v1/updates", {"data_types": {"X": 1}})],
    ),
    Case(
        "data_updates_conflicting_args",
        lambda api: api.data_updates(
            START, END, fulcra_userid=OTHER_USER_ID, include_shared=True
        ),
    ),
    Case(
        "data_updates_negative_max_peers",
        lambda api: api.data_updates(START, END, max_peers=-1),
    ),
    Case(
        "data_updates_include_shared",
        lambda api: api.data_updates(START, END, include_shared=True, max_peers=2),
        [
            (
                "GET",
                "/user/v1/dataset",
                [
                    {"grant_type": "self", "sharing_fulcra_userid": USER_ID},
                    {
                        "grant_type": "user",
                        "sharing_fulcra_userid": OTHER_USER_ID,
                        "sharing_fulcra_user_name": "Other",
                    },
                    {
                        "grant_type": "group",
                        "sharing_fulcra_userid": OTHER_USER_ID,
                        "sharing_fulcra_user_name": "Other",
                    },
                    {
                        "grant_type": "user",
                        "sharing_fulcra_userid": THIRD_USER_ID,
                        "sharing_fulcra_user_name": "Third",
                    },
                    {
                        "grant_type": "user",
                        "sharing_fulcra_userid": "44444444-4444-4444-8444-444444444444",
                    },
                ],
            ),
            (
                "GET",
                "/data/v1/updates",
                lambda r: (
                    httpx.Response(403)
                    if r.url.params.get("fulcra_userid") == THIRD_USER_ID
                    else (
                        {"data_types": {"Steps": 3}}
                        if r.url.params.get("fulcra_userid") == OTHER_USER_ID
                        else {"data_types": {"Mine": 1}, "file_changes": []}
                    )
                ),
            ),
        ],
    ),
    Case(
        "data_updates_include_shared_quiet_peer",
        lambda api: api.data_updates(START, END, include_shared=True),
        [
            (
                "GET",
                "/user/v1/dataset",
                [{"grant_type": "user", "sharing_fulcra_userid": OTHER_USER_ID}],
            ),
            ("GET", "/data/v1/updates", {"data_types": {}, "file_changes": []}),
        ],
    ),
    # --- tags
    Case(
        "tags",
        lambda api: api.tags(),
        [("GET", "/user/v1alpha1/tag", [{"id": "t1", "name": "a"}])],
    ),
    Case(
        "get_tag_by_name",
        lambda api: api.get_tag_by_name("a"),
        [("GET", "/user/v1alpha1/tag/name/a", {"id": "t1", "name": "a"})],
    ),
    Case(
        "get_tag_by_id",
        lambda api: api.get_tag_by_id("t1"),
        [("GET", "/user/v1alpha1/tag/id/t1", {"id": "t1", "name": "a"})],
    ),
    Case(
        "create_tag",
        lambda api: api.create_tag("b"),
        [("POST", "/user/v1alpha1/tag", {"id": "t2", "name": "b"})],
    ),
    Case(
        "create_tags",
        lambda api: api.create_tags(["a", "b"]),
        [
            ("GET", "/user/v1alpha1/tag", [{"id": "t1", "name": "a"}]),
            ("POST", "/user/v1alpha1/tag", {"id": "t2", "name": "b"}),
        ],
    ),
    Case(
        "delete_tag",
        lambda api: api.delete_tag("t1"),
        [("DELETE", "/user/v1alpha1/tag/id/t1", 204)],
    ),
    # --- annotations (v1alpha1 data types)
    Case(
        "create_annotation_moment_with_tags",
        lambda api: api.create_annotation("moment", "Coffee", None, ["a", "b"]),
        [
            ("GET", "/user/v1alpha1/tag", [{"id": "t1", "name": "a"}]),
            ("POST", "/user/v1alpha1/tag", {"id": "t2", "name": "b"}),
            ("POST", "/user/v1alpha1/annotation", {"id": "ann-1"}),
        ],
    ),
    Case(
        "create_annotation_duration",
        lambda api: api.create_annotation(
            "duration", "Nap", "naps", [], metric_kind="sum"
        ),
        [("POST", "/user/v1alpha1/annotation", {"id": "ann-1"})],
    ),
    Case(
        "create_annotation_boolean",
        lambda api: api.create_annotation("boolean", "Ate", "d", [], value=True),
        [("POST", "/user/v1alpha1/annotation", {"id": "ann-1"})],
    ),
    Case(
        "create_annotation_numeric",
        lambda api: api.create_annotation(
            "numeric", "Weight", "d", [], value=1.5, unit="kg", metric_kind="mean"
        ),
        [("POST", "/user/v1alpha1/annotation", {"id": "ann-1"})],
    ),
    Case(
        "create_annotation_scale",
        lambda api: api.create_annotation(
            "scale", "Mood", "d", [], scale_labels=["1", "2", "3", "4", "5"]
        ),
        [("POST", "/user/v1alpha1/annotation", {"id": "ann-1"})],
    ),
    Case(
        "delete_annotation",
        lambda api: api.delete_annotation("ann-1"),
        [("DELETE", "/user/v1alpha1/annotation/ann-1", 204)],
    ),
    Case(
        "restore_annotation",
        lambda api: api.restore_annotation("ann-1"),
        [("POST", "/user/v1alpha1/annotation/ann-1/cancel_deletion", {"id": "ann-1"})],
    ),
    # --- webhooks
    Case(
        "get_webhooks",
        lambda api: api.get_webhooks(),
        [("GET", "/input/v1/webhook", [{"id": "w1"}])],
    ),
    Case(
        "get_webhook_events",
        lambda api: api.get_webhook_events(),
        [("GET", "/input/v1/webhook/events", [{"name": "e"}])],
    ),
    Case(
        "create_webhook_generates_secret",
        lambda api: api.create_webhook({"url": "https://x.example/hook"}),
        [("POST", "/input/v1/webhook", {"id": "w1"})],
    ),
    Case(
        "create_webhook_with_secret",
        lambda api: api.create_webhook(
            {"url": "https://x.example/hook", "secret": "k" * 24}
        ),
        [("POST", "/input/v1/webhook", {"id": "w1"})],
    ),
    Case(
        "create_webhook_short_secret",
        lambda api: api.create_webhook({"url": "u", "secret": "short"}),
    ),
    Case(
        "update_webhook",
        lambda api: api.update_webhook("w1", {"url": "https://y.example"}),
        [("PATCH", "/input/v1/webhook/w1", {"id": "w1"})],
    ),
    Case(
        "update_webhook_bad_secret",
        lambda api: api.update_webhook("w1", {"secret": "x"}),
    ),
    Case(
        "rotate_webhook_secret",
        lambda api: api.rotate_webhook_secret("w1"),
        [("PATCH", "/input/v1/webhook/w1", {"id": "w1"})],
    ),
    Case(
        "delete_webhook",
        lambda api: api.delete_webhook("w1"),
        [("DELETE", "/input/v1/webhook/w1", 204)],
    ),
    # --- data types and records
    Case(
        "create_data_type",
        lambda api: api.create_data_type("Event", {"name": "n", "description": "d"}),
        [("POST", "/input/v1/data_type/Event", {"id": UDT})],
    ),
    Case(
        "update_data_type",
        lambda api: api.update_data_type("Event", TYPE_UUID, {"deprecated": True}),
        [("PUT", rf"/input/v1/data_type/Event/{TYPE_UUID}", {"id": UDT})],
    ),
    Case(
        "record_data_type_batch",
        lambda api: api.record_data_type(UDT, [{"repo": "a"}, {"repo": "b"}], "v1"),
        [("POST", rf"/ingest/v1/record/{UDT}", {"upload_id": "up-1"})],
    ),
    Case(
        "record_data_type_immediate",
        lambda api: api.record_data_type(
            UDT, [{"repo": "a"}], "v1", delivery="immediate"
        ),
        [("POST", rf"/ingest/v1/record/{UDT}", {"upload_id": "up-1"})],
    ),
    Case(
        "record_data_type_immediate_many",
        lambda api: api.record_data_type(UDT, [{}, {}], "v1", delivery="immediate"),
    ),
    Case(
        "record_data_type_bad_delivery",
        lambda api: api.record_data_type(UDT, [{}], "v1", delivery="later"),
    ),
    Case(
        "validate_records",
        lambda api: api.validate_records(
            UDT, [{"repo": "a"}, {"seconds": "x"}, {"repo": "b", "extra": 1}], "v1"
        ),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA)],
    ),
    Case(
        "validate_records_allow_unknown",
        lambda api: api.validate_records(
            UDT, [{"repo": "b", "extra": 1}], "v1", allow_unknown_fields=True
        ),
        [("GET", rf"/data/v1/catalog/{UDT}/v1/schema", SCHEMA)],
    ),
    Case(
        "validate_records_default_api_version",
        lambda api: api.validate_records("MomentAnnotation", [{}]),
        [
            (
                "GET",
                "/data/v1/catalog/MomentAnnotation/v1alpha1/schema",
                {"type": "object"},
            )
        ],
    ),
    # --- files
    Case(
        "list_files",
        lambda api: api.list_files(
            "/team", state="archived", fulcra_userid=OTHER_USER_ID, base_name="a.md"
        ),
        [("GET", "/input/v1/file_upload", {"files": []})],
    ),
    Case(
        "list_files_defaults",
        lambda api: api.list_files(),
        [("GET", "/input/v1/file_upload", {"files": []})],
    ),
    Case(
        "get_file_by_version",
        lambda api: api.get_file_by_version("v1", fulcra_userid=OTHER_USER_ID),
        [("GET", "/input/v1/file_upload/v1", {"id": "v1"})],
    ),
    Case(
        "resolve_filepath",
        lambda api: api.resolve_filepath("/team/a.md"),
        [
            (
                "GET",
                "/input/v1/file_upload",
                {"files": [{"id": FILE, "state": "uploaded", "uploaded_at": "1"}]},
            )
        ],
    ),
    Case(
        "resolve_filepath_missing",
        lambda api: api.resolve_filepath("/team/a.md"),
        [("GET", "/input/v1/file_upload", {"files": []})],
    ),
    Case(
        "resolve_filepath_all_versions",
        lambda api: api.resolve_filepath(
            "/team/a.md",
            all_versions=True,
            include_deleted=True,
            fulcra_userid=OTHER_USER_ID,
        ),
        [
            (
                "GET",
                "/input/v1/file_upload",
                {
                    "files": [
                        {"id": "old", "state": "archived", "uploaded_at": "1"},
                        {"id": "new", "state": "deleted", "uploaded_at": "2"},
                    ]
                },
            )
        ],
    ),
    Case(
        "resolve_filepath_all_versions_latest_deleted",
        lambda api: api.resolve_filepath("/team/a.md", all_versions=True),
        [
            (
                "GET",
                "/input/v1/file_upload",
                {"files": [{"id": "new", "state": "archived", "uploaded_at": "2"}]},
            )
        ],
    ),
    Case(
        "upload_file",
        lambda api: api.upload_file(
            io.BytesIO(b"hi\x00\nbinary"), "text/markdown", 10, "/team/role.md"
        ),
        [
            (
                "POST",
                "/input/v1/file_upload",
                {"url": "https://upload.example/x?sig=1", "id": FILE},
            ),
            ("POST", "/x", 200, "upload.example"),
        ],
    ),
    Case(
        "upload_file_storage_error",
        lambda api: api.upload_file(io.BytesIO(b"x"), "text/plain", 1, "/a.txt"),
        [
            (
                "POST",
                "/input/v1/file_upload",
                {"url": "https://upload.example/x", "id": FILE},
            ),
            ("POST", "/x", 403, "upload.example"),
        ],
    ),
    Case(
        "download_file",
        lambda api: api.download_file(FILE, fulcra_userid=OTHER_USER_ID),
        [("GET", rf"/input/v1/file_upload/{FILE}/download", b"contents")],
    ),
    Case(
        "delete_file",
        lambda api: api.delete_file(FILE),
        [("DELETE", rf"/input/v1/file_upload/{FILE}", 204)],
    ),
    Case(
        "restore_file",
        lambda api: api.restore_file(FILE),
        [("POST", rf"/input/v1/file_upload/{FILE}/restore", {"id": FILE})],
    ),
    # --- groups
    Case(
        "get_groups",
        lambda api: api.get_groups(),
        [("GET", "/user/v1/group", [{"title": "g"}])],
    ),
    Case(
        "get_groups_subscribed",
        lambda api: api.get_groups(subscribed_only=True),
        [("GET", "/user/v1/group", [])],
    ),
    Case(
        "get_group",
        lambda api: api.get_group(GROUP),
        [("GET", rf"/user/v1/group/{GROUP}", {"title": "g"})],
    ),
    Case(
        "create_group",
        lambda api: api.create_group(
            "Step Challenge",
            "Fulcra",
            "desc",
            fulcra_data_types=["StepCount"],
            group_url="https://x.example",
            time_start="2026-07-01T00:00:00Z",
            time_end="2026-08-01T00:00:00-07:00",
            detail_markdown="d",
            agreement_markdown="a",
            withdraw_markdown="w",
            header_image_url="h",
            preview_image_url="p",
            friendly_id="f",
        ),
        [("POST", "/user/v1/group", {"group": {"group_id": GROUP}})],
    ),
    Case(
        "create_group_minimal",
        lambda api: api.create_group("Audience", "Me", "desc"),
        [("POST", "/user/v1/group", {"group": {"group_id": GROUP}})],
    ),
    Case(
        "update_group",
        lambda api: api.update_group(GROUP, description="new", preview_image_url=None),
        [("PUT", rf"/user/v1/group/{GROUP}", {"group_id": GROUP})],
    ),
    Case(
        "delete_group",
        lambda api: api.delete_group(GROUP),
        [("DELETE", rf"/user/v1/group/{GROUP}", 204)],
    ),
    Case(
        "join_group",
        lambda api: api.join_group(GROUP),
        [
            (
                "POST",
                rf"/user/v1/group/{GROUP}/membership",
                {"participant_id": PARTICIPANT},
            )
        ],
    ),
    Case(
        "leave_group",
        lambda api: api.leave_group(GROUP),
        [("DELETE", rf"/user/v1/group/{GROUP}/membership", 204)],
    ),
    Case(
        "get_group_participants",
        lambda api: api.get_group_participants(GROUP),
        [("GET", rf"/user/v1/group/{GROUP}/participants", [PARTICIPANT])],
    ),
    Case(
        "get_group_jwks",
        lambda api: api.get_group_jwks(),
        [("GET", "/user/v1/group/.well-known/jwks.json", {"keys": []})],
    ),
    Case(
        "get_group_participant_metadata",
        lambda api: api.get_group_participant_metadata(GROUP, PARTICIPANT),
        [
            (
                "GET",
                rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata",
                {"score": 1},
            )
        ],
    ),
    Case(
        "set_group_participant_metadata",
        lambda api: api.set_group_participant_metadata(
            GROUP, PARTICIPANT, {"score": 2}
        ),
        [
            (
                "PUT",
                rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata",
                204,
            )
        ],
    ),
    Case(
        "update_group_participant_metadata",
        lambda api: api.update_group_participant_metadata(
            GROUP, PARTICIPANT, {"level": "gold"}
        ),
        [
            (
                "PATCH",
                rf"/user/v1/group/{GROUP}/participants/{PARTICIPANT}/metadata",
                204,
            )
        ],
    ),
]


@pytest.mark.parametrize("case", CASES, ids=case_ids(CASES))
def test_client_methods(case, run_case):
    run_case(case)


# --- the transport, on both clients ----------------------------------------
#
# Every API method will run on FulcraAPI and AsyncFulcraAPI from the same
# steps, so both must send the same requests and give the same results. For
# now only fulcra_api() is on both; methods join as they're converted.

BOTH_CLIENT_CASES = [
    Case(
        "transport_get",
        lambda api: api.fulcra_api("/some/path", query={"a": "1", "b": ["x", "y"]}),
        [("GET", "/some/path", b"raw bytes")],
    ),
    Case(
        "transport_post_jsonl",
        lambda api: api.fulcra_api(
            "/p",
            method="POST",
            data=[{"k": 1}, {"k": 2}],
            content_type="application/x-jsonl",
        ),
        [("POST", "/p", b"{}")],
    ),
    Case(
        "transport_return_http_response",
        lambda api: api.fulcra_api("/p", return_http_response=True),
        [("GET", "/p", b"body")],
    ),
    Case(
        "transport_unauthenticated",
        lambda api: api.fulcra_api("/public", authenticated=False),
        [("GET", "/public", b"ok")],
    ),
    Case(
        "transport_error_500",
        lambda api: api.fulcra_api("/p"),
        [("GET", "/p", httpx.Response(500, json={"detail": "boom"}))],
    ),
    Case(
        "transport_error_timeout",
        lambda api: api.fulcra_api("/p"),
        [("GET", "/p", raise_timeout)],
    ),
    Case(
        "transport_error_connect",
        lambda api: api.fulcra_api("/p"),
        [("GET", "/p", raise_connect_error)],
    ),
    Case(
        "transport_refresh_before_request",
        lambda api: api.fulcra_api("/p"),
        [TOKEN_ENDPOINT, ("GET", "/p", b"ok")],
        setup=expire_token,
    ),
    Case(
        "transport_retry_once_after_401",
        lambda api: api.fulcra_api("/p"),
        [TOKEN_ENDPOINT, ("GET", "/p", Sequence(401, b"ok"))],
        setup=with_refresh_token,
    ),
    Case(
        "transport_401_twice",
        lambda api: api.fulcra_api("/p"),
        [TOKEN_ENDPOINT, ("GET", "/p", 401)],
        setup=with_refresh_token,
    ),
    Case(
        "transport_refresh_retries_then_succeeds",
        lambda api: api.fulcra_api("/p"),
        [
            (
                "POST",
                "/oauth/token",
                Sequence(503, httpx.Response(500), TOKEN_ENDPOINT[2]),
            ),
            ("GET", "/p", b"ok"),
        ],
        setup=expire_token,
    ),
    Case(
        "transport_refresh_unavailable",
        lambda api: api.fulcra_api("/p"),
        [("POST", "/oauth/token", 503)],
        setup=expire_token,
    ),
    Case(
        "transport_refresh_rejected",
        lambda api: api.fulcra_api("/p"),
        [
            (
                "POST",
                "/oauth/token",
                httpx.Response(403, json={"error": "invalid_grant"}),
            )
        ],
        setup=expire_token,
    ),
    Case(
        "transport_expired_without_refresh_token",
        lambda api: api.fulcra_api("/p"),
        setup=lambda api, server: setattr(
            api,
            "fulcra_credentials",
            FulcraCredentials(access_token=make_jwt({"exp": 1000})),
        ),
    ),
    # --- user profiles
    Case(
        "update_profile_set_handle",
        lambda api: api.user.update_profile(handle="alice"),
        [("POST", "/user/v1/profile", {"fulcra_userid": USER_ID, "handle": "alice"})],
    ),
    Case(
        "update_profile_clear_handle",
        lambda api: api.user.update_profile(handle=None),
        [("POST", "/user/v1/profile", {"fulcra_userid": USER_ID, "handle": None})],
    ),
    Case(
        "lookup_users_by_id",
        lambda api: api.user.lookup(fulcra_userids=[OTHER_USER_ID]),
        [
            (
                "POST",
                "/user/v1/lookup",
                [{"fulcra_userid": OTHER_USER_ID, "handle": None}],
            )
        ],
    ),
    Case(
        "lookup_users_by_handle",
        lambda api: api.user.lookup(handles=["alice", "nobody"]),
        [
            (
                "POST",
                "/user/v1/lookup",
                [{"fulcra_userid": OTHER_USER_ID, "handle": "alice"}],
            )
        ],
    ),
    Case(
        "lookup_users_by_handle_as_written",
        lambda api: api.user.lookup(handles=["@Alice", " bob "]),
        [
            (
                "POST",
                "/user/v1/lookup",
                [{"fulcra_userid": OTHER_USER_ID, "handle": "alice"}],
            )
        ],
    ),
    Case(
        "lookup_users_by_id_and_handle",
        lambda api: api.user.lookup(fulcra_userids=[USER_ID], handles=["alice"]),
        [
            (
                "POST",
                "/user/v1/lookup",
                [
                    {"fulcra_userid": USER_ID, "handle": None},
                    {"fulcra_userid": OTHER_USER_ID, "handle": "alice"},
                ],
            )
        ],
    ),
    Case(
        "resolve_user_ids_mixed",
        lambda api: api.user.resolve_ids(
            [THIRD_USER_ID, "@Alice", "alice", OTHER_USER_ID, USER_ID]
        ),
        [
            (
                "POST",
                "/user/v1/lookup",
                [{"fulcra_userid": OTHER_USER_ID, "handle": "alice"}],
            )
        ],
    ),
    Case(
        "resolve_user_ids_without_handles_makes_no_request",
        lambda api: api.user.resolve_ids([OTHER_USER_ID, USER_ID, OTHER_USER_ID]),
    ),
    Case(
        "resolve_user_ids_unknown_handles",
        lambda api: api.user.resolve_ids(["nobody", "alice", "@Noone"]),
        [
            (
                "POST",
                "/user/v1/lookup",
                [{"fulcra_userid": OTHER_USER_ID, "handle": "alice"}],
            )
        ],
    ),
    Case(
        "resolve_user_ids_empty_handle_makes_no_request",
        lambda api: api.user.resolve_ids(["alice", "@"]),
    ),
]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", BOTH_CLIENT_CASES, ids=case_ids(BOTH_CLIENT_CASES))
def test_on_both_clients(case, kind, run_case):
    run_case(case, kind)


# --- namespaces: the methods above, called through the namespaces that now
# implement them (or, for those both clients now have, as they are), on both
# clients. Each runs its flat method's case (routes,
# setup and golden file), so the two must behave the same.

_CASES_BY_NAME = {case.name: case for case in CASES}


def through(name, call):
    """`name`'s case, made through `call` instead."""
    case = _CASES_BY_NAME[name]
    return Case(name, call, case.routes, case.setup)


NAMESPACE_CASES = [
    # user
    through("get_user_info", lambda api: api.user.info()),
    through(
        "update_user_preferences",
        lambda api: api.user.update_preferences({"tz": "UTC"}),
    ),
    # catalog
    through("metrics_catalog", lambda api: api.catalog.metrics()),
    through(
        "v1_catalog",
        lambda api: api.catalog.list(
            data_type="HeartRate", category="health", fulcra_userid=OTHER_USER_ID
        ),
    ),
    through("v1_catalog_no_params", lambda api: api.catalog.list()),
    through(
        "v1_catalog_data_type",
        lambda api: api.catalog.get("HeartRate", "v1", fulcra_userid=OTHER_USER_ID),
    ),
    through("v1_catalog_schema", lambda api: api.catalog.schema(UDT, "v1")),
    through(
        "annotations_catalog",
        lambda api: api.catalog.annotations(fulcra_userid=OTHER_USER_ID),
    ),
    through(
        "resolve_data_type_exact",
        lambda api: api.catalog.resolve(
            "HeartRate", api_version="v1", fulcra_userid=USER_ID
        ),
    ),
    through(
        "resolve_data_type_filters_api_version",
        lambda api: api.catalog.resolve("HeartRate", api_version="v1"),
    ),
    through(
        "resolve_data_type_prefers_own", lambda api: api.catalog.resolve("HeartRate")
    ),
    through(
        "resolve_data_type_ambiguous_users",
        lambda api: api.catalog.resolve("HeartRate"),
    ),
    through("resolve_data_type_none", lambda api: api.catalog.resolve("Nope")),
    through(
        "resolve_data_type_404",
        lambda api: api.catalog.resolve(
            "Nope", api_version="v1", fulcra_userid=USER_ID
        ),
    ),
    through("resolve_data_type_500", lambda api: api.catalog.resolve("HeartRate")),
    # tags
    through("tags", lambda api: api.tags.list()),
    through("tags", lambda api: api.tags()),
    through("get_tag_by_name", lambda api: api.tags.get_by_name("a")),
    through("get_tag_by_id", lambda api: api.tags.get_by_id("t1")),
    through("create_tag", lambda api: api.tags.create("b")),
    through("create_tags", lambda api: api.tags.create_many(["a", "b"])),
    through("delete_tag", lambda api: api.tags.delete("t1")),
    # webhooks
    through("get_webhooks", lambda api: api.webhooks.list()),
    through("get_webhook_events", lambda api: api.webhooks.events()),
    through(
        "create_webhook_generates_secret",
        lambda api: api.webhooks.create({"url": "https://x.example/hook"}),
    ),
    through(
        "create_webhook_with_secret",
        lambda api: api.webhooks.create(
            {"url": "https://x.example/hook", "secret": "k" * 24}
        ),
    ),
    through(
        "create_webhook_short_secret",
        lambda api: api.webhooks.create({"url": "u", "secret": "short"}),
    ),
    through(
        "update_webhook",
        lambda api: api.webhooks.update("w1", {"url": "https://y.example"}),
    ),
    through(
        "update_webhook_bad_secret",
        lambda api: api.webhooks.update("w1", {"secret": "x"}),
    ),
    through("rotate_webhook_secret", lambda api: api.webhooks.rotate_secret("w1")),
    through("delete_webhook", lambda api: api.webhooks.delete("w1")),
    # shares
    through(
        "create_datashare",
        lambda api: api.shares.create(
            "Project decisions",
            [UDT],
            allowed_user_ids=[OTHER_USER_ID],
            time_start="2026-01-01T00:00:00Z",
            time_end=datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc),
            allowed_group_ids=[GROUP],
        ),
    ),
    through(
        "create_datashare_minimal",
        lambda api: api.shares.create("All", [], share_all_data=True),
    ),
    through(
        "create_datashare_naive_time",
        lambda api: api.shares.create("x", [UDT], time_start="2026-01-01T00:00:00"),
    ),
    through(
        "update_datashare_partial",
        lambda api: api.shares.update(
            SHARE, datashare_name="Renamed", allowed_group_ids=[], time_end=None
        ),
    ),
    through(
        "update_datashare_all",
        lambda api: api.shares.update(
            SHARE,
            datashare_name="n",
            fulcra_data_types=[UDT],
            allowed_user_ids=[OTHER_USER_ID],
            share_all_data=False,
            time_start="2026-01-01T00:00:00+02:00",
            time_end="2026-02-01T00:00:00Z",
            allowed_group_ids=[GROUP],
        ),
    ),
    through("get_datashares", lambda api: api.shares.list_outgoing()),
    through("get_datashare", lambda api: api.shares.get(SHARE)),
    through("delete_datashare", lambda api: api.shares.delete(SHARE)),
    through("get_shared_datasets", lambda api: api.shares.list_incoming()),
    through("delete_dataset_permission", lambda api: api.shares.leave("grant-1")),
    through(
        "list_shared_data_types",
        lambda api: api.shares.shared_data_types(OTHER_USER_ID, START, END),
    ),
    # data types
    through(
        "update_data_type",
        lambda api: api.data_types.update("Event", TYPE_UUID, {"deprecated": True}),
    ),
    through(
        "create_annotation_moment_with_tags",
        lambda api: api.data_types.create_annotation(
            "moment", "Coffee", None, ["a", "b"]
        ),
    ),
    through(
        "create_annotation_duration",
        lambda api: api.data_types.create_annotation(
            "duration", "Nap", "naps", [], metric_kind="sum"
        ),
    ),
    through(
        "create_annotation_boolean",
        lambda api: api.data_types.create_annotation(
            "boolean", "Ate", "d", [], value=True
        ),
    ),
    through(
        "create_annotation_numeric",
        lambda api: api.data_types.create_annotation(
            "numeric", "Weight", "d", [], value=1.5, unit="kg", metric_kind="mean"
        ),
    ),
    through(
        "create_annotation_scale",
        lambda api: api.data_types.create_annotation(
            "scale", "Mood", "d", [], scale_labels=["1", "2", "3", "4", "5"]
        ),
    ),
    through("delete_annotation", lambda api: api.data_types.delete_annotation("ann-1")),
    through(
        "restore_annotation", lambda api: api.data_types.restore_annotation("ann-1")
    ),
    # files
    through(
        "list_files",
        lambda api: api.files.list(
            "/team", state="archived", fulcra_userid=OTHER_USER_ID, base_name="a.md"
        ),
    ),
    through("list_files_defaults", lambda api: api.files.list()),
    through(
        "get_file_by_version",
        lambda api: api.files.get_version("v1", fulcra_userid=OTHER_USER_ID),
    ),
    through("resolve_filepath", lambda api: api.files.resolve("/team/a.md")),
    through("resolve_filepath_missing", lambda api: api.files.resolve("/team/a.md")),
    through(
        "resolve_filepath_all_versions",
        lambda api: api.files.resolve(
            "/team/a.md",
            all_versions=True,
            include_deleted=True,
            fulcra_userid=OTHER_USER_ID,
        ),
    ),
    through(
        "resolve_filepath_all_versions_latest_deleted",
        lambda api: api.files.resolve("/team/a.md", all_versions=True),
    ),
    through(
        "upload_file",
        lambda api: api.files.upload(
            io.BytesIO(b"hi\x00\nbinary"), "text/markdown", 10, "/team/role.md"
        ),
    ),
    through(
        "upload_file_storage_error",
        lambda api: api.files.upload(io.BytesIO(b"x"), "text/plain", 1, "/a.txt"),
    ),
    through(
        "download_file",
        lambda api: api.files.download(FILE, fulcra_userid=OTHER_USER_ID),
    ),
    through("delete_file", lambda api: api.files.delete(FILE)),
    through("restore_file", lambda api: api.files.restore(FILE)),
    # groups
    through("get_groups", lambda api: api.groups.list()),
    through("get_groups_subscribed", lambda api: api.groups.list(subscribed_only=True)),
    through("get_group", lambda api: api.groups.get(GROUP)),
    through(
        "create_group",
        lambda api: api.groups.create(
            "Step Challenge",
            "Fulcra",
            "desc",
            fulcra_data_types=["StepCount"],
            group_url="https://x.example",
            time_start="2026-07-01T00:00:00Z",
            time_end="2026-08-01T00:00:00-07:00",
            detail_markdown="d",
            agreement_markdown="a",
            withdraw_markdown="w",
            header_image_url="h",
            preview_image_url="p",
            friendly_id="f",
        ),
    ),
    through(
        "create_group_minimal", lambda api: api.groups.create("Audience", "Me", "desc")
    ),
    through(
        "update_group",
        lambda api: api.groups.update(GROUP, description="new", preview_image_url=None),
    ),
    through("delete_group", lambda api: api.groups.delete(GROUP)),
    through("join_group", lambda api: api.groups.join(GROUP)),
    through("leave_group", lambda api: api.groups.leave(GROUP)),
    through("get_group_participants", lambda api: api.groups.participants(GROUP)),
    through("get_group_jwks", lambda api: api.groups.jwks()),
    through(
        "get_group_participant_metadata",
        lambda api: api.groups.get_metadata(GROUP, PARTICIPANT),
    ),
    through(
        "set_group_participant_metadata",
        lambda api: api.groups.set_metadata(GROUP, PARTICIPANT, {"score": 2}),
    ),
    through(
        "update_group_participant_metadata",
        lambda api: api.groups.update_metadata(GROUP, PARTICIPANT, {"level": "gold"}),
    ),
    # calendars and data_updates: methods of both clients, so their cases run
    # as they are
    _CASES_BY_NAME["calendars"],
    _CASES_BY_NAME["calendar_events"],
    *(
        _CASES_BY_NAME[name]
        for name in _CASES_BY_NAME
        if name.startswith("data_updates")
    ),
]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", NAMESPACE_CASES, ids=case_ids(NAMESPACE_CASES))
def test_namespaces(case, kind, run_case):
    run_case(case, kind)


# --- logging in: the device flow (polling, with its waits) and the
# authorization-code exchange.

DEVICE_CODE_ENDPOINT = (
    "POST",
    "/oauth/device/code",
    {
        "device_code": "device-1",
        "verification_uri_complete": "https://fulcra.us.auth0.com/activate?user_code=ABCD-EFGH",
        "user_code": "ABCD-EFGH",
        "expires_in": 900,
        "interval": 5,
    },
)
LOGIN_TOKEN = {
    "access_token": REFRESHED_TOKEN,
    "expires_in": 3600,
    "refresh_token": "refresh-2",
}


def logged_out(api, server):
    api.fulcra_credentials = None


def and_credentials(result):
    """A login's result, then the credentials it left the client with: as a
    coroutine when the login is one."""

    def credentials(api):
        creds = api.fulcra_credentials
        return None if creds is None else [creds.access_token, creds.refresh_token]

    def call(api):
        if inspect.isawaitable(outcome := result(api)):

            async def finish():
                await outcome
                return credentials(api)

            return finish()
        return credentials(api)

    return call


def pending(error):
    return httpx.Response(403, json={"error": error, "error_description": error})


AUTH_CASES = [
    Case(
        "authorize_device_flow",
        and_credentials(lambda api: api.authorize()),
        [
            DEVICE_CODE_ENDPOINT,
            (
                "POST",
                "/oauth/token",
                Sequence(pending("authorization_pending"), 429, LOGIN_TOKEN),
            ),
        ],
        setup=logged_out,
    ),
    Case(
        "authorize_device_flow_denied",
        lambda api: api.authorize(),
        [DEVICE_CODE_ENDPOINT, ("POST", "/oauth/token", pending("access_denied"))],
        setup=logged_out,
    ),
    Case(
        "authorize_still_valid",
        and_credentials(lambda api: api.authorize()),
        [],
    ),
    Case(
        "authorize_with_authorization_code",
        and_credentials(
            lambda api: api.authorize_with_authorization_code(
                "code-1", "https://example.com/callback"
            )
        ),
        [("POST", "/oauth/token", LOGIN_TOKEN)],
        setup=logged_out,
    ),
    Case(
        "authorize_with_authorization_code_rejected",
        lambda api: api.authorize_with_authorization_code(
            "code-1", "https://example.com/callback"
        ),
        [
            (
                "POST",
                "/oauth/token",
                httpx.Response(403, json={"error": "invalid_grant"}),
            )
        ],
        setup=logged_out,
    ),
]


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("case", AUTH_CASES, ids=case_ids(AUTH_CASES))
def test_logging_in(case, kind, run_case):
    run_case(case, kind)
