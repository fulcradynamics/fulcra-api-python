import json
from datetime import datetime
from typing import List, Optional, Tuple

import click

from fulcra_api import data_type_management
from fulcra_api.core import FulcraAPI
from fulcra_api.exceptions import FulcraAPIError, FulcraHTTPError

from .utils import (
    error_message,
    group_participant_options,
    http_error_detail,
    parse_time,
    pass_fulcra_api,
    reject_blank,
    related_cli_commands,
    requires_auth,
    resolve_data_source,
    resolve_data_type,
    resolve_user_id,
    time_range,
)


@click.command("calendars", short_help="Return Apple calendars")
@pass_fulcra_api
@requires_auth
def list_calendars(fulcra_api: FulcraAPI):
    """Return Apple Calendar records."""

    try:
        results = fulcra_api.calendars()
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command("calendar-events", short_help="Return Apple calendar events")
@time_range
@pass_fulcra_api
@requires_auth
def list_calendar_events(
    fulcra_api: FulcraAPI, start_time: datetime, end_time: datetime
):
    """Return Apple Calendar Event records across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    try:
        results = fulcra_api.calendar_events(start_time, end_time)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command("apple-workouts", short_help="Return Apple workouts")
@time_range
@group_participant_options
@pass_fulcra_api
@requires_auth
def list_apple_workouts(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    group_id,
    participant_id,
):
    """Return Apple Workout records across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    source = resolve_data_source(fulcra_api, group_id, participant_id)

    try:
        results = source.apple_workouts(start_time, end_time)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command(
    "metric-time-series", short_help="Return a calculated time series for a metric"
)
@click.argument("metric")
@time_range
@click.option(
    "-s",
    "--sample-rate",
    type=int,
    default=60,
    help="Length of each sample in seconds. [default: 60]",
)
@click.option(
    "-n",
    "--replace-nulls",
    default=False,
    is_flag=True,
    help="Replace NA/null/None values with 0.",
)
@click.option(
    "-a",
    "--agg-function",
    type=str,
    multiple=True,
    default=None,
    help="Aggregate functions (max, min, delta, mean, uniques, allpoints, rollingmean) to apply to time series window, can be passed multiple times.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def metric_time_series(
    fulcra_api: FulcraAPI,
    metric: str,
    start_time: datetime,
    end_time: datetime,
    sample_rate: int,
    replace_nulls: bool,
    agg_function: Tuple[str],
    group_id,
    participant_id,
):
    """Return calculated time series data for METRIC across TIME_RANGE.

    METRIC: A Fulcra Data Type ID. Only API v0 'metric' types are supported. A full list of Fulcra Data Types can be returned from `fulcra catalog`.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)

    Time series values are calculated from multiple sources by sample rate according to source prioritization rules.

    """
    try:
        data_type = fulcra_api.catalog.list(metric)
    except FulcraHTTPError as exc:
        if isinstance(exc, FulcraAPIError) and exc.status_code == 404:
            raise click.ClickException("Type not found")
        raise click.ClickException(error_message(exc)) from exc

    if data_type[0]["api_version"] != "v0" or data_type[0]["class"] != "metric":
        raise click.ClickException(
            f"{data_type[0]['id']} cannot be returned with metric-time-series, use `fulcra get-records {metric}` instead to return raw sample records."
        )

    source = resolve_data_source(fulcra_api, group_id, participant_id)
    rows = source.metric_time_series_rows(
        start_time,
        end_time,
        metric,
        sample_rate,
        replace_nulls,
        calculations=list(agg_function),
    )

    for row in rows:
        click.echo(json.dumps(row))


@click.command(
    "google-location-updates", short_help="Return Google Maps location update records"
)
@time_range
@group_participant_options
@pass_fulcra_api
@requires_auth
def google_location_updates(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    group_id,
    participant_id,
):
    """Return raw Google location update sample records across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    source = resolve_data_source(fulcra_api, group_id, participant_id)

    try:
        results = source.gmaps_location_updates(start_time, end_time)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command(
    "apple-location-updates", short_help="Return Apple location update records"
)
@time_range
@group_participant_options
@pass_fulcra_api
@requires_auth
def apple_location_updates(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    group_id,
    participant_id,
):
    """Return raw Apple location update sample records across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    source = resolve_data_source(fulcra_api, group_id, participant_id)

    try:
        results = source.apple_location_updates(start_time, end_time)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command(
    "apple-location-visits", short_help="Return Apple location visit records"
)
@time_range
@group_participant_options
@pass_fulcra_api
@requires_auth
def apple_location_visits(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    group_id,
    participant_id,
):
    """Return raw Apple location visit sample records across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    source = resolve_data_source(fulcra_api, group_id, participant_id)

    try:
        results = source.apple_location_visits(start_time, end_time)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command(
    "location-time-series",
    short_help="Return a calculated time series of location data",
)
@time_range
@click.option("-m", "--change-meters", help="Resolution granularity in meters.")
@click.option(
    "-s",
    "--sample-rate",
    default=900,
    help="Time series sample rate in seconds. [default: 900]",
)
@click.option(
    "-l",
    "--look-back",
    default=14400,
    help="Maximum time in seconds to look back to find a value for a sample. [default: 14400]",
)
@click.option(
    "-r",
    "--reverse-geocode",
    is_flag=True,
    default=False,
    help="Reverse geolocate coordinates.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def location_time_series(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    change_meters: int,
    sample_rate: int,
    look_back: int,
    reverse_geocode: bool,
    group_id,
    participant_id,
):
    """Return a computed time series of visited locations across TIME_RANGE. This uses the most precise underlying data sources available at the given time.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    source = resolve_data_source(fulcra_api, group_id, participant_id)
    try:
        results = source.location_time_series(
            start_time, end_time, change_meters, sample_rate, look_back, reverse_geocode
        )
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command("location-at-time", short_help="Return location at specified time")
@click.argument("time", metavar="TIME", callback=parse_time)
@click.option(
    "-s",
    "--window-size",
    default=14400,
    help="Size window in seconds to look for samples within. [default: 14400]",
)
@click.option(
    "-i",
    "--include-after",
    is_flag=True,
    default=False,
    help="Include samples after the given time if they're the closest.",
)
@click.option(
    "-r",
    "--reverse-geocode",
    is_flag=True,
    default=False,
    help="Reverse geolocate coordinates.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def location_at_time(
    fulcra_api: FulcraAPI,
    time: datetime,
    window_size: int,
    include_after: bool,
    reverse_geocode: bool,
    group_id,
    participant_id,
):
    """Return the location at specified TIME.

    TIME: The time in ISO8601 format or as human readable string. ("now", "2025-05-05T01:30:00Z", "1 day", "5 days ago", etc)

    If no sample is available for the exact time, searches for the closest sample up to `window_size` seconds back. If `--include_after` is passed then also searches `window_size` seconds forward.
    """

    source = resolve_data_source(fulcra_api, group_id, participant_id)
    try:
        results = source.location_at_time(
            time, window_size, include_after, reverse_geocode
        )
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for c in results:
        click.echo(json.dumps(c))


@click.command(
    "sleep-stages",
    short_help="Return sleep stages derived from sleep-related metric records",
)
@time_range
@click.option(
    "--cycle-gap",
    type=str,
    default=None,
    help="Minimum time interval seperating distinct cycles.",
)
@click.option(
    "--stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to include. Can be passed multiple times. [default: all stages]",
)
@click.option(
    "--gap-stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to consider as gaps in sleep cycles. Can be passed multiple times.",
)
@click.option(
    "--no-merge-overlapping",
    is_flag=True,
    default=False,
    help="Don't merge overlapping stages based on priority and start time.",
)
@click.option(
    "--no-merge-contiguous",
    is_flag=True,
    default=False,
    help="Don't merge contiguous samples with the same sleep stage.",
)
@click.option(
    "--no-clip-to-range",
    is_flag=True,
    default=False,
    help="Do not clip the data to the requested date range.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def sleep_stages(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    cycle_gap: str,
    stage: List[int],
    gap_stage: List[int],
    no_merge_overlapping: bool,
    no_merge_contiguous: bool,
    no_clip_to_range: bool,
    group_id,
    participant_id,
):
    """Return computed sleep stages from sleep data over TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)

    Sleep stage integer values map to the following:

    \b
    0: In Bed
    1: Asleep (Unknown)
    2: Awake
    3: Asleep (Light)
    4: Asleep (Deep)
    5: Asleep (REM)
    """

    kwargs = {
        "start_time": start_time,
        "end_time": end_time,
        "cycle_gap": cycle_gap,
    }

    if stage:
        kwargs["stages"] = list(stage)

    if gap_stage:
        kwargs["gap_stages"] = list(gap_stage)

    if no_merge_overlapping:
        kwargs["merge_overlapping"] = False

    if no_merge_contiguous:
        kwargs["merge_contiguous"] = False

    if no_clip_to_range:
        kwargs["clip_to_range"] = False

    source = resolve_data_source(fulcra_api, group_id, participant_id)
    try:
        rows = source.sleep_stages_rows(**kwargs)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for row in rows:
        click.echo(json.dumps(row))


@click.command(
    "sleep-cycles", short_help="Return sleep cycles summarized from sleep stages"
)
@time_range
@click.option(
    "--cycle-gap",
    type=str,
    default=None,
    help="Minimum time interval seperating distinct cycles.",
)
@click.option(
    "--stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to include. Can be passed multiple times. [default: all stages]",
)
@click.option(
    "--gap-stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to consider as gaps in sleep cycles. Can be passed multiple times.",
)
@click.option(
    "--no-clip-to-range",
    is_flag=True,
    default=False,
    help="Do not clip the data to the requested date range.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def sleep_cycles(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    cycle_gap: Optional[str],
    stage: Optional[Tuple[int]],
    gap_stage: Optional[Tuple[int]],
    no_clip_to_range: bool,
    group_id,
    participant_id,
):
    """Return computed sleep cycles summarized from sleep stages over TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """
    kwargs = {
        "start_time": start_time,
        "end_time": end_time,
        "cycle_gap": cycle_gap,
    }

    if stage:
        kwargs["stages"] = list(stage)

    if gap_stage:
        kwargs["gap_stages"] = list(gap_stage)

    if no_clip_to_range:
        kwargs["clip_to_range"] = False

    source = resolve_data_source(fulcra_api, group_id, participant_id)
    try:
        rows = source.sleep_cycles_rows(**kwargs)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for row in rows:
        click.echo(json.dumps(row))


@click.command(
    "sleep-cycles-aggregated",
    short_help="Return sleep cycles aggregated by a specific period",
)
@time_range
@click.option(
    "--mode",
    type=str,
    default=None,
    help="Use cycle start or cycle end to assign cycles to periods, or split intervals at period boundaries.",
)
@click.option("--period", type=str, default=None, help="Period interval. [default: 1d]")
@click.option(
    "--function",
    multiple=True,
    default=None,
    help="Aggregation function to return. Can be specified multiple times. [default: sum]",
)
@click.option(
    "--time-zone",
    type=str,
    default=None,
    help="IANA time zone to return results in. [default: UTC]",
)
@click.option(
    "--cycle-gap",
    type=str,
    default=None,
    help="Minimum time interval seperating distinct cycles.",
)
@click.option(
    "--stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to include. Can be passed multiple times. [default: all stages]",
)
@click.option(
    "--gap-stage",
    type=int,
    multiple=True,
    default=None,
    help="Sleep stage to consider as gaps in sleep cycles. Can be passed multiple times.",
)
@click.option(
    "--no-clip-to-range",
    is_flag=True,
    default=False,
    help="Do not clip the data to the requested date range.",
)
@group_participant_options
@pass_fulcra_api
@requires_auth
def sleep_cycles_aggregated(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    cycle_gap: Optional[str],
    stage: Optional[Tuple[str]],
    gap_stage: Optional[Tuple[str]],
    no_clip_to_range: bool,
    mode: Optional[str],
    period: Optional[str],
    function: Tuple[str],
    time_zone: Optional[str],
    group_id,
    participant_id,
):
    """Return computed sleep cycles aggregated by a specific function over TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)
    """

    kwargs = {
        "start_time": start_time,
        "end_time": end_time,
        "cycle_gap": cycle_gap,
        "mode": mode,
        "period": period,
        "tz": time_zone,
    }

    if stage:
        kwargs["stages"] = list(stage)

    if gap_stage:
        kwargs["gap_stages"] = list(gap_stage)

    if no_clip_to_range:
        kwargs["clip_to_range"] = False

    if function:
        kwargs["agg_functions"] = list(function)

    source = resolve_data_source(fulcra_api, group_id, participant_id)
    try:
        rows = source.sleep_agg_rows(**kwargs)
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc))

    for row in rows:
        click.echo(json.dumps(row))


@click.command("get-records", short_help="Return raw sample records for a data type")
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    is_eager=True,
    help="Fulcra user ID or handle to query data for (requires an active datashare from that user).",
)
@click.argument(
    "data_type",
    callback=resolve_data_type(allow_multiple=True, user_id_param="user_id"),
)
@time_range(allow_latest=True)
@group_participant_options
@pass_fulcra_api
@requires_auth
def get_records(
    fulcra_api: FulcraAPI,
    data_type: list[dict],
    start_time: datetime | None,
    end_time: datetime | None,
    latest: bool,
    user_id: str | None,
    group_id,
    participant_id,
):
    """Return raw sample records of DATA_TYPE across TIME_RANGE.

    DATA_TYPE: ID of a Fulcra Data Type. Run `fulcra catalog --queryable` for a list of Fulcra Data Types you can query.

    TIME_RANGE: Two start & end date arguments in ISO8601 format, a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.), or the literal "latest" to return only the most recent record.

    Returned records may have multiple sources and require additional filtering and prioritization to calculate correct results.

    Examples:

    \b
    Return seven days of HeartRate records:
    fulcra get-records HeartRate "2025-05-01T00:00:00Z" "2025-05-08T00:00:00Z"

    \b
    Return the last day of StepCount records:
    fulcra get-records StepCount "1 day"

    \b
    Return the most recent Agent Cursor record:
    fulcra get-records AgentCursor latest

    \b
    Return the last day of records of a user-defined data type:
    fulcra get-records Event/3982a39a-ed7b-444b-b54d-90134ac46309 "1 day"
    """

    # data_type is a list of resolved catalog entries (see resolve_data_type)
    if user_id and group_id:
        raise click.UsageError("--user cannot be used with --group-id")
    source = resolve_data_source(fulcra_api, group_id, participant_id)

    results = []
    for dt in data_type:
        try:
            results += source.records.get(dt, start_time, end_time, latest=latest)
        except ValueError as exc:
            raise click.ClickException(str(exc))
        except FulcraAPIError as exc:
            raise click.ClickException(
                f"Failed to fetch {dt['id']} records ({exc.status_code}): "
                f"{http_error_detail(exc)}"
            ) from exc
        except FulcraHTTPError as exc:
            raise click.ClickException(
                f"Failed to fetch {dt['id']} records: {error_message(exc)}"
            ) from exc

    for x in results:
        click.echo(json.dumps(x))


@click.command(
    "catalog", short_help="Return a list of queryable Fulcra data types and metadata"
)
@click.option(
    "-d",
    "--data-type",
    type=str,
    callback=reject_blank,
    help="Data Type to look up by ID.",
)
@click.option("-n", "--name", type=str, help="Filter results by partial name.")
@click.option(
    "--base-types-only",
    "--base-types",
    help="Only return base types that can be used with data-type create",
    is_flag=True,
    default=False,
)
@click.option(
    "--recordable-only",
    "--recordable",
    is_flag=True,
    default=False,
    help="Only show recordable data types.",
)
@click.option(
    "--queryable-only",
    "--queryable",
    is_flag=True,
    default=False,
    help="Only show queryable data types.",
)
@click.option(
    "--user-defined",
    is_flag=True,
    default=False,
    help="Only list user-defined data types: ones you created, and ones others "
    "share with you. Add --recordable for only your own.",
)
@click.option(
    "-c",
    "--category",
    type=str,
    help="Filter by category, e.g. base_type or healthkit. For user-defined "
    "types, use --user-defined.",
)
@click.option(
    "--api-version",
    type=str,
    help="Filter by API version. When used with --data-type, fetches specific version including schema.",
)
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    help="Fulcra user ID or handle of the user whose data types to fetch.",
)
@pass_fulcra_api
@requires_auth
def catalog(
    fulcra_api: FulcraAPI,
    base_types_only: bool,
    recordable_only: bool,
    queryable_only: bool,
    user_defined: bool = False,
    data_type: str | None = None,
    name: str | None = None,
    category: str | None = None,
    api_version: str | None = None,
    user_id: str | None = None,
):
    """
    Return a list of Fulcra Data Types that can be queried with `get-records`, `metric-time-series`, and other commands.

    This includes user-defined data types: ones you created with `fulcra
    data-type create`, and ones other users share with you. Their IDs look like
    `Event/<UUID>`. `--user-defined` lists only those; `fulcra data-type list`
    lists the ones you created, which you can archive or restore.

    The `related_cli_commands` property contains a list of CLI sub-commands that can be used with a given data type.

    Examples:

    \b
    List user-defined data types, yours and shared with you:
    fulcra catalog --user-defined

    \b
    Only your own user-defined data types:
    fulcra catalog --user-defined --recordable

    \b
    User-defined data types one person shares with you:
    fulcra catalog --user-defined --user <USER-ID-OR-HANDLE>

    \b
    Base types to build a new data type on:
    fulcra catalog --base-types

    \b
    Data types whose name contains "heart":
    fulcra catalog -n heart
    """

    if user_defined and base_types_only:
        raise click.UsageError(
            "--user-defined and --base-types can't be combined: base types "
            "are built in, not user-defined"
        )

    # Either name of the user-defined category matches both (see
    # data_type_management.has_category), but the server's filter matches only
    # the exact name, so filter for those client-side.
    user_defined_category = (
        category in data_type_management.USER_DEFINED_CATEGORIES
    )

    try:
        # If data_type, api_version, and user_id are specified, use the specific endpoint
        if data_type and api_version and user_id:
            catalog_entry = fulcra_api.catalog.get(
                data_type=data_type, api_version=api_version, fulcra_userid=user_id
            )
            response = [catalog_entry]
        else:
            if base_types_only:
                catalog_category = "base_type"
            elif category and not user_defined_category:
                catalog_category = category
            else:
                catalog_category = None

            response = fulcra_api.catalog.list(
                data_type=data_type, category=catalog_category, fulcra_userid=user_id
            )

            # Filter by api_version if provided
            if api_version:
                response = [c for c in response if c.get("api_version") == api_version]

            # Filter by category if provided
            if category:
                response = [
                    c
                    for c in response
                    if data_type_management.has_category(c, category)
                ]
    except FulcraHTTPError as exc:
        if isinstance(exc, FulcraAPIError) and exc.status_code == 404:
            raise click.ClickException("Type not found")
        raise click.ClickException(error_message(exc)) from exc

    if user_defined:
        response = [c for c in response if data_type_management.is_user_defined(c)]

    if name:
        response = [c for c in response if name.lower() in c.get("name", "").lower()]

    if recordable_only:
        # TODO: Remove api_version filter once v0 type recording is supported via /ingest/v1/record
        # Currently, the ingest endpoint rejects v0 types with "Can not use this endpoint to record v0 data types"
        response = [
            c
            for c in response
            if c.get("recordable", False) and c.get("api_version") != "v0"
        ]

    if queryable_only:
        response = [c for c in response if c.get("queryable", True)]

    for c in response:
        c["related_cli_commands"] = related_cli_commands(c)
        click.echo(json.dumps(c))


USER_INFO_HIDDEN_FIELDS = ("status", "tier", "service_status", "intercom_token")


@click.command(
    "user-info", short_help="Return information about the authenticated user"
)
@pass_fulcra_api
@requires_auth
def user_info(fulcra_api: FulcraAPI):
    """Return user information object for authenticated user"""
    try:
        resp = fulcra_api.user.info()
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc

    click.echo(
        json.dumps({k: v for k, v in resp.items() if k not in USER_INFO_HIDDEN_FIELDS})
    )


@click.command(
    "data-updates", short_help="Return data/file updates that occurred during a period"
)
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    is_eager=True,
    help="Fulcra user ID or handle to query data updates for (requires an active datashare from that user).",
)
@click.option(
    "--include-shared",
    is_flag=True,
    default=False,
    help="Also check everyone who shares data with you.",
)
@time_range
@pass_fulcra_api
@requires_auth
def data_updates(
    fulcra_api: FulcraAPI,
    start_time: datetime,
    end_time: datetime,
    user_id: str | None,
    include_shared: bool,
):
    """Return a summary of the data that was updated across TIME_RANGE.

    TIME_RANGE: Two start & end date arguments in ISO8601 format or a single interval argument relative to the current time ("1 week", "2 days", "3h", etc.)

    The result contains the data types that had records processed (along with
    the number of records processed for each) and any uploaded files that changed.

    With --include-shared, the result also has "shared": an entry for each
    person sharing with you who has updates in the range, keyed by their user
    ID, with their name and the same summary of what they share with you.
    People with no updates are left out. Each person checked takes one more
    request, so this takes longer the more people share with you.

    \b
    Examples:

    \b
    What changed in your own data in the last day:
    fulcra data-updates "1 day"

    \b
    What changed in the data one person shares with you:
    fulcra data-updates "1 day" --user <USER-ID-OR-HANDLE>

    \b
    What changed for you and everyone who shares with you:
    fulcra data-updates "1 hour" --include-shared
    """
    if user_id is not None and include_shared:
        raise click.UsageError("Use either --user or --include-shared, not both.")
    try:
        resp = fulcra_api.data_updates(
            start_time=start_time,
            end_time=end_time,
            fulcra_userid=user_id,
            include_shared=include_shared,
        )
    except FulcraHTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc

    click.echo(
        json.dumps({"start_time": str(start_time), "end_time": str(end_time), **resp})
    )
