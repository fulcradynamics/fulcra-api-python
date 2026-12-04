import datetime
import urllib.request
from typing import List

import pytest

from fulcra_api.core import FulcraGroupParticipant
from fulcra_api.exceptions import FulcraAPIError

from .conftest import offline_client

#
# Offline tests (no authorization required)
#


def test_group_participant_paths():
    client = offline_client()
    participant = client.group_participant("gid-123", "pid-456")
    assert isinstance(participant, FulcraGroupParticipant)
    # The data API's routes and query params still spell a group "pool"; that
    # is a wire-level name only.
    assert (
        participant._v0_data_path("metric_samples")
        == "/data/v0/pool/gid-123/participant/pid-456/metric_samples"
    )
    with pytest.raises(ValueError):
        participant._v0_data_path("metric_samples", "some-user")
    assert (
        client._v0_data_path("sleep_agg", "user-789") == "/data/v0/user-789/sleep_agg"
    )


def test_group_participant_method_surface():
    participant = offline_client().group_participant("gid", "pid")
    for name in [
        "metric_time_series",
        "metric_samples",
        "apple_workouts",
        "location_at_time",
        "location_time_series",
        "gmaps_location_updates",
        "apple_location_updates",
        "apple_location_visits",
        "sleep_stages",
        "sleep_cycles",
        "sleep_agg",
        "moment_annotations",
        "duration_annotations",
        "boolean_annotations",
        "numeric_annotations",
        "scale_annotations",
        "get_metadata",
        "set_metadata",
        "update_metadata",
    ]:
        assert callable(getattr(participant, name))
    # Operations without group data routes must not exist on the accessor
    for name in [
        "calendars",
        "calendar_events",
        "annotations_catalog",
        "create_group",
        "authorize",
    ]:
        assert not hasattr(participant, name)


def test_group_participant_v1_params():
    client = offline_client()
    participant = client.group_participant("gid-123", "pid-456")

    captured = {}

    def fake_fulcra_api(url_path, method="GET", query=None, **kwargs):
        captured["path"] = url_path
        captured["query"] = query
        return b"[]"

    client.fulcra_api = fake_fulcra_api

    participant.moment_annotations("2026-07-01", "2026-07-02")
    assert captured["path"] == "/data/v1alpha1/event/MomentAnnotation"
    assert captured["query"]["pool_id"] == "gid-123"
    assert captured["query"]["participant_id"] == "pid-456"

    participant.fulcra_v1alpha1_api_path(
        "metric/NumericAnnotation", {"start_time": "a", "end_time": "b"}
    )
    assert captured["path"] == "/data/v1alpha1/metric/NumericAnnotation"
    assert captured["query"]["pool_id"] == "gid-123"

    with pytest.raises(ValueError):
        participant.moment_annotations(
            "2026-07-01", "2026-07-02", fulcra_userid="someone-else"
        )


def test_empty_body_is_sent(monkeypatch):
    """Regression test: data={} must send an empty JSON body, not no body."""
    client = offline_client()
    captured = {}

    def fake_urlopen(req):
        captured["data"] = req.data
        captured["content_type"] = req.headers.get("Content-type")

        class Resp:
            def read(self):
                return b"{}"

        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    client.set_group_participant_metadata("gid", "pid", {})
    assert captured["data"] == b"{}"
    assert captured["content_type"] == "application/json"

    client.fulcra_api("/user/v1/group")
    assert captured["data"] is None
    assert captured["content_type"] is None


def test_create_group_is_always_private():
    """Groups created through this library are never publicly listed."""
    import inspect

    from fulcra_api.cli.groups import create

    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {}}'

    client.fulcra_api = fake_fulcra_api

    client.create_group(
        title="t",
        responsible_entity="r",
        description="d",
        fulcra_data_types=["StepCount"],
        group_url="https://example.com/",
    )
    assert captured["data"]["is_public"] is False

    # Neither the API nor the CLI may expose a way to ask for a public group.
    assert "is_public" not in inspect.signature(client.create_group).parameters
    cli_option_names = {
        opt for param in create.params for opt in getattr(param, "opts", [])
    }
    assert "--public" not in cli_option_names


def test_create_group_without_data_types():
    """
    A group need not collect anything, but the key still has to be sent -- the
    server requires it to be present, and rejects the request without it.
    """
    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {}}'

    client.fulcra_api = fake_fulcra_api

    client.create_group(
        title="t",
        responsible_entity="r",
        description="d",
        group_url="https://example.com/",
    )
    assert captured["data"]["fulcra_data_types"] == []


def test_create_group_without_a_url():
    """
    A group need not have a webapp behind it.  The server made group_url
    optional, so the client must neither require it nor omit the key.
    """
    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {}}'

    client.fulcra_api = fake_fulcra_api

    client.create_group(title="t", responsible_entity="r", description="d")
    assert captured["data"]["group_url"] is None


def test_cli_group_create_without_a_url():
    """`--url` is optional at the CLI too, and sends no URL when omitted."""
    from click.testing import CliRunner

    from fulcra_api.cli.groups import create

    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {"id": "gid"}}'

    client.fulcra_api = fake_fulcra_api

    result = CliRunner().invoke(
        create,
        [
            "--title", "t",
            "--responsible-entity", "r",
            "--description", "d",
        ],
        obj=client,
    )
    assert result.exit_code == 0, result.output
    assert captured["data"]["group_url"] is None


def test_create_group_rejects_positional_arguments():
    """
    Everything after the description is keyword-only, so an old positional call
    fails loudly instead of quietly binding an argument to the wrong parameter.
    """
    client = offline_client()
    client.fulcra_api = lambda *a, **k: pytest.fail("request should not be made")

    with pytest.raises(TypeError):
        client.create_group("t", "r", "d", ["StepCount"], "https://example.com/")


def test_cli_group_create_without_data_types_skips_the_catalog():
    """
    With nothing to validate, creating a group must not depend on the catalog
    being reachable.
    """
    from click.testing import CliRunner

    from fulcra_api.cli.groups import create

    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {"id": "gid"}}'

    client.fulcra_api = fake_fulcra_api
    client.v1_catalog = lambda *a, **k: pytest.fail("catalog should not be fetched")

    result = CliRunner().invoke(
        create,
        [
            "--title", "t",
            "--responsible-entity", "r",
            "--description", "d",
            "--url", "https://example.com/",
        ],
        obj=client,
    )
    assert result.exit_code == 0, result.output
    assert captured["data"]["fulcra_data_types"] == []


@pytest.mark.parametrize("parameter_name", ["time_start", "time_end"])
def test_create_group_requires_timezone(parameter_name):
    """Group access boundaries must carry an explicit timezone offset."""
    client = offline_client()

    def unexpected_request(*args, **kwargs):
        raise AssertionError("create_group sent a request with a naive datetime")

    client.fulcra_api = unexpected_request
    kwargs = {
        "title": "t",
        "responsible_entity": "r",
        "description": "d",
        "fulcra_data_types": ["StepCount"],
        "group_url": "https://example.com/",
    }

    # A naive ISO string is the same mistake as a naive datetime, and must not
    # slip past just because it arrived as text.
    for naive in (datetime.datetime(2026, 7, 1), "2026-07-01T00:00:00"):
        with pytest.raises(
            ValueError, match=f"{parameter_name} must include a timezone offset"
        ):
            client.create_group(**kwargs, **{parameter_name: naive})


def test_create_group_accepts_timezone_aware_boundaries():
    client = offline_client()
    captured = {}

    def fake_fulcra_api(url_path, method="GET", data=None, **kwargs):
        captured["data"] = data
        return b'{"group": {}}'

    client.fulcra_api = fake_fulcra_api
    offset = datetime.timezone(datetime.timedelta(hours=-7))
    client.create_group(
        title="t",
        responsible_entity="r",
        description="d",
        fulcra_data_types=["StepCount"],
        group_url="https://example.com/",
        time_start=datetime.datetime(2026, 7, 1, tzinfo=offset),
        time_end=datetime.datetime(2026, 7, 2, tzinfo=offset),
    )

    assert captured["data"]["time_start"] == "2026-07-01T00:00:00-07:00"
    assert captured["data"]["time_end"] == "2026-07-02T00:00:00-07:00"

    # ISO strings are accepted too, as everywhere else in the API
    client.create_group(
        title="t",
        responsible_entity="r",
        description="d",
        fulcra_data_types=["StepCount"],
        group_url="https://example.com/",
        time_start="2026-07-01T00:00:00Z",
        time_end="2026-07-02T00:00:00-07:00",
    )

    assert captured["data"]["time_start"] == "2026-07-01T00:00:00+00:00"
    assert captured["data"]["time_end"] == "2026-07-02T00:00:00-07:00"

    with pytest.raises(ValueError, match="must be a valid ISO 8601 timestamp"):
        client.create_group(
            title="t",
            responsible_entity="r",
            description="d",
            group_url="https://example.com/",
            time_start="not-a-time",
        )


def test_parse_iso_time_requires_timezone():
    """Access-boundary timestamps must carry an explicit timezone offset."""
    import click

    from fulcra_api.cli.utils import parse_iso_time

    dt = parse_iso_time("2026-07-01T00:00:00-07:00", "start time")
    assert dt.utcoffset() is not None

    with pytest.raises(click.ClickException, match="timezone offset"):
        parse_iso_time("2026-07-01T00:00:00", "start time")

    with pytest.raises(click.ClickException, match="Invalid start time"):
        parse_iso_time("not-a-time", "start time")


#
# Live integration tests
#


def test_group_lifecycle(fulcra_client):
    group = fulcra_client.create_group(
        title="fulcra-api-python integration test",
        responsible_entity="Fulcra Dynamics",
        description="Temporary group created by the test suite; safe to delete.",
        fulcra_data_types=["StepCount"],
        group_url="https://fulcradynamics.com/",
    )
    group_id = group["id"]
    assert group["is_public"] is False  # groups created via the API are private

    try:
        fetched = fulcra_client.get_group(group_id)
        assert fetched["title"] == "fulcra-api-python integration test"

        updated = fulcra_client.update_group(
            group_id, description="Updated by the test suite."
        )
        assert updated["description"] == "Updated by the test suite."
        assert updated["title"] == "fulcra-api-python integration test"

        updated = fulcra_client.update_group(
            group_id, header_image_url="https://fulcradynamics.com/header.png"
        )
        assert updated["header_image_url"] == "https://fulcradynamics.com/header.png"
        # Fields that are not passed stay untouched; an explicit None clears.
        updated = fulcra_client.update_group(group_id, header_image_url=None)
        assert updated["header_image_url"] is None
        assert updated["description"] == "Updated by the test suite."

        # The owner joins their own group, acting as a participant.
        membership = fulcra_client.join_group(group_id)
        participant_id = membership["participant_id"]

        joined = fulcra_client.get_groups(subscribed_only=True)
        ours = next(g for g in joined if g["id"] == group_id)
        assert ours["participant_id"] == participant_id

        participant_ids = fulcra_client.get_group_participants(group_id)
        assert participant_id in participant_ids

        # Participant metadata round trip, including clearing it (regression
        # test for empty-body requests).
        participant = fulcra_client.group_participant(group_id, participant_id)
        participant.set_metadata({"nickname": "tester"})
        assert participant.get_metadata() == {"nickname": "tester"}
        participant.update_metadata({"score": 42})
        assert participant.get_metadata() == {"nickname": "tester", "score": 42}
        participant.set_metadata({})
        assert participant.get_metadata() == {}

        # Data access through the accessor; the participant's data is the
        # owner's own since the owner joined the group.
        samples = participant.metric_samples(
            start_time="2024-01-24 00:00:00-08:00",
            end_time="2024-01-25 00:00:00-08:00",
            metric="StepCount",
        )
        assert isinstance(samples, List)
        df = participant.metric_time_series(
            start_time="2024-01-24 00:00:00-08:00",
            end_time="2024-01-25 00:00:00-08:00",
            sample_rate=60,
            metric="StepCount",
        )
        assert df.shape == (1440, 1)

        # Metrics outside the group's shared data types must be denied.
        with pytest.raises(FulcraAPIError):
            participant.metric_samples(
                start_time="2024-01-24 00:00:00-08:00",
                end_time="2024-01-25 00:00:00-08:00",
                metric="HeartRate",
            )

        fulcra_client.leave_group(group_id)
        joined = fulcra_client.get_groups(subscribed_only=True)
        assert not any(g["id"] == group_id for g in joined)
    finally:
        fulcra_client.delete_group(group_id)

    with pytest.raises(FulcraAPIError):
        fulcra_client.get_group(group_id)


def test_group_data_access_boundaries(fulcra_client):
    """
    A group only grants access to its own data types, within its own time
    range, for its own participant IDs; everything else must be denied.
    """
    time_start = datetime.datetime.fromisoformat("2024-01-24 00:00:00-08:00")
    time_end = datetime.datetime.fromisoformat("2024-01-26 00:00:00-08:00")
    group = fulcra_client.create_group(
        title="fulcra-api-python boundary test",
        responsible_entity="Fulcra Dynamics",
        description="Temporary group created by the test suite; safe to delete.",
        fulcra_data_types=["StepCount"],
        group_url="https://fulcradynamics.com/",
        time_start=time_start,
        time_end=time_end,
    )
    group_id = group["id"]

    try:
        membership = fulcra_client.join_group(group_id)
        participant_id = membership["participant_id"]

        participant_ids = fulcra_client.get_group_participants(group_id)
        assert participant_ids == [participant_id]

        participant = fulcra_client.group_participant(group_id, participant_id)

        # Valid requests: shared metric, range inside the group's time range.
        samples = participant.metric_samples(
            start_time="2024-01-24 00:00:00-08:00",
            end_time="2024-01-25 00:00:00-08:00",
            metric="StepCount",
        )
        assert isinstance(samples, List)
        df = participant.metric_time_series(
            start_time="2024-01-24 06:00:00-08:00",
            end_time="2024-01-24 18:00:00-08:00",
            sample_rate=60,
            metric="StepCount",
        )
        assert df.shape == (720, 1)

        # Invalid requests must all be denied.
        denied_requests = [
            # entirely before the group's time range
            {"start_time": "2024-01-22 00:00:00-08:00",
             "end_time": "2024-01-23 00:00:00-08:00",
             "metric": "StepCount"},
            # entirely after the group's time range
            {"start_time": "2024-01-27 00:00:00-08:00",
             "end_time": "2024-01-28 00:00:00-08:00",
             "metric": "StepCount"},
            # straddling the start of the range
            {"start_time": "2024-01-23 00:00:00-08:00",
             "end_time": "2024-01-25 00:00:00-08:00",
             "metric": "StepCount"},
            # straddling the end of the range
            {"start_time": "2024-01-25 00:00:00-08:00",
             "end_time": "2024-01-27 00:00:00-08:00",
             "metric": "StepCount"},
            # inverted range
            {"start_time": "2024-01-25 00:00:00-08:00",
             "end_time": "2024-01-24 00:00:00-08:00",
             "metric": "StepCount"},
            # metric that is not part of the group
            {"start_time": "2024-01-24 00:00:00-08:00",
             "end_time": "2024-01-25 00:00:00-08:00",
             "metric": "HeartRate"},
        ]
        for request in denied_requests:
            with pytest.raises(FulcraAPIError):
                participant.metric_samples(**request)
            with pytest.raises(FulcraAPIError):
                participant.metric_time_series(sample_rate=60, **request)

        # A participant ID that does not exist in the group must be denied,
        # even for an otherwise-valid request.
        bogus = fulcra_client.group_participant(
            group_id, "13371337-1337-1337-81e7-a102ab7d3ff8"
        )
        with pytest.raises(FulcraAPIError):
            bogus.metric_samples(
                start_time="2024-01-24 00:00:00-08:00",
                end_time="2024-01-25 00:00:00-08:00",
                metric="StepCount",
            )
    finally:
        fulcra_client.delete_group(group_id)


def test_group_v1alpha1_data_access(fulcra_client):
    """
    v1alpha1 data (annotations) must be accessible for group participants,
    scoped to the group's shared data types.
    """
    import time
    import uuid

    record_id = str(uuid.uuid4())
    fulcra_client.record_data_type(
        "MomentAnnotation",
        [{"id": record_id, "note": "group-v1-access-test"}],
        "v1alpha1",
    )

    now = datetime.datetime.now(datetime.UTC)
    start = (now - datetime.timedelta(hours=1)).isoformat()
    end = (now + datetime.timedelta(hours=1)).isoformat()

    # Ingestion is asynchronous; wait for the record to become queryable.
    for _ in range(15):
        direct = fulcra_client.moment_annotations(start, end)
        if any(r.get("id") == record_id for r in direct):
            break
        time.sleep(2)
    else:
        raise AssertionError("ingested record never became queryable")

    group = fulcra_client.create_group(
        title="fulcra-api-python v1alpha1 test",
        responsible_entity="Fulcra Dynamics",
        description="Temporary group created by the test suite; safe to delete.",
        fulcra_data_types=["MomentAnnotation"],
        group_url="https://fulcradynamics.com/",
    )
    group_id = group["id"]

    try:
        participant_id = fulcra_client.join_group(group_id)["participant_id"]
        participant = fulcra_client.group_participant(group_id, participant_id)

        shared = participant.moment_annotations(start, end)
        assert any(r.get("id") == record_id for r in shared)

        # Annotation types outside the group's shared types must be denied.
        with pytest.raises(FulcraAPIError):
            participant.duration_annotations(start, end)
    finally:
        fulcra_client.delete_group(group_id)
        fulcra_client.record_data_type(
            "DeletedRecord",
            [{"record_id": record_id, "data_type": "MomentAnnotation"}],
            "v1alpha1",
        )


def test_group_with_no_data_types(fulcra_client):
    """
    A group that collects nothing can be created and joined; participants
    simply share no data with its owner.
    """
    group = fulcra_client.create_group(
        title="fulcra-api-python empty group test",
        responsible_entity="Fulcra Dynamics",
        description="Temporary group created by the test suite; safe to delete.",
        group_url="https://fulcradynamics.com/",
    )
    group_id = group["id"]
    assert group["fulcra_data_types"] == []

    try:
        participant_id = fulcra_client.join_group(group_id)["participant_id"]
        assert participant_id in fulcra_client.get_group_participants(group_id)

        # Nothing is shared, so any data request must be denied.
        participant = fulcra_client.group_participant(group_id, participant_id)
        with pytest.raises(FulcraAPIError):
            participant.metric_samples(
                start_time="2024-01-24 00:00:00-08:00",
                end_time="2024-01-25 00:00:00-08:00",
                metric="StepCount",
            )

        fulcra_client.leave_group(group_id)
    finally:
        fulcra_client.delete_group(group_id)


def test_get_groups_public(fulcra_client):
    """The default listing is every public group plus the caller's own groups."""
    me = fulcra_client.get_fulcra_userid()
    groups = fulcra_client.get_groups()
    assert isinstance(groups, List)
    for group in groups:
        assert group["is_public"] is True or group["owner_fulcra_userid"] == me


def test_group_jwks(fulcra_client):
    jwks = fulcra_client.get_group_jwks()
    assert isinstance(jwks, dict)
    assert "keys" in jwks
