import base64
import datetime
import http.client
import io
import json
import os
import os.path
import secrets
import urllib.parse
import urllib.request
import webbrowser
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple, Union
from urllib.error import HTTPError, URLError

import jsonschema

from . import record_validation
from .credentials import FulcraCredentials
from .exceptions import (
    FulcraAPIError,
    FulcraAuthError,
    FulcraRequestError,
    FulcraTimeoutError,
)
from .oidc import FulcraOIDCProvider
from .user_agent import build_user_agent

if TYPE_CHECKING:
    from .credentials_store import CredentialsFile

if TYPE_CHECKING:
    import pandas as pd

try:
    from IPython.display import HTML, display

    is_notebook = True
except ImportError:  # ugly
    is_notebook = False
    pass

FULCRA_OIDC_DOMAIN = os.environ.get("FULCRA_OIDC_DOMAIN", "fulcra.us.auth0.com")
FULCRA_OIDC_CLIENT_ID = os.environ.get(
    "FULCRA_OIDC_CLIENT_ID", "48p3VbMnr5kMuJAUe9gJ9vjmdWLdnqZt"
)
FULCRA_OIDC_AUDIENCE = os.environ.get(
    "FULCRA_OIDC_AUDIENCE", "https://api.fulcradynamics.com/"
)
FULCRA_OIDC_SCOPE = os.environ.get(
    "FULCRA_OIDC_SCOPE", "openid profile name email offline_access"
)

# Refresh an access token this long before it expires
REFRESH_LEEWAY = datetime.timedelta(seconds=60)

# Sentinel distinguishing "parameter not passed" from an explicit None, for
# update calls where None means "clear this field on the server".
UNSET: Any = object()


def _import_pandas():
    """
    Import pandas for the methods that return DataFrames.

    pandas and pyarrow are an optional extra so that the base install (and
    the CLI) stays small.
    """
    try:
        import pandas as pd
    except ImportError:
        raise ImportError(
            "This method returns a pandas DataFrame, which needs the optional "
            "pandas dependencies: uv add 'fulcra-api[pandas]' "
            "(or pip install 'fulcra-api[pandas]')"
        ) from None
    return pd


def _from_urllib_http_error(
    exc: HTTPError, *, method: str | None = None
) -> FulcraAPIError:
    try:
        body = exc.read() if exc.fp is not None else b""
    except Exception:
        body = b""
    headers = dict(exc.headers.items()) if exc.headers is not None else None
    return FulcraAPIError(
        status_code=exc.code,
        reason=str(exc.reason or ""),
        body=body,
        headers=headers,
        url=getattr(exc, "url", None) or getattr(exc, "filename", None),
        method=method,
    )


def _parse_ndjson(resp: bytes) -> List[Dict[str, Any]]:
    """Parse a newline-delimited JSON response into a list of rows."""
    return [json.loads(line) for line in resp.splitlines() if line.strip()]


def _validation_message(error: jsonschema.ValidationError) -> str:
    """A readable message for one error from `FulcraAPI.validate_records`."""
    if record_validation.is_unknown_fields_error(error):
        return record_validation.unknown_fields_message(error)
    # For anyOf/oneOf (every nullable field in a Pydantic-made schema), explain
    # the branch that fits best rather than "not valid under any of the given
    # schemas".
    leaf = jsonschema.exceptions.best_match([error]) or error
    message = leaf.message
    if leaf.validator == "format" and leaf.cause is not None:
        message += f": {leaf.cause}"
    if leaf.absolute_path:
        message += f" (path: {'.'.join(str(p) for p in leaf.absolute_path)})"
    return message


def _boundary_timestamp(value: Any, name: str) -> Any:
    """
    Normalize an access boundary to a timezone-aware datetime.

    Accepts an ISO 8601 string or a `datetime`, as the rest of the API's time
    parameters do.  UNSET (the parameter was not passed) and None (the bound
    is being cleared) pass through untouched.

    A share or group's start and end times decide who may read what, so a
    naive timestamp is refused rather than guessed at: the server would
    resolve it against a timezone neither side agreed on.  Ordinary data
    queries take naive timestamps happily; only these boundaries do not.

    Raises:
        ValueError: if the value is not a valid ISO 8601 timestamp, or if it
            carries no timezone offset.
    """
    if value is UNSET or value is None:
        return value
    if isinstance(value, str):
        try:
            value = datetime.datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(
                f"{name} must be a valid ISO 8601 timestamp, not {value!r}"
            ) from None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone offset")
    return value


class FulcraDataAccessMixin:
    """
    Shared implementations of the data-access operations (v0 endpoints and
    v1alpha1 annotation readers).

    These methods are available both on `FulcraAPI` (to access your own
    data, or another user's shared data via the `fulcra_userid` parameter)
    and on `FulcraGroupParticipant` (to access the data that a group
    participant shares with you).  Subclasses choose the data source that
    requests are made against by implementing `_v0_data_path` and
    `fulcra_v1alpha1_api`.
    """

    def _v0_data_path(
        self, operation: str, fulcra_userid: Optional[str] = None
    ) -> str:
        """
        Build the request path for a v0 data operation.
        """
        raise NotImplementedError

    def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: Optional[dict] = None,
        data: Optional[Union[dict, List[dict]]] = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
    ) -> Any:
        """
        Make an authenticated request to the Fulcra API.
        """
        raise NotImplementedError

    def fulcra_v1alpha1_api(
        self, data_class: str, data_type: str, params: Optional[dict] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API.
        """
        raise NotImplementedError

    def apple_workouts(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve the list of Apple workouts that occurred (at least partially) during
        the specified time range.

        Requires an authorized access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which contains the data from a workout.

        Examples:
            To retrieve all workouts during a time period:

            >>> workouts = fulcra.apple_workouts(
            ...     start_time = "2023-09-21 07:00:00.000Z",
            ...     end_time = "2023-09-22 07:00:00.000Z"
            ... )

            To inspect the details of a workout:

            >>> workouts[0]
            {'start_date': '2023-09-21T19:18:31.733000Z', 'end_date':
            '2023-09-21T19:49:08.773000Z', 'has_undetermined_duration': False,
            'apple_workout_id': '480b25fe-b229-41b9-bf13-7ccf5e2092ec', 'duration':
            1837.0397539138794, 'extras': {'HKTimeZone': 'America/Los_Angeles',
            'HKAverageMETs': '4.37848 kcal/hr·kg' ... }

        """
        params = {"start_time": start_time, "end_time": end_time}
        resp = self.fulcra_api(
            self._v0_data_path("apple_workouts", fulcra_userid), query=params
        )
        return json.loads(resp)

    def metric_samples(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve the raw samples related to the given metric that occurred for the
        user during the specified period of time.

        In cases where samples cover ranges and not points in time, a sample will
        be returned if any part of its range intersects with the requested range.

        As an example, if you have `start_date` as 14:00 and `end_date` at 15:00,
        and there is a sample that covers 13:30-14:30, it will be included.

        Requires an authorized access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            metric: The name of the metric to retrieve samples for.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Examples:

            >>> samples = fulcra.metric_samples(
            ...     start_time="2023-08-09 07:00:00.000Z",
            ...     end_time="2023-08-10 07:00:00.000Z",
            ...     metric="StepCount"
            ... )

            To inspect the first sample:

            >>> samples[0]
            {'start_date': '2023-08-10T06:05:10.726+00:00', 'end_date':
            '2023-08-10T06:05:13.285+00:00', 'extras': None,
            'has_undetermined_duration': False, 'unit': 'count', 'count': 1,
            'uuid': '74983a94-8816-4b95-bbbd-d4108149261a', 'value': 8,
            'source_properties': {'name': 'b c’s iPhone', 'version': '16.6',
            'productType': 'iPhone12,8', 'operatingSystemVersion': [16, 6, 0],
            'sourceBundleIdentifier':
            'com.apple.health.F8872676-6D45-4981-8E14-C009D0AE5F27'},
            'device_properties': {'name': 'iPhone', 'model':
            'iPhone', 'manufacturer': 'Apple Inc.',
            'hardwareVersion': 'iPhone12,8',
            'softwareVersion': '16.6'}}
        """
        params = {"start_time": start_time, "end_time": end_time, "metric": metric}
        resp = self.fulcra_api(
            self._v0_data_path("metric_samples", fulcra_userid), query=params
        )
        return json.loads(resp)

    def gmaps_location_updates(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_source_id: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Return Google Maps geo-location update samples for a user.

        Retrieve the raw Google Maps location update samples for the specified
        user during the specified period of time.

        Requires an authorized access token.

        Params:
            start_time: The starting timestamp in ISO 8601 format (inclusive).
            end_time: The ending timestamp in ISO 8601 format (exclusive).
            fulcra_source_id: Optional. When present, specifies the Fulcra source ID to filter results.
            fulcra_userid: Optional. When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which contains the data from a Google Maps location update.
        """
        params = {"start_time": start_time, "end_time": end_time}
        if fulcra_source_id is not None:
            params["fulcra_source_id"] = fulcra_source_id

        resp = self.fulcra_api(
            self._v0_data_path("gmaps_location_updates", fulcra_userid), query=params
        )
        return json.loads(resp)

    def apple_location_updates(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """Retrieve the raw Apple location update samples during the specified
        period of time.

        Requires an authorized access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which contains the data from a location update.

        Examples:
            To retrieve all location updates within a specific hour:

            >>> updates = fulcra.apple_location_updates(
            ...     start_time="2023-09-24T20:00:00Z",
            ...     end_time="2023-09-24T21:10:00Z"
            ... )

            To see the details of the first update:

            >>> updates[0]
            {'speed': -1, 'horizontal_accuracy_meters': 35, 'longitude_degrees':
            -117.15661336566698, 'source_is_simulated_by_software': False,
            'source_is_produced_by_accessory': False, 'latitude_degrees':
            32.706505158026005, 'vertical_accuracy_meters': 3.0130748748779297,
            'course_heading_accuracy_degrees': -1, 'course_heading_degrees': -1,
            'ellipsoidal_altitude_meters': -6.280021667480469, 'floor': 0,
            'speed_accuracy_meters': -1, 'altitude_meters': 29.17388153076172, 'uuid':
            'e80feacc-54e9-414f-86cb-8d6ebd85ea41', 'timestamp':
            '2023-09-24T20:39:28.056+00:00'}

        """
        params = {"start_time": start_time, "end_time": end_time}
        resp = self.fulcra_api(
            self._v0_data_path("apple_location_updates", fulcra_userid), query=params
        )
        return json.loads(resp)

    def apple_location_visits(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve the raw Apple location visit samples during the specified
        period of time.

        Requires an authorized access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which contains the data from a location visit.

        Examples:
            To retrieve all location updates within a specific hour:

            >>> visits = fulcra.apple_location_visits(
            ...     start_time="2023-09-24T20:00:00Z",
            ...     end_time="2023-09-24T21:10:00Z"
            ... )

            To see the details of the first update:

            >>> visits[0]
            {'longitude_degrees': -117.1224047932943, 'latitude_degrees':
            32.75812770726706, 'arrival_date': '0001-01-01T00:00:00+00:00',
            'departure_date': '2023-09-25T01:42:16.998+00:00',
            'horizontal_accuracy_meters': 32.93262639589646, 'uuid':
                '935971dd-0822-49ef-a74f-b09a24d68c3a'}


        """
        params = {"start_time": start_time, "end_time": end_time}
        resp = self.fulcra_api(
            self._v0_data_path("apple_location_visits", fulcra_userid), query=params
        )
        return json.loads(resp)

    def metric_time_series(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        sample_rate: float = 60,
        replace_nulls: Optional[bool] = False,
        fulcra_userid: Optional[str] = None,
        calculations: Optional[list[str]] = None,
    ) -> "pd.DataFrame":
        """
        Retrieve time-series data from a single Fulcra metric, covering the
        time starting at `start_time` (inclusive) until `end_time`
        (exclusive).

        If specified, the `sample_rate` parameter defines the number of
        seconds per sample.  This value can be smaller than 1.  The default
        value is 60 (one sample per minute).

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            metric: The name of the time-series metric to retrieve
            sample_rate: The length (in seconds) of each sample
            replace_nulls: When true, replace all NA/null/None values with 0
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.
            calculations: When present, specifies additional calculations to perform for each time slice.  The current values are:
                - `max`: The maximum value for each time window
                - `min`: The minimum value for each time window
                - `delta`: The delta between the maximum and minimum value for each time window
                - `mean`: The mean value for each time window
                - `uniques`: The list of unique values for each time window
                - `allpoints`: The list of all values for each time window
                - `rollingmean`: The rolling mean value for each time window.  This mean is calculated relative to the beginning of the requested sample

        Returns:
            a pandas DataFrame containing the data.  For time ranges where data is
                missing, the values will be `<NA>`.

        Examples:
            To retrieve a dataframe containing the `StepCount` metric:

            >>> df = fulcra.metric_time_series(
            ...     start_time = "2024-01-24 00:00:00-08:00",
            ...     end_time = "2024-01-25 00:00:00-08:00",
            ...     sample_rate = 1,
            ...     metric = "StepCount"
            ... )

        The index of the DataFrame will be the time:

        >>> df.index
        DatetimeIndex(['2024-01-24 08:00:00+00:00', '2024-01-24 08:00:01+00:00',
                       '2024-01-24 08:00:02+00:00', '2024-01-24 08:00:03+00:00',
                       '2024-01-24 08:00:04+00:00', '2024-01-24 08:00:05+00:00',
                       '2024-01-24 08:00:06+00:00', '2024-01-24 08:00:07+00:00',
                       '2024-01-24 08:00:08+00:00', '2024-01-24 08:00:09+00:00',
                       ...
                       '2024-01-25 07:59:50+00:00', '2024-01-25 07:59:51+00:00',
                       '2024-01-25 07:59:52+00:00', '2024-01-25 07:59:53+00:00',
                       '2024-01-25 07:59:54+00:00', '2024-01-25 07:59:55+00:00',
                       '2024-01-25 07:59:56+00:00', '2024-01-25 07:59:57+00:00',
                       '2024-01-25 07:59:58+00:00', '2024-01-25 07:59:59+00:00'],
                      dtype='datetime64[us, UTC]', name='time', length=86400, freq=None)

        The non-index column(s) in the dataframe will be related to the metric.

        >>> df.columns
        Index(['step_count'], dtype='object')
        """
        pd = _import_pandas()
        resp = self._metric_time_series(
            start_time=start_time,
            end_time=end_time,
            metric=metric,
            sample_rate=sample_rate,
            replace_nulls=replace_nulls,
            fulcra_userid=fulcra_userid,
            calculations=calculations,
            output="arrow",
        )
        return pd.read_feather(io.BytesIO(resp)).set_index("time")

    def metric_time_series_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        sample_rate: float = 60,
        replace_nulls: Optional[bool] = False,
        fulcra_userid: Optional[str] = None,
        calculations: Optional[list[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Like `metric_time_series`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = self._metric_time_series(
            start_time=start_time,
            end_time=end_time,
            metric=metric,
            sample_rate=sample_rate,
            replace_nulls=replace_nulls,
            fulcra_userid=fulcra_userid,
            calculations=calculations,
            output="ndjson",
        )
        return _parse_ndjson(resp)

    def _metric_time_series(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        sample_rate: float = 60,
        replace_nulls: Optional[bool] = False,
        fulcra_userid: Optional[str] = None,
        calculations: Optional[list[str]] = None,
        output: str = "arrow",
    ) -> bytes:
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "metric": metric,
            "output": output,
            "samprate": sample_rate,
            "replace_nulls": int(replace_nulls),
        }
        if calculations is not None:
            params["calculations"] = calculations

        resp = self.fulcra_api(
            self._v0_data_path("metric_time_series", fulcra_userid), query=params
        )
        return resp

    def location_time_series(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        change_meters: Optional[float] = None,
        sample_rate: int = 900,
        look_back: int = 14400,
        reverse_geocode: bool = False,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve a time series of locations that the user was at.  This uses
        the most precise underlying data sources available at the given time.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            change_meters: when specified, subsequent samples that are fewer than this many meters away will not be included.
            sample_rate: The length (in seconds) of each sample
            look_back: The maximum number of seconds in the past to look back to find a value for a sample.
            reverse_geocode: When true, Fulcra will attempt to reverse geocode the locations and include the details in the results.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of samples; each sample represents a location sample.

        Examples:
                        >>> locations = fulcra.location_time_series(
                        ...     start_time = "2024-06-06T19:00:00-07:00",
                        ...     end_time = "2024-06-06T20:00:00-07:00",
                        ...     reverse_geocode = True
                        ... )
                        >>> print(pd.DataFrame(locations))
                                                          slice_time        lat        long                           time  distance_change_m                                            address                                   location_details
                        0  2024-06-07T02:00:00+00:00  32.706814 -117.156455   2024-06-07T01:50:10.92+00:00                NaN  Petco Park, 100 Park Boulevard, San Diego, CA ...  {'annotations': {'DMS': {'lat': '32° 42' 25.87...
                        1  2024-06-07T02:15:00+00:00  32.706722 -117.156576  2024-06-07T02:03:56.903+00:00          15.281598  Petco Park, 100 Park Boulevard, San Diego, CA ...  {'annotations': {'DMS': {'lat': '32° 42' 25.87...
                        2  2024-06-07T02:30:00+00:00  32.706699 -117.156583  2024-06-07T02:22:07.571+00:00           2.588992  Petco Park, 100 Park Boulevard, San Diego, CA ...  {'annotations': {'DMS': {'lat': '32° 42' 25.87...
                        3  2024-06-07T02:45:00+00:00  32.706699 -117.156583  2024-06-07T02:22:07.571+00:00           0.000000  Petco Park, 100 Park Boulevard, San Diego, CA ...  {'annotations': {'DMS': {'lat': '32° 42' 25.87...
        """
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "sample_rate": sample_rate,
            "look_back": look_back,
            "reverse_geocode": reverse_geocode,
        }
        if change_meters is not None:
            params["change_meters"] = change_meters
        resp = self.fulcra_api(
            self._v0_data_path("location_time_series", fulcra_userid), query=params
        )
        return json.loads(resp)

    def location_at_time(
        self,
        time: Union[str, datetime.datetime],
        window_size: int = 14400,
        include_after: bool = False,
        reverse_geocode: bool = False,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Gets the user's location at the specified time.  If no sample is
        available for the exact time, searches for the closest sample up to
        `window_size` seconds back.  If `include_after` is true, then also
        searches `window_size` seconds forward.

        Params:
            time: The point in time to get the user's location for.
            window_size: The size (in seconds) to look back (and optionally forward) for samples
            include_after: When true, a sample that occurs after the requested time may be returned if it is the closest one.
            reverse_geocode: When true, Fulcra will attempt to reverse geocode the location and include the details in the results.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts; the first dict is the best location sample.

        Examples:

        >>> location = fulcra.location_at_time(
        ...     time = "2024-01-24 00:00:00-08:00",
        ... )

        >>> location
        [{'speed': 0, 'horizontal_accuracy_meters': 4.848857421534995, 'longitude_degrees': -117.15709954484828, 'latitude_degrees': 32.707083bb994486, 'vertical_accuracy_meters': 3.2114044806616686, 'course_heading_accuracy_degrees': 180, 'course_heading_degrees': 87.05299950647989, 'ellipsoidal_altitude_meters': 32.700060645118356, 'floor': 0, 'speed_accuracy_meters': 0.9654413396512306, 'altitude_meters': 6.15396384336054, 'uuid': '59b2d63b-9b0b-436f-a66f-01129e1b33dd', 'timestamp': '2024-01-24T00:01:45.941+00:00', 'location_source': 'apple_location_update'}]
        """
        params = {
            "time": time,
            "window_size": window_size,
            "include_after": include_after,
            "reverse_geocode": reverse_geocode,
        }
        resp = self.fulcra_api(
            self._v0_data_path("location_at_time", fulcra_userid), query=params
        )
        return json.loads(resp)

    def sleep_cycles(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
    ) -> "pd.DataFrame":
        """
        Return sleep cycles summarized from sleep stages.

        Processes raw sleep data samples into sleep cycles by finding gaps in the
        sleep sample data within a specified time interval.

        Requires a valid access token.

        Params:
            start_time: The starting timestamp in ISO8601 format (inclusive).
            end_time: The ending timestamp in ISO8601 format (exclusive).
            cycle_gap: Optional. Minimum time interval separating distinct cycles (e.g., "PT2H" for 2 hours).
                       Defaults to server-side default if not provided.
            stages: Optional. Sleep stages to include. Defaults to all stages if not provided.
            gap_stages: Optional. Sleep stages to consider as gaps in sleep cycles.
                        Defaults to server-side default if not provided.
            clip_to_range: Optional. Whether to clip the data to the requested date range.
                           Defaults to True. This is always done when requesting data for
                           a user other than the authenticated user.
            fulcra_userid: Optional. When present, specifies the Fulcra user ID to request data for.

        Returns:
            A pandas DataFrame containing the sleep cycle data.
        """
        pd = _import_pandas()
        resp = self._sleep_cycles(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            clip_to_range=clip_to_range,
            fulcra_userid=fulcra_userid,
            output="arrow",
        )
        return pd.read_feather(io.BytesIO(resp))

    def sleep_cycles_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Like `sleep_cycles`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = self._sleep_cycles(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            clip_to_range=clip_to_range,
            fulcra_userid=fulcra_userid,
            output="ndjson",
        )
        return _parse_ndjson(resp)

    def _sleep_cycles(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
        output: str = "arrow",
    ) -> bytes:
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "output": output,
        }
        if cycle_gap is not None:
            params["cycle_gap"] = cycle_gap
        if stages is not None:
            params["stages"] = stages
        if gap_stages is not None:
            params["gap_stages"] = gap_stages
        if clip_to_range is not None:
            params["clip_to_range"] = clip_to_range

        resp = self.fulcra_api(
            self._v0_data_path("sleep_cycles", fulcra_userid), query=params
        )
        return resp

    def sleep_stages(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        merge_overlapping: Optional[bool] = True,
        merge_contiguous: Optional[bool] = True,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
    ) -> "pd.DataFrame":
        """
        Return sleep stages derived from raw fulcra metric samples.

        Processes raw sleep data samples into non-conflicting sleep stages and
        assigns a cycle index by finding gaps in the sleep sample data within a
        specified time interval.

        If more than one sleep data source is present, sleep stage is determined
        based on the priority of the stage (in bed and unknown are deprioritized)
        and the start time of the sample (latest takes precedence).

        Requires a valid access token.

        Params:
            start_time: The starting timestamp in ISO8601 format (inclusive).
            end_time: The ending timestamp in ISO8601 format (exclusive).
            cycle_gap: Optional. Minimum time interval separating distinct cycles (e.g., "PT2H" for 2 hours).
                       Defaults to server-side default if not provided.
            stages: Optional. Sleep stages to include. Defaults to all stages if not provided.
            gap_stages: Optional. Sleep stages to consider as gaps in sleep cycles.
                        Defaults to server-side default if not provided.
            merge_overlapping: Optional. Whether to merge overlapping stages based on priority and start time.
                               Defaults to True.
            merge_contiguous: Optional. Whether to merge contiguous samples with the same sleep stage.
                              Defaults to True.
            clip_to_range: Optional. Whether to clip the data to the requested date range.
                           Defaults to True. This is always done when requesting data for
                           a user other than the authenticated user.
            fulcra_userid: Optional. When present, specifies the Fulcra user ID to request data for.

        Returns:
            A pandas DataFrame containing the sleep stage data.
        """
        pd = _import_pandas()
        resp = self._sleep_stages(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            merge_overlapping=merge_overlapping,
            merge_contiguous=merge_contiguous,
            clip_to_range=clip_to_range,
            fulcra_userid=fulcra_userid,
            output="arrow",
        )
        return pd.read_feather(io.BytesIO(resp))

    def sleep_stages_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        merge_overlapping: Optional[bool] = True,
        merge_contiguous: Optional[bool] = True,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Like `sleep_stages`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = self._sleep_stages(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            merge_overlapping=merge_overlapping,
            merge_contiguous=merge_contiguous,
            clip_to_range=clip_to_range,
            fulcra_userid=fulcra_userid,
            output="ndjson",
        )
        return _parse_ndjson(resp)

    def _sleep_stages(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        merge_overlapping: Optional[bool] = True,
        merge_contiguous: Optional[bool] = True,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
        output: str = "arrow",
    ) -> bytes:
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "output": output,
        }
        if cycle_gap is not None:
            params["cycle_gap"] = cycle_gap
        if stages is not None:
            params["stages"] = stages
        if gap_stages is not None:
            params["gap_stages"] = gap_stages
        if merge_overlapping is not None:
            params["merge_overlapping"] = merge_overlapping
        if merge_contiguous is not None:
            params["merge_contiguous"] = merge_contiguous
        if clip_to_range is not None:
            params["clip_to_range"] = clip_to_range

        resp = self.fulcra_api(
            self._v0_data_path("sleep_stages", fulcra_userid), query=params
        )
        return resp

    def sleep_agg(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        mode: Optional[str] = "end",
        period: Optional[str] = "1d",
        agg_functions: Optional[List[str]] = None,
        tz: Optional[str] = "UTC",
        fulcra_userid: Optional[str] = None,
    ) -> "pd.DataFrame":
        """
        Return sleep cycles aggregated by a specified period.

        Processes raw sleep data samples into aggregated sleep stage durations per period.

        Requires a valid access token.

        Params:
            start_time: The starting timestamp in ISO8601 format (inclusive).
            end_time: The ending timestamp in ISO8601 format (exclusive).
            cycle_gap: Optional. Minimum time interval separating distinct cycles (e.g., "PT2H" for 2 hours).
                       Defaults to server-side default if not provided.
            stages: Optional. Sleep stages to include. Defaults to all stages if not provided.
            gap_stages: Optional. Sleep stages to consider as gaps in sleep cycles.
                        Defaults to server-side default if not provided.
            clip_to_range: Optional. Whether to clip the data to the requested date range.
                           Defaults to True. This is always done when requesting data for
                           a user other than the authenticated user.
            mode: Optional. Whether to use the cycle start or cycle end to assign cycles to periods,
                  or to split sleep stage intervals at period boundaries. Defaults to "end".
            period: Optional. The period start and interval represented with the polars string language
                    (see https://docs.pola.rs/api/python/dev/reference/expressions/api/polars.Expr.dt.truncate.html).
                    Defaults to "1d".
            agg_functions: Optional. Aggregations to return. Defaults to ["sum"] if not provided.
            tz: Optional. IANA time zone to return results in. Defaults to "UTC".
            fulcra_userid: Optional. When present, specifies the Fulcra user ID to request data for.

        Returns:
            A pandas DataFrame containing the aggregated sleep data.
        """
        pd = _import_pandas()
        resp = self._sleep_agg(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            clip_to_range=clip_to_range,
            mode=mode,
            period=period,
            agg_functions=agg_functions,
            tz=tz,
            fulcra_userid=fulcra_userid,
            output="arrow",
        )
        return pd.read_feather(io.BytesIO(resp))

    def sleep_agg_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        mode: Optional[str] = "end",
        period: Optional[str] = "1d",
        agg_functions: Optional[List[str]] = None,
        tz: Optional[str] = "UTC",
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Like `sleep_agg`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = self._sleep_agg(
            start_time=start_time,
            end_time=end_time,
            cycle_gap=cycle_gap,
            stages=stages,
            gap_stages=gap_stages,
            clip_to_range=clip_to_range,
            mode=mode,
            period=period,
            agg_functions=agg_functions,
            tz=tz,
            fulcra_userid=fulcra_userid,
            output="ndjson",
        )
        return _parse_ndjson(resp)

    def _sleep_agg(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        mode: Optional[str] = "end",
        period: Optional[str] = "1d",
        agg_functions: Optional[List[str]] = None,
        tz: Optional[str] = "UTC",
        fulcra_userid: Optional[str] = None,
        output: str = "arrow",
    ) -> bytes:
        params = {
            "start_time": start_time,
            "end_time": end_time,
            "output": output,
        }
        if cycle_gap is not None:
            params["cycle_gap"] = cycle_gap
        if stages is not None:
            params["stages"] = stages
        if gap_stages is not None:
            params["gap_stages"] = gap_stages
        if clip_to_range is not None:
            params["clip_to_range"] = clip_to_range
        if mode is not None:
            params["mode"] = mode
        if period is not None:
            params["period"] = period
        if agg_functions is not None:
            params["agg_functions"] = agg_functions
        else:
            params["agg_functions"] = ["sum"]  # Default as per OpenAPI if not provided
        if tz is not None:
            params["tz"] = tz

        resp = self.fulcra_api(
            self._v0_data_path("sleep_agg", fulcra_userid), query=params
        )
        return resp


    def moment_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves recorded Moment Annotations, along with any metadata, for the requested time ranges.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            source: When specified, the full identifier of the source to query records from
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of recorded annotations; each annotation is represented by a dict.

        """
        params = {}

        params["start_time"] = start_time
        params["end_time"] = end_time

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        if "filter" not in params:
            params["filter"] = []

        if source is not None:
            params["filter"].append(f"source_id:{source}")

        resp = self.fulcra_v1alpha1_api("event", "MomentAnnotation", params)
        return json.loads(resp)

    def duration_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves recorded Duration Annotations, along with any metadata, for the requested time ranges.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            source: When specified, the full identifier of the source to query records from
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of recorded annotations; each annotation is represented by a dict.

        """
        params = {}

        params["start_time"] = start_time
        params["end_time"] = end_time

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        if "filter" not in params:
            params["filter"] = []

        if source is not None:
            params["filter"].append(f"source_id:{source}")

        resp = self.fulcra_v1alpha1_api("event", "DurationAnnotation", params)
        return json.loads(resp)

    def boolean_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves recorded Boolean Annotations, along with any metadata, for the requested time ranges.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            source: When specified, the full identifier of the source to query records from
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of recorded annotations; each annotation is represented by a dict.

        """
        params = {}

        params["start_time"] = start_time
        params["end_time"] = end_time

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        if "filter" not in params:
            params["filter"] = []

        if source is not None:
            params["filter"].append(f"source_id:{source}")

        resp = self.fulcra_v1alpha1_api("metric", "BooleanAnnotation", params)
        return json.loads(resp)

    def numeric_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves recorded Numeric Annotations, along with any metadata, for the requested time ranges.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            source: When specified, the full identifier of the source to query records from
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of recorded annotations; each annotation is represented by a dict.

        """
        params = {}

        params["start_time"] = start_time
        params["end_time"] = end_time

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        if "filter" not in params:
            params["filter"] = []

        if source is not None:
            params["filter"].append(f"source_id:{source}")

        resp = self.fulcra_v1alpha1_api("metric", "NumericAnnotation", params)
        return json.loads(resp)

    def scale_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves recorded Scale Annotations, along with any metadata, for the requested time ranges.

        Requires a valid access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object
            source: When specified, the full identifier of the source to query records from
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of recorded annotations; each annotation is represented by a dict.

        """
        params = {}

        params["start_time"] = start_time
        params["end_time"] = end_time

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        if "filter" not in params:
            params["filter"] = []

        if source is not None:
            params["filter"].append(f"source_id:{source}")

        resp = self.fulcra_v1alpha1_api("metric", "ScaleAnnotation", params)
        return json.loads(resp)


class FulcraAPI(FulcraDataAccessMixin):
    """
    The main class for making Fulcra API functions.

    This contains functions for authorizing a token, authenticating HTTP requests,
    making calls, and loading data.
    """

    fulcra_credentials: Optional[FulcraCredentials] = None

    # Product tokens appended to the User-Agent of every request, e.g.
    # "my-tool/1.0". Subclasses can set this instead of passing
    # `user_agent_extra`.
    user_agent_extra: Optional[str] = None

    def __init__(
        self,
        oidc_domain: Optional[str] = None,
        oidc_client_id: Optional[str] = None,
        oidc_scope: Optional[str] = None,
        oidc_audience: Optional[str] = None,
        access_token: Optional[str] = None,
        access_token_expiration: Optional[datetime.datetime] = None,
        refresh_token: Optional[str] = None,
        credentials: Optional[FulcraCredentials] = None,
        refresh_callback: Optional[Callable] = None,
        credentials_store: Optional["CredentialsFile"] = None,
        user_agent_extra: Optional[str] = None,
    ):
        """
        Initializes the FulcraAPI client.

        Params:
            oidc_domain: Optional. The OIDC provider domain to use for authentication.
                         Defaults to FULCRA_OIDC_DOMAIN.
            oidc_client_id: Optional. The OIDC client ID to use.
                            Defaults to FULCRA_OIDC_CLIENT_ID.
            oidc_scope: Optional. The OAuth scopes to request.
                        Defaults to FULCRA_OIDC_SCOPE.
            oidc_audience: Optional. The OIDC audience for the token.
                           Defaults to FULCRA_OIDC_AUDIENCE.
            access_token: Optional. An existing access token to use. [Deprecated]
            access_token_expiration: Optional. The expiration datetime for the
                                     provided access_token. [Deprecated]
            refresh_token: Optional. An existing refresh token to use. [Deprecated]
            credentials: Optional. A FulcraCredentials object with credentials to use.
            refresh_callback: Optional. A callback function for when the access token is successfully refreshed.
            credentials_store: Optional. A `CredentialsFile` shared with other
                processes. Refreshes happen under its lock and are saved to
                it, and a token another process already refreshed is reused
                instead of spending the refresh token again.
            user_agent_extra: Optional. Product tokens to add after the
                library's own in the User-Agent header of every request, so
                Fulcra can tell your tool's traffic apart (e.g. "my-tool/1.0").
                Printable ASCII only; don't put anything identifying the user
                in it.
        """

        if user_agent_extra is not None:
            self.user_agent_extra = user_agent_extra
        # Raises ValueError for an invalid `user_agent_extra`.
        self.user_agent = build_user_agent(self.user_agent_extra)

        # New OIDC provider which should replace most of the oidc workflow functionality here
        self.oidc = FulcraOIDCProvider(
            domain=oidc_domain or FULCRA_OIDC_DOMAIN,
            client_id=oidc_client_id or FULCRA_OIDC_CLIENT_ID,
            scope=oidc_scope or FULCRA_OIDC_SCOPE,
            audience=oidc_audience or FULCRA_OIDC_AUDIENCE,
            user_agent=self.user_agent,
        )

        self.fulcra_credentials = credentials

        audience_url = urllib.parse.urlparse(self.oidc.audience)
        self.fulcra_api_domain = audience_url.hostname
        self.fulcra_api_is_http = False
        if audience_url.scheme == "http":
            if self.fulcra_api_domain in ["localhost", "127.0.0.1"]:
                self.fulcra_api_is_http = True
            else:
                raise ValueError("HTTP audience scheme only allowed for localhost")
        self.fulcra_api_port = audience_url.port

        # Support for deprecated constructor credential params
        if self.fulcra_credentials is None and (
            access_token is not None
            or access_token_expiration is not None
            or refresh_token is not None
        ):
            kwargs = {}
            if access_token:
                kwargs["access_token"] = access_token
            if access_token_expiration:
                kwargs["access_token_expiration"] = access_token_expiration
            if refresh_token:
                kwargs["refresh_token"] = refresh_token

            self.fulcra_credentials = FulcraCredentials(**kwargs)

        self.refresh_callback = refresh_callback
        self.credentials_store = credentials_store

    def get_token(
        self, device_code: str
    ) -> Tuple[Optional[str], Optional[datetime.datetime], Optional[str]]:
        """
        Deprecated. Polls for an access token using a device code.
        Used by the device authorization flow.
        """

        try:
            creds = self.oidc.get_token(
                "urn:ietf:params:oauth:grant-type:device_code",
                {"device_code": device_code},
            )
            return (
                creds.access_token,
                creds.access_token_expiration,
                creds.refresh_token,
            )
        except Exception:
            return (None, None, None)

    def authorize(self):
        """
        Request a device token, then prompt the user to authorize it.

        This uses the Device Authorization workflow, which requires the user
        to visit a link and confirm that the code shown on the screen matches.

        This function will attempt to open the link in a new browwser tab (using
        `webbrowser` module); it will also be either `print()`ed out (or `display()`ed
        out if run inside Jupyter).

        The function will wait until the user visits the page and authentiactes, or
        until a specified time has passed.

        Raises an exception on failure.

        Examples:

        >>> fulcra.authorize()
        Use your browser to log in to Fulcra.  If the tab does not open
        automatically, visit this URL to authenticate:
        https://fulcra.us.auth0.com/activate?user_code=SJZC-GRBW

        When the authorization succeeds, the following will be displayed:

        ```
        Authorization succeeded.
        ```
        """
        if (
            self.fulcra_credentials is not None
            and not self.fulcra_credentials.is_expired()
        ):
            if is_notebook:
                display(HTML("<p>Your access token is still valid.</p>"))
            else:
                print("Your access token is still valid.")
            return

        def prompt(device_code: str, uri: str, code: str):
            webbrowser.open_new_tab(uri)
            if is_notebook:
                display(
                    HTML(
                        f'<a href="{uri}" target="_blank">'
                        + "Use your browser to log in to Fulcra.  If "
                        + " the tab does not open automatically, click here to "
                        + "log in to Fulcra.</a>  The code displayed will "
                        + f"be: <b>{code}</b><p>After you have authorized, "
                        + "close the browser tab.</p>"
                    )
                )
            else:
                print(
                    f"""
                Use your browser to log in to Fulcra.  If the tab does not open
                automatically, visit this URL to authenticate: {uri}
                """
                )

        try:
            self.fulcra_credentials = self.oidc.authorize_via_device_flow(
                prompt_callback=prompt
            )
            if is_notebook:
                display(HTML("Authorization succeeded."))
            else:
                print("Authorization succeeded.")
        except Exception as exc:
            raise Exception("Authorization failed. Re-run these calls") from exc

    def get_authorization_code_url(
        self, redirect_uri: str, state: Optional[str] = None
    ) -> str:
        """
        Generates the URL to redirect the user to for the Authorization Code Grant flow.

        The calling application (e.g., a web service) should redirect the user
        to this URL. After the user authenticates and authorizes the application,
        Auth0 will redirect the user back to the specified `redirect_uri` with
        an authorization `code` (and `state` if provided) in the query parameters.

        Params:
            redirect_uri: The URL where the user will be redirected after authorization.
                          This must be registered in your Auth0 application settings.
            state: An opaque value used to maintain state between the request and
                   the callback. It's also used to prevent CSRF attacks.

        Returns:
            The authorization URL.
        """
        return self.oidc.make_authorization_code_url(redirect_uri, state)

    def set_cached_access_token(self, token: str):
        """Deprecated. Directly set access token on credentials."""
        self.fulcra_credentials.access_token = token

    def set_cached_access_token_expiration(self, expiration: datetime.datetime):
        """Deprecated. Directly set access token expiration on credentials."""
        self.fulcra_credentials.access_token_expiration = expiration

    def set_cached_refresh_token(self, token: str):
        """Deprecated. Directly set refresh token on credentials."""
        self.fulcra_credentials.refresh_token = token

    def get_cached_access_token(self) -> str | None:
        """Deprecated. Return access token from current credentials."""
        if self.fulcra_credentials:
            return self.fulcra_credentials.access_token
        return None

    def get_cached_refresh_token(self) -> str | None:
        """Deprecated. Return refresh token from current credentials"""
        if self.fulcra_credentials:
            return self.fulcra_credentials.refresh_token
        return None

    def get_cached_access_token_expiration(self) -> datetime.datetime | None:
        """Deprecated. Return access token expiration from credentials"""
        if self.fulcra_credentials:
            return self.fulcra_credentials.access_token_expiration
        return None

    def authorize_with_authorization_code(self, code: str, redirect_uri: str):
        """
        Exchanges an authorization code for an access token, refresh token,
        and ID token.

        This method should be called after the user has been redirected back
        to your application's `redirect_uri` with an authorization `code`.

        Params:
            code: The authorization code received from Auth0.
            redirect_uri: The same `redirect_uri` that was used when requesting
                          the authorization code.

        Raises:
            Exception: If the token exchange fails.
        """
        try:
            self.fulcra_credentials = self.oidc.authorize_via_authorization_code_flow(
                code, redirect_uri
            )
            if is_notebook:
                display(HTML("Authorization succeeded using authorization code."))
            else:
                print("Authorization succeeded using authorization code.")
        except Exception as exc:
            self.fulcra_credentials = None
            raise Exception("Failed to exchange authorization code for token.") from exc

    def refresh_access_token(self) -> bool:
        """
        Refreshes the access token using the stored refresh token.

        Returns:
            True if the token was successfully refreshed, False otherwise.

        Raises:
            Exception: If no refresh token is available.
        """
        if (
            self.fulcra_credentials is None
            or self.fulcra_credentials.refresh_token is None
        ):
            raise Exception("No refresh token available to refresh the access token.")

        try:
            self.refresh_credentials()
        except Exception:
            return False

        return True

    def refresh_credentials(self):
        """
        Replace the access token, raising if that fails.

        With a `credentials_store`, this holds its lock and first re-reads it:
        if another process already replaced the token this client holds, that
        token is used rather than spending the refresh token again.

        Raises:
            FulcraReauthRequired: the refresh token was rejected.
            FulcraAuthUnavailable: the login service couldn't be reached.
        """
        if self.credentials_store is None:
            self._exchange_refresh_token()
            return

        held_token = self.fulcra_credentials.access_token
        with self.credentials_store.lock():
            stored = self.credentials_store.load()
            if stored is not None and stored.refresh_token is not None:
                # The stored refresh token is the newest one: with rotation,
                # the one this client was loaded with may already be spent.
                self.fulcra_credentials = stored
                if stored.access_token != held_token and not stored.is_expired(
                    REFRESH_LEEWAY
                ):
                    return
            self._exchange_refresh_token()
            self.credentials_store.save(self.fulcra_credentials)

    def _exchange_refresh_token(self):
        new_creds = self.oidc.refresh_credentials(self.fulcra_credentials)

        # Preserve old refresh token if the server didn't issue a new one
        if new_creds.refresh_token is None:
            new_creds.refresh_token = self.fulcra_credentials.refresh_token

        self.fulcra_credentials = new_creds

        if self.refresh_callback is not None:
            self.refresh_callback(self.fulcra_credentials)

    def refresh_if_expiring(self):
        """
        Refresh the access token if it expires within `REFRESH_LEEWAY`.

        A failed refresh is raised only if the token has actually expired;
        until then the current token is still worth sending.
        """
        creds = self.fulcra_credentials
        if creds is None or not creds.is_expired(REFRESH_LEEWAY):
            return
        if creds.refresh_token is None:
            if creds.is_expired():
                raise Exception(
                    "No refresh token available to refresh the access token."
                )
            return
        try:
            self.refresh_credentials()
        except FulcraAuthError:
            if self.fulcra_credentials.is_expired():
                raise

    def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: dict[str, str] | None = None,
        data: dict | List[dict] | None = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
        authenticated: bool = True,
    ) -> bytes | http.client.HTTPResponse:
        """
        Make a call to the given url path (e.g. `/v0/data/metric_time_series?...`)
        with the specified access token.

        Params:
            url_path: The path of the URL to use (e.g. `"/v0/data/..."`)
            method: The HTTP method for the request (Default: GET)
            query: Key/value pairs of query params
            data: Dictionary or list of dictionaries to send as request body
            return_http_response: Return a HTTPResponse object instead of bytes (default: False)
            content_type: Content-Type header (default: "application/json")
            authenticated: When False, make the request without credentials.
                Only valid for public endpoints. (default: True)

        Returns:
            The raw response data (as bytes).  Raises an exception on failure.
        """

        # Refresh our access token if it's expired or about to be
        if authenticated:
            self.refresh_if_expiring()

        if self.fulcra_api_is_http:
            proto = "http"
        else:
            proto = "https"

        host = self.fulcra_api_domain

        if self.fulcra_api_port:
            host = f"{host}:{self.fulcra_api_port}"

        if query:
            url_query = urllib.parse.urlencode(query, doseq=True)
        else:
            url_query = ""

        url = urllib.parse.urlunparse((proto, host, url_path, "", url_query, ""))
        if authenticated:
            headers = {
                "Authorization": f"Bearer {self.fulcra_credentials.access_token}"
            }
        else:
            headers = {}
        headers["User-Agent"] = self.user_agent

        if data is not None:
            headers["Content-Type"] = content_type

            # Serialize data based on content type
            if content_type == "application/x-jsonl":
                # Convert to JSONL (newline-delimited JSON)
                if isinstance(data, list):
                    ds = "\n".join(json.dumps(record) for record in data).encode(
                        "UTF-8"
                    )
                else:
                    # Single dict as JSONL
                    ds = json.dumps(data).encode("UTF-8")
                # Add trailing newline for JSONL
                ds += b"\n"
            else:
                # Standard JSON
                ds = json.dumps(data).encode("UTF-8")

            headers["Content-Length"] = str(len(ds))
        else:
            ds = None

        req = urllib.request.Request(url=url, data=ds, headers=headers, method=method)

        try:
            try:
                response = urllib.request.urlopen(req)
            except HTTPError as exc:
                # The server rejected a token we believed was valid (e.g. a
                # wrong local clock): refresh it and try once more.
                if not (
                    exc.code == 401
                    and authenticated
                    and self.fulcra_credentials is not None
                    and self.fulcra_credentials.refresh_token is not None
                ):
                    raise
                self.refresh_credentials()
                req.add_header(
                    "Authorization", f"Bearer {self.fulcra_credentials.access_token}"
                )
                response = urllib.request.urlopen(req)

            if return_http_response:
                return response

            return response.read()
        except HTTPError as exc:
            # Handle 303 See Other - follow the redirect with a GET request
            if exc.status == 303:
                location = exc.headers.get("Location")
                if location:
                    # Extract the path from the location (could be full URL or just path)
                    parsed = urllib.parse.urlparse(location)
                    path = parsed.path if parsed.path else location
                    # Follow the redirect with a GET request
                    return self.fulcra_api(
                        path,
                        method="GET",
                        return_http_response=return_http_response,
                        authenticated=authenticated,
                    )
            raise _from_urllib_http_error(exc, method=method) from exc
        except TimeoutError as exc:
            raise FulcraTimeoutError(str(exc), url=url, method=method) from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise FulcraTimeoutError(
                    str(exc.reason), url=url, method=method
                ) from exc
            raise FulcraRequestError(
                str(exc.reason or exc), url=url, method=method
            ) from exc
        except http.client.HTTPException as exc:
            raise FulcraRequestError(str(exc), url=url, method=method) from exc

    def fulcra_v1alpha1_api(
        self, data_class: str, data_type: str, params: Optional[dict] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API.

        Params:
            data_class: The class of data to query (event or metric)
            data_type: The data type to query
            params: Additional params to add to the query

        Returns:
            The raw response data (as bytes).  Raises an exception on failure.
        """
        # query_params = urllib.parse.urlencode(params, doseq=True)
        return self.fulcra_api(f"/data/v1alpha1/{data_class}/{data_type}", query=params)

    def fulcra_v1alpha1_api_path(
        self, path: str, params: Optional[dict[str, str]] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API using a full path.

        Supports annotation shorthands with UUIDs (e.g., "metric/MomentAnnotation/<uuid>").

        Params:
            path: The full path after /data/v1alpha1/ (e.g., "event/MomentAnnotation" or "metric/NumericAnnotation/<uuid>")
            params: Additional params to add to the query

        Returns:
            The raw response data (as bytes).  Raises an exception on failure.
        """
        return self.fulcra_api(f"/data/v1alpha1/{path}", query=params if params else {})

    def fulcra_v1_records(
        self, query: str, fulcra_userid: Optional[str] = None
    ) -> bytes:
        """
        Query v1 data-type records using a PromQL query.

        The data type, time window, and any filters are all expressed inside the
        PromQL `query` string (e.g. "HeartRate[1h] @ 1717200000").

        Params:
            query: The PromQL query.
            fulcra_userid: Query another user's data (requires an active
                datashare from that user).

        Returns:
            The raw response data (as bytes), in JSONL form (one JSON record per
            line).  Raises an exception on failure.
        """
        params = {"q": query}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        return self.fulcra_api("/data/v1/records", query=params)

    def _v0_data_path(
        self, operation: str, fulcra_userid: Optional[str] = None
    ) -> str:
        """
        Build the request path for a v0 data operation on a user's data.

        Defaults to the authenticated user when `fulcra_userid` is None.
        """
        if fulcra_userid is None:
            fulcra_userid = self.get_fulcra_userid()
        return f"/data/v0/{fulcra_userid}/{operation}"

    @staticmethod
    def _decode_jwt_claims(token: str) -> dict:
        """
        Decode and return the claims (payload) from a JWT without verifying it.

        Args:
            token: The JWT to decode.

        Returns:
            A dict containing all claims from the token's payload.
        """
        segs = token.split(".")
        if len(segs) < 2:
            raise Exception("Token is in an incorrect format.")
        payload = segs[1] + "=="  # add extra padding to prevent b64decode from breaking
        return json.loads(base64.urlsafe_b64decode(payload))

    def get_token_claims(self) -> dict:
        """
        Decode and return all claims from the access token.

        Returns:
            A dict containing all JWT claims from the access token.
        """
        if (
            self.fulcra_credentials is None
            or self.fulcra_credentials.access_token is None
        ):
            raise Exception("Authorization must occur before retrieving token claims.")
        return self._decode_jwt_claims(self.fulcra_credentials.access_token)

    def get_id_token_claims(self) -> dict:
        """
        Decode and return all claims from the ID token.

        Returns:
            A dict containing all JWT claims from the ID token.
        """
        if self.fulcra_credentials is None or self.fulcra_credentials.id_token is None:
            raise Exception(
                "Authorization must occur before retrieving ID token claims."
            )
        return self._decode_jwt_claims(self.fulcra_credentials.id_token)

    def get_authenticated_user_name(self) -> Optional[str]:
        """
        Retrieve the display name of the currently authorized user.

        The name is read from the `name` claim of the ID token.

        Returns:
            The authenticated user's name, or None if the ID token has no name
            claim.
        """
        claims = self.get_id_token_claims()
        return claims.get("name")

    def get_authenticated_user_email(self) -> Optional[str]:
        """
        Retrieve the email address of the currently authorized user.

        The email is read from the `email` claim of the ID token.

        Returns:
            The authenticated user's email, or None if the ID token has no email
            claim.
        """
        claims = self.get_id_token_claims()
        return claims.get("email")

    def get_fulcra_userid(self) -> str:
        """
        Retrieve the currently authorized Fulcra UserID.

        Returns:
            the Fulcra UserID of the currently-authorized user.
        """
        claims = self.get_token_claims()
        return claims["fulcradynamics.com/userid"]

    def calendars(
        self,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve the list of calendars available in your data store.

        To request the calendars from another user's store, pass their user
        ID as the `fulcra_userid` parameter.

        Requires an authorized access token.

        Params:
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which represents a calendar.

        Examples:
            To retrieve all calendars from your data store:

            >>> calendars = fulcra.calendars()
            >>>

            To inspect the details of a calendar:

            >>> calendars[0]
            {'calendar_id': '02b761da-46d0-4074-a9c8-406fd0de3adf', 'calendar_name':
            'Birthdays', 'calendar_color':
            '[0.5098039507865906,0.5843137502670288,0.686274528503418,1.0]',
            'calendar_source_id': '03da9f61-7b58-4021-8f40-a93548258faf',
            'calendar_source_name': 'Other', 'fulcra_source': 'apple_calendar'}


        """
        if fulcra_userid is None:
            fulcra_userid = self.get_fulcra_userid()
        resp = self.fulcra_api(f"/data/v0/{fulcra_userid}/calendars")
        return json.loads(resp)

    def calendar_events(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        calendar_ids: Optional[List[str]] = None,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieve the list of calendar events that occur (at least partially) during the
        specified time range.

        To request events from another user's store, pass their user
        ID as the `fulcra_userid` parameter.

        Requires an authorized access token.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            calendar_ids:
                If included, the query results are limited to events that
                are on the specified calendars.
            fulcra_userid: When present, specifies the Fulcra user ID to request data for.

        Returns:
            A list of dicts, each of which contains the data from a calendar event.

        Examples:
            To retrieve all calendar events that span a given range of time:

            >>> cal_events = fulcra.calendar_events(
            ...     start_time = "2023-09-24 07:00:00.000Z",
            ...     end_time = "2023-09-25 07:00:00.000Z",
            ...     calendar_ids=["01fb4138-db27-4792-867d-5cfbdc720165"]
            ... )

            To inspect the details of an event:
            >>> cal_events[0]
            {'calendar_event_id': 'c409a249-24cd-4c19-b763-3683cc21b9f8',
            'calendar_id': '01fb4138-db27-4792-867d-5cfbdc720165', 'start_date':
            '2023-09-24T20:10:00Z', 'end_date': '2023-09-24T21:10:00Z',
            'allow_new_time_proposals': None, 'alarms':
            ['19b7692e-7434-44be-a5ba-c8dfa338deb6'], 'availability': 'free',
            'calendar_item_external_identifier':
            '7kukuqrfedlm2f9tfbe684r6cqpk9mrk0aqdeoan7jdbr93e7963lagn9uq6pdsbac40',
            'calendar_item_identifier': '22153B27-4BEE-480C-9627-F2EABC698103',
            'event_identifier':
            'EC9D6240-04A7-4869-9D2E-1A7648EA7732:7kukuqrfedlm2f9tfbe684r6cqpk9mrk0aqdeoan7jdbr93e7963lagn9uq6pdsbac40',
            'creation_date': '2023-09-16T23:27:22Z', 'has_alarms': True,
            'has_attendees': True, 'has_notes': True, 'has_recurrence_rules':
            False, 'is_all_day': False, 'is_detached': False, 'last_modified_date':
            '2023-09-16T23:27:26Z', 'location': 'PETCO Park', 'notes':
            'This event was created from an email you received in Gmail.',
            'occurrence_date': '2023-09-24T20:10:00Z', 'organizer':
            '22381502-0af3-487a-820c-e22aa4cae201', 'recurrence_rules': None,
            'status': 'confirmed', 'geolocation': None, 'time_zone':
            'America/Los_Angeles (fixed)', 'title':
            'St. Louis Cardinals at San Diego Padres', 'url': None,
            'extras': {}, 'participants': [{'is_current_user': True,
            'participant_role': 'required', 'participant_type': 'person',
            'participant_status': 'accepted', 'url': 'mailto:cstone@gmail.com',
            'contact_id': '00900185-b290-4f1c-860d-e4433024a943',
            'name': 'cstone@gmail.com'}]}
        """
        params = {
            "start_time": start_time,
            "end_time": end_time,
        }
        if calendar_ids is not None:
            params["calendar_ids"] = calendar_ids
        if fulcra_userid is None:
            fulcra_userid = self.get_fulcra_userid()
        resp = self.fulcra_api(
            f"/data/v0/{fulcra_userid}/calendar_events", query=params
        )
        return json.loads(resp)

    def metrics_catalog(
        self,
    ) -> List[Dict]:
        """
        Gets the list of time-series metrics that are available for this user.
        These metrics can be passed to the `metric_time_series` function.

        Returns:
            The metrics, including descriptions.

        Examples:

                >>> metrics = fulcra_client.metrics_catalog()
                >>> metrics[0]
                {'name': 'AFibBurden', 'description': "A discrete measure of the percentage of time that the user's heart shows signs\n    of atrial fibrillation (AFib) during a given monitoring period.", 'unit': 'percent', 'is_time_series': True, 'metric_kind': 'discrete', 'value_column': 'afib_burden'}
                >>> metrics[1]
                {'name': 'ActiveCaloriesBurned', 'description': 'A cumulative measure of the amount of active energy the user has burned.', 'unit': 'cal', 'is_time_series': True, 'metric_kind': 'cumulative', 'value_column': 'active_calories_burned'}
        """
        resp = self.fulcra_api("/data/v0/metrics_catalog")
        return json.loads(resp)

    def v1_catalog(
        self,
        data_type: str | None = None,
        category: str | None = None,
        fulcra_userid: str | None = None,
    ) -> List[Dict]:
        params = {}
        if data_type:
            params["data_type"] = data_type
        if category:
            params["category"] = category
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid

        resp = self.fulcra_api("/data/v1/catalog", query=params)
        return json.loads(resp)

    def v1_catalog_data_type(
        self,
        data_type: str,
        api_version: str,
        fulcra_userid: str | None = None,
    ) -> Dict:
        """
        Get catalog entry for a specific data type and API version, including schema.

        Requires a valid access token.

        Params:
            data_type: The Fulcra data type ID
            api_version: API version (e.g., "v1", "v1alpha1")
            fulcra_userid: Optional Fulcra user ID to filter by

        Returns:
            Dictionary containing catalog entry with schema included

        Example:
            catalog = client.v1_catalog_data_type("NumericAnnotation", "v1alpha1")
            schema = catalog.get("record_spec", {}).get("schema")
        """
        params = {}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        uri = f"/data/v1/catalog/{data_type}/{api_version}"
        resp = self.fulcra_api(uri, query=params)
        return json.loads(resp)

    def v1_catalog_schema(
        self, data_type: str, api_version: str, fulcra_userid: str | None = None
    ) -> Dict:
        """
        Get the JSON schema for a specific data type and API version.

        Requires a valid access token.

        Params:
            data_type: The Fulcra data type ID
            api_version: API version (e.g., "v1", "v1alpha1")
            fulcra_userid: Optional Fulcra user ID for the data type

        Returns:
            Dictionary containing the JSON schema

        Raises:
            FulcraAPIError: If schema cannot be fetched (e.g., 404 if not found)

        Example:
            schema = client.v1_catalog_schema("NumericAnnotation", "v1alpha1")
            required_fields = schema.get("required", [])
        """

        params = {}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        uri = f"/data/v1/catalog/{data_type}/{api_version}/schema"
        resp = self.fulcra_api(uri, query=params)
        return json.loads(resp)

    def resolve_data_type(
        self,
        data_type: str,
        api_version: str | None = None,
        fulcra_userid: str | None = None,
    ) -> List[Dict]:
        """
        Resolve a data type to the matching catalog entries for a single user.

        Defaults to the authenticated user ID for disambiguation if fulcra_userid is not provided.
        May return more than one entry when the data type exists under multiple API versions;
        callers are responsible for deciding whether that ambiguity is acceptable.

        Params:
            data_type: The data type to resolve
            api_version: The API version to use (optional)
            fulcra_userid: The Fulcra user ID to use (optional)

        Returns:
            A list of matching catalog entries, all belonging to a single user.

        Raises:
            ValueError: If no data types are found or they span multiple users.
        """

        error_info = [f"for data type {data_type}"]
        if api_version is not None:
            error_info.append(f"with API version {api_version}")
        if fulcra_userid is not None:
            error_info.append(f"with user ID {fulcra_userid}")

        try:
            # Efficiently fetch a specific data type if specified
            if api_version is not None and fulcra_userid is not None:
                dt = self.v1_catalog_data_type(
                    data_type=data_type,
                    api_version=api_version,
                    fulcra_userid=fulcra_userid,
                )
                return [dt]
            else:
                data_types = self.v1_catalog(
                    data_type=data_type, fulcra_userid=fulcra_userid
                )
        except FulcraAPIError as exc:
            if exc.status_code == 404:
                raise ValueError(f"Type not found {' '.join(error_info)}")
            else:
                raise

        if api_version is not None:
            data_types = [dt for dt in data_types if dt["api_version"] == api_version]

        # Default to the authenticated user ID if None is specified
        user_ids = {dt["fulcra_userid"] for dt in data_types}
        if fulcra_userid is None and len(user_ids) > 1:
            authenticated_user_id = self.get_fulcra_userid()
            if authenticated_user_id in user_ids:
                data_types = [
                    dt
                    for dt in data_types
                    if dt["fulcra_userid"] == authenticated_user_id
                ]
                user_ids = {authenticated_user_id}

        if len(data_types) == 0:
            raise ValueError(f"Type not found {' '.join(error_info)}")

        if len(user_ids) > 1:
            raise ValueError(
                f"Multiple user IDs found {' '.join(error_info)} "
                f"({', '.join(sorted(user_ids))})"
            )

        return data_types

    def create_datashare(
        self,
        datashare_name: str,
        fulcra_data_types: List[str],
        allowed_user_ids: Optional[List[str]] = None,
        share_all_data: bool = False,
        time_start: Optional[str | datetime.datetime] = None,
        time_end: Optional[str | datetime.datetime] = None,
        allowed_group_ids: Optional[List[str]] = None,
    ) -> dict:
        """
        Creates a new datashare to share your data with other users.

        A datashare can name individual users (`allowed_user_ids`), whole data
        groups (`allowed_group_ids`), or both.  Sharing with a group grants
        access to everyone who is currently a participant in it: members who
        join later gain access, and members who leave lose it.  You do not
        have to own a group to share your data into it.

        Args:
            datashare_name: Name for this datashare
            fulcra_data_types: List of data type IDs to share
            allowed_user_ids: List of Fulcra user IDs to share with
            share_all_data: Whether to share all data types (default: False)
            time_start: Optional start of the shared range, as an ISO 8601
                string or `datetime`.  Must include a timezone offset.
            time_end: Optional end of the shared range, as an ISO 8601 string
                or `datetime`.  Must include a timezone offset.
            allowed_group_ids: List of group UUIDs to share with.  Every group
                must exist; if any does not, the server rejects the whole
                request and no datashare is created.

        Returns:
            A dict containing the created datashare information.

        Examples:
                >>> datashare = fulcra_client.create_datashare(
                ...     datashare_name="My Research Share",
                ...     fulcra_data_types=["HeartRate", "StepCount"],
                ...     allowed_user_ids=["a24a9667-c2c6-4bbf-9a0f-4Bej0afcb521"]
                ... )

            To share with everyone in a group instead:

                >>> datashare = fulcra_client.create_datashare(
                ...     datashare_name="Step Challenge Share",
                ...     fulcra_data_types=["StepCount"],
                ...     allowed_group_ids=["cf362f80-ef41-4c08-b5e3-b18bd3d1524b"],
                ... )
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        permissions = [
            {"allowed_fulcra_userid": user_id} for user_id in (allowed_user_ids or [])
        ]

        # Temporary until we can get the user name from the identity token,
        # or until we don't require it in the datashare body
        fulcra_user_name = self.get_fulcra_userid()

        datashare_body: dict = {
            "datashare_name": datashare_name,
            "fulcra_user_name": fulcra_user_name,
            "time_start": time_start.isoformat() if time_start else None,
            "time_end": time_end.isoformat() if time_end else None,
            "fulcra_data_types": fulcra_data_types,
            "share_all_data": share_all_data,
            "permissions": permissions,
        }
        if allowed_group_ids is not None:
            datashare_body["group_permissions"] = [
                {"allowed_group_id": group_id} for group_id in allowed_group_ids
            ]

        resp = self.fulcra_api(
            "/user/v1/datashare", data=datashare_body, method="POST"
        )
        return json.loads(resp)

    def update_datashare(
        self,
        datashare_id: str,
        datashare_name: Optional[str] = UNSET,
        fulcra_data_types: Optional[List[str]] = UNSET,
        allowed_user_ids: Optional[List[str]] = UNSET,
        share_all_data: Optional[bool] = UNSET,
        time_start: Optional[str | datetime.datetime] = UNSET,
        time_end: Optional[str | datetime.datetime] = UNSET,
        allowed_group_ids: Optional[List[str]] = UNSET,
    ) -> dict:
        """
        Updates the editable fields of a datashare that you created.

        Only the fields you pass are changed; everything else is left alone.
        In particular, the individual recipients (`allowed_user_ids`) and the
        groups (`allowed_group_ids`) are independent lists: changing one never
        disturbs the other, and passing an empty list for either removes all of
        that kind of grant.

        `time_start` and `time_end` accept an explicit None, which makes that
        end of the share's range open.  Passing None for any other parameter is
        ignored by the server, since there is nothing sensible to clear it to.

        Args:
            datashare_id: UUID of the datashare to update
            datashare_name: New name for the datashare
            fulcra_data_types: Replacement list of data type IDs to share
            allowed_user_ids: Replacement list of Fulcra user IDs to share
                with; an empty list removes every individual recipient
            share_all_data: Whether to share all data types
            time_start: New start of the shared range, as an ISO 8601 string
                or `datetime`, or None to make it open-ended at the start.
                Must include a timezone offset.
            time_end: New end of the shared range, as an ISO 8601 string or
                `datetime`, or None to make it open-ended at the end.  Must
                include a timezone offset.
            allowed_group_ids: Replacement list of group UUIDs to share with;
                an empty list stops sharing with every group.  Every group must
                exist; if any does not, the server rejects the whole request
                and nothing about the share changes.

        Returns:
            A dict containing the updated datashare.

        Examples:
            Rename a share, touching nothing else:

            >>> updated = fulcra_client.update_datashare(
            ...     datashare_id=share_id,
            ...     datashare_name="Updated Research Share",
            ... )

            Add a group without disturbing the individual recipients:

            >>> updated = fulcra_client.update_datashare(
            ...     datashare_id=share_id,
            ...     allowed_group_ids=["cf362f80-ef41-4c08-b5e3-b18bd3d1524b"],
            ... )

            Make the share open-ended at both ends:

            >>> updated = fulcra_client.update_datashare(
            ...     datashare_id=share_id, time_start=None, time_end=None
            ... )
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        datashare_body: dict = {}
        for key, value in (
            ("datashare_name", datashare_name),
            ("fulcra_data_types", fulcra_data_types),
            ("share_all_data", share_all_data),
        ):
            if value is not UNSET:
                datashare_body[key] = value
        for key, value in (("time_start", time_start), ("time_end", time_end)):
            if value is not UNSET:
                datashare_body[key] = value.isoformat() if value else None
        if allowed_user_ids is not UNSET:
            datashare_body["permissions"] = [
                {"allowed_fulcra_userid": user_id}
                for user_id in (allowed_user_ids or [])
            ]
        if allowed_group_ids is not UNSET:
            datashare_body["group_permissions"] = [
                {"allowed_group_id": group_id}
                for group_id in (allowed_group_ids or [])
            ]

        resp = self.fulcra_api(
            f"/user/v1/datashare/{datashare_id}",
            data=datashare_body,
            method="PUT",
        )
        return json.loads(resp)

    def get_datashares(self) -> List[dict]:
        """
        Retrieves all datashares created by the authenticated user.

        Returns a list of datashares that you have created to share your data
        with others.  Each one lists its individual recipients under
        `permissions` and the groups it is shared with under
        `group_permissions`.

        Returns:
            A list of datashare dicts.

        Examples:
                >>> datashares = fulcra_client.get_datashares()
                >>> datashares[0]
                {'datashare_id': '...', 'datashare_name': 'My Share', ...}
        """
        resp = self.fulcra_api("/user/v1/datashare")
        return json.loads(resp)

    def get_datashare(self, datashare_id: str) -> dict:
        """
        Retrieves a single datashare that you created.

        Args:
            datashare_id: UUID of the datashare

        Returns:
            The datashare, represented by a dict.

        Examples:
                >>> share = fulcra_client.get_datashare(
                ...     "cf362f80-ef41-4c08-b5e3-b18bd3d1524b"
                ... )
                >>> share["group_permissions"]
                [{'allowed_group_id': '...'}]
        """
        resp = self.fulcra_api(f"/user/v1/datashare/{datashare_id}")
        return json.loads(resp)

    def delete_datashare(self, datashare_id: str):
        """
        Deletes a datashare that you created, revoking every grant it confers.

        Args:
            datashare_id: UUID of the datashare to delete

        Examples:
                >>> fulcra_client.delete_datashare("cf362f80-ef41-4c08-b5e3-b18bd3d1524b")
        """
        self.fulcra_api(f"/user/v1/datashare/{datashare_id}", method="DELETE")

    def data_updates(
        self,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
        fulcra_userid: str | None = None,
        include_shared: bool = False,
        max_peers: int | None = None,
    ) -> dict:
        """
        Retrieve a summary of the data that was updated during the specified
        time range for the authenticated user.

        This reports the data types that had records processed during the range
        (along with the number of records processed for each), as well as any
        uploaded files that changed.

        The range is matched against when Fulcra processed each record, rounded
        down to the minute, not against the records' own timestamps.  Counts
        appear a few minutes after the records themselves can be read, so a
        "since my last check" range should start a little before that check.

        Params:
            start_time: The start of the time range (inclusive), as an ISO 8601 string or `datetime` object.
            end_time: The end of the range (exclusive), as an ISO 8601 string or `datetime` object.
            fulcra_userid: Optional Fulcra user ID to get updates for
            include_shared: Also check every user who shares data with the
                authenticated user.  Can't be combined with `fulcra_userid`.
            max_peers: With `include_shared`, check at most this many people
                (default: everyone).  The server answers for one account at a
                time, so each person is one more request; a caller that must
                answer quickly can cap it.

        Returns:
            A dict with two keys:

            - `data_types`: a dict mapping each data type to the number of records processed for it
            - `file_changes`: a list of files that were added, changed, or removed

            With `include_shared`, also:

            - `shared`: a dict keyed by the user ID of each person sharing with
                you who has updates in the range, each with their `name` and the
                same `data_types` and `file_changes` (only what they share with
                you).  People with no updates are left out.  A person whose
                updates couldn't be read has an `error` instead.
            - `peers_checked`: how many people were checked.
            - `peers_skipped`: present only when more than `max_peers` people
                share with you; the IDs of those not checked, to query one at a
                time with `fulcra_userid`.

        Raises:
            ValueError: if both `fulcra_userid` and `include_shared` are given,
                or `max_peers` is negative.

        Examples:
            To see what data was updated during a given range:

            >>> updates = fulcra.data_updates(
            ...     start_time="2026-02-01 00:00:00Z",
            ...     end_time="2026-02-03 00:00:00Z"
            ... )
            >>> updates["data_types"]
            {'StepCount': 412, 'HeartRate': 1875}

            To also see which of the people sharing with you have new data:

            >>> updates = fulcra.data_updates(
            ...     start_time="2026-02-01 00:00:00Z",
            ...     end_time="2026-02-03 00:00:00Z",
            ...     include_shared=True,
            ... )
            >>> {uid: peer["data_types"] for uid, peer in updates["shared"].items()}
            {'5ce6549b-91ff-4413-b326-93722f3cbbaf': {'Event/f79de9b1-1245-41dc-a2b4-86706874aad8': 1}}
        """
        if fulcra_userid is not None and include_shared:
            raise ValueError("Pass either fulcra_userid or include_shared, not both.")
        if max_peers is not None and max_peers < 0:
            raise ValueError("max_peers can't be negative.")

        params = {
            "start_time": start_time,
            "end_time": end_time,
        }

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        resp = self.fulcra_api("/data/v1/updates", query=params)
        updates = json.loads(resp)
        if include_shared:
            updates.update(self._shared_data_updates(start_time, end_time, max_peers))
        return updates

    def _shared_data_updates(
        self,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
        max_peers: int | None,
    ) -> dict:
        """The `shared`, `peers_checked` and `peers_skipped` part of
        `data_updates(include_shared=True)`.

        The server answers for one account at a time, so this asks once per
        person sharing with the authenticated user, one after another.
        """
        try:
            own = self.get_fulcra_userid()
        except Exception:
            own = None
        peers: Dict[str, Optional[str]] = {}
        for grant in self.get_shared_datasets():
            # The "self" grant is the user's own data.  A share the user made
            # to a group they belong to comes back as a grant from themselves.
            if grant.get("grant_type") == "self":
                continue
            uid = grant.get("sharing_fulcra_userid")
            if uid and uid != own and uid not in peers:
                peers[uid] = grant.get("sharing_fulcra_user_name")

        polled = list(peers.items())[:max_peers]
        shared = {}
        for uid, name in polled:
            try:
                peer_updates = self.data_updates(
                    start_time, end_time, fulcra_userid=uid
                )
            except FulcraAPIError as exc:
                shared[uid] = {"name": name, "error": f"HTTP {exc.status_code}"}
                continue
            except (TimeoutError, FulcraRequestError):
                shared[uid] = {"name": name, "error": "timeout"}
                continue
            if peer_updates.get("data_types") or peer_updates.get("file_changes"):
                shared[uid] = {"name": name, **peer_updates}

        result: Dict[str, Any] = {"shared": shared, "peers_checked": len(polled)}
        if len(peers) > len(polled):
            # Name the rest explicitly so nobody is silently never checked.
            result["peers_skipped"] = [uid for uid in list(peers)[len(polled) :]]
        return result

    def get_shared_datasets(self) -> List[Dict]:
        """
        Retrieves the datasets that the authenticated user can read.

        There is one entry per grant, and `grant_type` says where each one
        comes from:

        - `self`: your own data.  Always the first entry, and the only one
          with a null `grant_id` and `datashare_id`.
        - `user`: a datashare somebody granted to you directly.
        - `group`: a datashare granted to a data group you participate in;
          `group_id` names the group.

        Because the two kinds of grant are independent, someone who holds both
        a direct grant and a group grant on the same datashare gets two
        entries: they carry the same `datashare_id` and differ in
        `grant_type`.  The sharer is identified by `sharing_fulcra_userid`.

        Pass an entry's `grant_id` to `delete_dataset_permission` to give up
        that access; see that method for which grants you are allowed to
        remove.

        Examples:

                >>> datasets = fulcra_client.get_shared_datasets()
                >>> [d["grant_type"] for d in datasets]
                ['self', 'user', 'group']
                >>> datasets[2]["group_id"]
                'cf362f80-ef41-4c08-b5e3-b18bd3d1524b'
        """
        resp = self.fulcra_api("/user/v1/dataset")
        return json.loads(resp)

    def delete_dataset_permission(self, grant_id: str):
        """
        Gives up your access to a dataset that was shared with you.

        Which grants you may remove depends on the grant's `grant_type`, as
        reported by `get_shared_datasets`:

        - A `user` grant may be removed by the person it was granted to.
        - A `group` grant may only be removed by the person who created the
          datashare, since it confers access on everyone in the group.  If you
          reach a dataset through a group and want out, use `leave_group`
          instead.

        Args:
            grant_id: The `grant_id` of the dataset grant to remove

        Examples:
                >>> fulcra_client.delete_dataset_permission("cf362f80-ef41-4c08-b5e3-b18bd3d1524b")
        """
        self.fulcra_api(f"/user/v1/dataset/{grant_id}", method="DELETE")

    def list_shared_data_types(
        self,
        fulcra_userid: str,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
    ) -> dict:
        """
        Summarizes what another user has shared with you over a time range.

        Use this before querying someone else's data, rather than discovering
        the boundaries of your access by being denied.

        A share counts toward the answer only if it *fully covers* the
        requested window, and the end of the window is compared strictly
        (`end_time < time_end`) -- so asking for exactly a share's declared
        range reports nothing, and you should ask about a window strictly
        inside it.  Access granted through a data group counts the same as a
        direct grant, so the answer changes as you join and leave groups.

        Having nothing shared with you is a normal answer, not an error: you
        get `all_data_types` False and an empty list.  Asking about yourself
        always reports `all_data_types` True.

        Shared file paths are not reported here, and the legacy `input:custom`
        type is omitted.

        Args:
            fulcra_userid: The Fulcra UserID of the person sharing with you
            start_time: The start of the range (inclusive), as an ISO 8601
                string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string
                or `datetime` object

        Returns:
            A dict with two keys:

            - `all_data_types`: True if everything is shared with you, in
                which case `fulcra_data_types` is empty -- check this flag
                before reading the list
            - `fulcra_data_types`: the sorted data types you may read

        Examples:
            >>> allowed = fulcra_client.list_shared_data_types(
            ...     "a24a9667-c2c6-4bbf-9a0f-4bef0afcb521",
            ...     start_time="2026-08-01T00:00:00Z",
            ...     end_time="2026-08-08T00:00:00Z",
            ... )
            >>> allowed
            {'all_data_types': False, 'fulcra_data_types': ['HeartRate', 'StepCount']}
        """
        params = {
            "start_time": start_time,
            "end_time": end_time,
        }
        resp = self.fulcra_api(
            f"/user/v1/shared/{fulcra_userid}/data_types", query=params
        )
        return json.loads(resp)

    def get_user_info(self) -> Dict:
        """
        Return information about the authenticated Fulcra User.

        Returns information about the authenticated Fulcra User, including their
        preferences such as time zone, calendar ids, etc.

        Returns:
            A dict containing user information.

        Examples:

                >>> user_info = fulcra_client.get_user_info()
                >>> user_info
                {'userid': 'a24a9667-c2c6-4bbf-9a0f-4Bej0afcb521', 'created': '2024-08-20T19:51:09.123456Z', 'preferences': {'timezone': 'America/Los_Angeles'}}
        """
        resp = self.fulcra_api("/user/v1alpha1/info")
        return json.loads(resp)

    def update_user_preferences(self, prefs: Dict):
        resp = self.fulcra_api("user/v1alpha1/preferences", method="POST", data=prefs)
        return json.loads(resp)

    def annotations_catalog(
        self,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Retrieves a list of all annotations the user has defined, whether or not
        there is any data in them.

        Params:
            fulcra_userid: When present, specifies the Fulcra user ID to request data for

        Returns:
            A list of defined annotations, including data about type and ID. Use this
            information with the annotation-retrieval functions
            (`moment_annotations()`, `scale_annotations()`, etc.) to retrieve the
            data for a time window.

        Examples:
            >>> annotations = fulcra.annotations_catalog()
            >>> annotations[3]
                        {'name': 'Energy Level', 'description': 'How much energy do I have right now?', 'annotation_type': 'scale', 'measurement_spec': {'value_type': 'integer', 'metric_kind': 'discrete', 'measurement_type': 'scale', 'unit': None, 'scale': {'min_allowed': 1, 'max_allowed': 5, 'value': 3}}, 'spec': {'default_note': None, 'scale': {'label_mapping': {'mapping_type': 'string', 'string': {'mapping': {'1': 'Very Low', '2': 'Low', '3': 'Medium', '4': 'High', '5': 'Very High'}}}, 'scale_mapping': {'mapping_type': 'emoji', 'color': {'mapping': {'1': '#ff3b30', '2': '#ff9e96', '3': '#8a8a8f', '4': '#99e3ab', '5': '#33c759'}}, 'string': {'mapping': {'1': 'annotation-emoji-1', '2': 'annotation-emoji-2', '3': 'annotation-emoji-3', '4': 'annotation-emoji-4', '5': 'annotation-emoji-5'}}}}}, 'tags': ['cb8e9254-1446-4055-9e3c-4d76335d1be5'], 'fulcra_userid': '315c1b32-5399-40e1-b808-2346da7bf32e', 'id': 'a6b01642-2298-4a49-af6f-0e7edf1cb3cb', 'created_at': '2025-05-22T20:40:51.191044Z', 'updated_at': '2025-05-22T20:40:51.191044Z', 'deleted_at': '2025-05-24T21:52:29.985758Z'}
        """
        params = {}

        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        resp = self.fulcra_api("/user/v1alpha1/annotation", query=params)
        return json.loads(resp)

    def tags(self) -> list[dict[str, str]]:
        """
        Retrieves user defined tags.

        Requires a valid access token.

        Returns:
            A list of user tags; each is represented by a dict.

        """

        resp = self.fulcra_api("/user/v1alpha1/tag")
        return json.loads(resp)

    def get_tag_by_name(self, name: str) -> dict[str, str]:
        """
        Retrieves a user defined tag by name.

        Requires a valid access token.

        Returns:
            A user-defined tag represented by a dict.

        """

        resp = self.fulcra_api(f"/user/v1alpha1/tag/name/{name}")
        return json.loads(resp)

    def get_tag_by_id(self, tag_id: str) -> dict[str, str]:
        """
        Retrieves a user defined tag by ID.

        Requires a valid access token.

        Returns:
            A user-defined tag represented by a dict.

        """

        resp = self.fulcra_api(f"/user/v1alpha1/tag/id/{tag_id}")
        return json.loads(resp)

    def create_tag(self, tag_name: str) -> dict[str, str]:
        """
        Creates a user defined tag.

        Requires a valid access token.

        Returns:
            The created tag; represented by a dict.

        """

        resp = self.fulcra_api(
            "/user/v1alpha1/tag", method="POST", data={"name": tag_name}
        )
        return json.loads(resp)

    def create_tags(self, tag_names: list[str]) -> list[dict[str, str]]:
        """
        Creates a batch of user defined tags.

        If a tag already exist, the existing tag is returned.

        Requires a valid access token.

        Returns:
            The created tag; represented by a dict.

        """

        existing_tags = self.tags()
        result: list[dict[str, str]] = []
        for tag_name in tag_names:
            try:
                tag = next(t for t in existing_tags if t["name"] == tag_name)
            except StopIteration:
                tag = self.create_tag(tag_name)
            result.append(tag)

        return result

    def delete_tag(self, tag_id: str):
        """
        Soft-deletes a user-defined tag by ID.

        Requires a valid access token.
        """

        self.fulcra_api(f"user/v1alpha1/tag/id/{tag_id}", method="DELETE")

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
    ) -> Dict:
        tag_ids = []
        if len(tags) > 0:
            tag_ids = [t["id"] for t in self.create_tags(tags)]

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
                            "mapping": {(i + 1): v for i, v in enumerate(scale_labels)}
                            if scale_labels
                            else None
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
        resp = self.fulcra_api(
            "/user/v1alpha1/annotation", data=annotation_body, method="POST"
        )
        return json.loads(resp)

    def delete_annotation(self, annotation_id: str):
        """
        Soft-deletes a user-defined annotation by ID.

        Requires a valid access token.
        """

        self.fulcra_api(f"user/v1alpha1/annotation/{annotation_id}", method="DELETE")

    def restore_annotation(self, annotation_id: str):
        """
        Restore a soft-deleted user-defined annotation by ID.

        Requires a valid access token.
        """

        resp = self.fulcra_api(
            f"user/v1alpha1/annotation/{annotation_id}/cancel_deletion", method="POST"
        )
        return json.loads(resp)

    def get_webhooks(self) -> list[dict]:
        """List the authenticated user's webhook subscriptions (without secrets)."""
        return json.loads(self.fulcra_api("/input/v1/webhook"))

    def get_webhook_events(self) -> list[dict]:
        """List subscribable events and JSON Schemas for their filter arguments."""
        return json.loads(self.fulcra_api("/input/v1/webhook/events"))

    def create_webhook(self, body: dict) -> dict:
        """Create or refresh a subscription, returning its effective signing secret.

        The body contains url, event, and optional arguments, delivery_format,
        expires_at, and secret. If secret is omitted, generate one securely.
        Creating the same URL/event/arguments refreshes the subscription and
        replaces its secret. Save the result: subsequent reads omit the secret.
        """
        body = dict(body)
        if "secret" not in body:
            body["secret"] = secrets.token_urlsafe(32)
        self._validate_webhook_secret(body["secret"])
        result = json.loads(
            self.fulcra_api("/input/v1/webhook", method="POST", data=body)
        )
        return {**result, "secret": body["secret"]}

    def update_webhook(self, webhook_id: str, body: dict) -> dict:
        """Update secret, delivery_format, or expires_at; omitted fields stay unchanged.

        An explicit expires_at=None removes expiry. The returned subscription
        does not include the secret.
        """
        if "secret" in body:
            self._validate_webhook_secret(body["secret"])
        return json.loads(
            self.fulcra_api(
                f"/input/v1/webhook/{webhook_id}", method="PATCH", data=body
            )
        )

    def rotate_webhook_secret(self, webhook_id: str) -> dict:
        """Generate and set a signing secret, returning it with the subscription.

        Update the receiving endpoint to use the returned secret for signature
        verification. All other subscription fields are left unchanged.
        """
        secret = secrets.token_urlsafe(32)
        result = self.update_webhook(webhook_id, {"secret": secret})
        return {**result, "secret": secret}

    def delete_webhook(self, webhook_id: str) -> None:
        """Permanently delete a webhook subscription."""
        self.fulcra_api(f"/input/v1/webhook/{webhook_id}", method="DELETE")

    @staticmethod
    def _validate_webhook_secret(secret: str) -> None:
        if not isinstance(secret, str) or not 24 <= len(secret) <= 256:
            raise ValueError("Webhook secret must be between 24 and 256 characters")

    def create_data_type(self, base_type: str, body: dict) -> dict:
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
        resp = self.fulcra_api(
            f"/input/v1/data_type/{base_type}", data=body, method="POST"
        )
        return json.loads(resp)

    def update_data_type(
        self, base_type: str, data_type_id: str, body: dict
    ) -> dict:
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
        resp = self.fulcra_api(
            f"/input/v1/data_type/{base_type}/{data_type_id}",
            data=body,
            method="PUT",
        )
        return json.loads(resp)

    def record_data_type(
        self,
        data_type: str,
        records: List[dict],
        api_version: str,
        *,
        delivery: str | None = None,
    ) -> dict:
        """
        Record data for a Fulcra data type.

        Requires a valid access token.

        Params:
            data_type: The Fulcra data type to record (e.g., "NumericAnnotation", "MomentAnnotation")
            records: List of record dictionaries (schema depends on data_type)
            api_version: API version to use (default: "v1alpha1")
            delivery: How the server delivers the records. None (the default) or
                "batch" queues them for batch ingestion. "immediate" takes exactly
                one record of a v1 data type: the server validates it up front
                (rejecting an invalid record with a 422) and delivers it straight
                to processing and to user-facing events such as webhooks.

        Returns:
            Dictionary containing the upload_id

        Raises:
            ValueError: If delivery is "immediate" and there isn't exactly one record,
                or delivery isn't one of the values above.

        Example:
            records = [
                {"value": 75.5, "unit": "bpm", "note": "Resting heart rate"},
                {"value": 80.2, "unit": "bpm"}
            ]
            response = client.record_data_type("NumericAnnotation", records)
            print(response["upload_id"])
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
        resp = self.fulcra_api(
            f"/ingest/v1/record/{data_type}",
            method="POST",
            query=query,
            data=records,
            content_type="application/x-jsonl",
        )
        return json.loads(resp)

    def validate_records(
        self,
        data_type: str,
        records: List[dict],
        api_version: str = "v1alpha1",
        *,
        allow_unknown_fields: bool = False,
    ) -> list[tuple[int, str, jsonschema.ValidationError]]:
        """
        Validate records against the schema for a Fulcra data type.

        Beyond the schema itself, this checks what would otherwise be lost after
        upload: date-time values are checked the way the ETL for `api_version`
        parses them, and fields the data type doesn't declare (which the ETL
        drops) are errors unless `allow_unknown_fields` is set. Use
        `record_validation.is_unknown_fields_error` to tell those apart.

        Requires a valid access token.

        Params:
            data_type: The Fulcra data type to validate against
            records: List of record dictionaries to validate
            api_version: API version to use (default: "v1alpha1")
            allow_unknown_fields: Accept fields the data type doesn't declare

        Returns:
            List of tuples (record_index, error_message, validation_error), one per
            error; a record with several errors appears several times, its most
            relevant error first. Empty list if all records are valid.
            - record_index: zero-based index of the invalid record
            - error_message: human-readable error description
            - validation_error: the full jsonschema.ValidationError object

        Raises:
            FulcraAPIError: If schema cannot be fetched

        Example:
            records = [
                {"value": 75.5, "unit": "bpm"},
                {"unit": "bpm"}  # missing required 'value'
            ]
            errors = client.validate_records("NumericAnnotation", records)
            if errors:
                for idx, error_msg, error_obj in errors:
                    print(f"Record {idx + 1}: {error_msg}")
        """
        schema = self.v1_catalog_schema(data_type, api_version)
        if not allow_unknown_fields:
            schema = record_validation.strict_schema(schema)
        validator = jsonschema.validators.validator_for(schema)(
            schema, format_checker=record_validation.record_format_checker(api_version)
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

    #
    # File functionality
    #

    def list_files(
        self,
        path: str = "/",
        state: str = "uploaded",
        fulcra_userid: str | None = None,
        base_name: str | None = None,
    ) -> dict:
        params = {"path": path, "state": state}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        if base_name:
            params["name"] = base_name

        resp = self.fulcra_api("/input/v1/file_upload", query=params)
        return json.loads(resp)

    def get_file_by_version(
        self, version_id: str, fulcra_userid: str | None = None
    ) -> dict:
        params = {}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        resp = self.fulcra_api(f"/input/v1/file_upload/{version_id}", query=params)
        return json.loads(resp)

    def resolve_filepath(
        self,
        filepath: str,
        all_versions: bool = False,
        fulcra_userid: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict]:
        """Take a fully qualified file path and resolve it to the resource definition"""
        p = PurePosixPath(filepath)

        path = p.parent
        name = p.name

        if all_versions:
            state = "uploaded,archived"
        else:
            state = "uploaded"

        if include_deleted:
            state += ",deleted"

        params = {"path": str(path), "name": str(name), "state": state}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid

        resp = self.fulcra_api(
            "/input/v1/file_upload",
            query=params,
        )

        rbody = json.loads(resp)

        if all_versions:
            files = sorted(rbody["files"], key=lambda d: d["uploaded_at"], reverse=True)

            # If there's no files or current versions, it doesn't exist
            if (
                len(files) == 0 or files[0]["state"] != "uploaded"
            ) and not include_deleted:
                raise Exception(f"File not found in Fulcra: {filepath}")
        else:
            files = rbody["files"]

            if len(files) == 0:
                raise Exception(f"File not found in Fulcra: {filepath}")

        return files

    def upload_file(
        self, data: io.BufferedReader, file_type: str, file_size: int, filepath: str
    ) -> dict:
        path = PurePosixPath(filepath)

        file_info = {
            "content_length": file_size,
            "content_type": file_type,
            "name": str(path.name),
            "path": str(path.parent),
        }

        # make request to create upload
        resp = self.fulcra_api(
            "/input/v1/file_upload",
            data=file_info,
            method="POST",
        )

        r = json.loads(resp)

        # get our url back and upload data to it
        upload_url = r["url"]

        req = urllib.request.Request(
            upload_url,
            data=data,
            headers={
                "Content-Length": file_size,
                "Content-Type": file_type,
                "User-Agent": self.user_agent,
            },
            method="POST",
        )
        try:
            upload_resp = urllib.request.urlopen(req)
        except HTTPError as exc:
            raise _from_urllib_http_error(exc, method="POST") from exc
        except TimeoutError as exc:
            raise FulcraTimeoutError(str(exc), url=upload_url, method="POST") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise FulcraTimeoutError(
                    str(exc.reason), url=upload_url, method="POST"
                ) from exc
            raise FulcraRequestError(
                str(exc.reason or exc), url=upload_url, method="POST"
            ) from exc
        except http.client.HTTPException as exc:
            raise FulcraRequestError(str(exc), url=upload_url, method="POST") from exc

        return r

    def download_file(
        self, file_id: str, fulcra_userid: str | None = None
    ) -> http.client.HTTPResponse:
        """download a file and return the file object"""

        params = {}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid

        resp = self.fulcra_api(
            f"/input/v1/file_upload/{file_id}/download",
            query=params,
            return_http_response=True,
        )

        return resp

    def delete_file(self, file_id: str):
        self.fulcra_api(f"/input/v1/file_upload/{file_id}", method="DELETE")

    def restore_file(self, file_id: str):
        return json.loads(
            self.fulcra_api(f"/input/v1/file_upload/{file_id}/restore", method="POST")
        )

    def get_groups(self, subscribed_only: bool = False) -> List[dict]:
        """
        Retrieves a list of data groups.

        By default, returns all public groups plus every group you own,
        public or not.  When `subscribed_only` is True, returns only the
        groups that you have joined; each of these also includes your
        `participant_id` and `joined_at` values.

        Args:
            subscribed_only: When True, return only groups you have joined
                (default: False)

        Returns:
            A list of groups; each is represented by a dict.

        Examples:
                >>> groups = fulcra_client.get_groups(subscribed_only=True)
                >>> groups[0]["title"]
                'My Research Study'
        """
        query = {}
        if subscribed_only:
            query["subscribed_only"] = "true"
        resp = self.fulcra_api("/user/v1/group", query=query)
        return json.loads(resp)

    def get_group(self, group_id: str) -> dict:
        """
        Retrieves the description of a single data group.

        Args:
            group_id: UUID of the group

        Returns:
            The group, represented by a dict.
        """
        resp = self.fulcra_api(f"/user/v1/group/{group_id}")
        return json.loads(resp)

    def create_group(
        self,
        title: str,
        responsible_entity: str,
        description: str,
        *,
        fulcra_data_types: Optional[List[str]] = None,
        group_url: Optional[str] = None,
        time_start: Optional[str | datetime.datetime] = None,
        time_end: Optional[str | datetime.datetime] = None,
        detail_markdown: Optional[str] = None,
        agreement_markdown: Optional[str] = None,
        withdraw_markdown: Optional[str] = None,
        header_image_url: Optional[str] = None,
        preview_image_url: Optional[str] = None,
        friendly_id: Optional[str] = None,
    ) -> dict:
        """
        Creates a new data group that other Fulcra users can join.

        When a participant joins the group, they share read-only access to
        their data (limited to `fulcra_data_types` and the given time range)
        with you until they leave the group.

        Most group parameters are immutable after creation; for example, the group
        owner can't later change the conditions of the data you agreed to share when
        you join.

        A group does not have to collect anything.  Omit `fulcra_data_types`
        and joining shares no data at all, which makes the group a pure
        audience: other users can share their own data with everyone in it by
        naming it in `allowed_group_ids` on `create_datashare`.  Since the
        group's data types are immutable too, such a group can never start
        collecting data later.

        Args:
            title: Title of the group
            responsible_entity: The person or organization responsible for
                the group
            description: Description of the group
            fulcra_data_types: Optional list of Fulcra data types that
                participants will share.  When omitted, participants share
                nothing.
            group_url: Optional URL of the webapp associated with this group
            time_start: Optional start of the shared data time range, as an
                ISO 8601 string or `datetime`.  Must include a timezone offset.
            time_end: Optional end of the shared data time range, as an ISO
                8601 string or `datetime`.  Must include a timezone offset.
            detail_markdown: Optional markdown shown on the group's detail view
            agreement_markdown: Optional markdown shown when a user joins
            withdraw_markdown: Optional markdown shown when a user leaves
            header_image_url: Optional URL of the group's header image
            preview_image_url: Optional URL of the group's preview image
            friendly_id: Optional human-friendly identifier for the group

        Returns:
            The created group, represented by a dict.

        Examples:
                >>> group = fulcra_client.create_group(
                ...     title="Step Challenge",
                ...     responsible_entity="Fulcra Dynamics",
                ...     description="A month-long step challenge.",
                ...     fulcra_data_types=["StepCount"],
                ...     group_url="https://example.com/challenge",
                ... )

            A group that collects nothing, to share data into later:

                >>> group = fulcra_client.create_group(
                ...     title="Research Cohort",
                ...     responsible_entity="Fulcra Dynamics",
                ...     description="Members receive data shared with them.",
                ... )
                >>> group["fulcra_data_types"]
                []
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        group_body = {
            "title": title,
            "is_public": False,
            "responsible_entity": responsible_entity,
            "description": description,
            "time_start": time_start.isoformat() if time_start else None,
            "time_end": time_end.isoformat() if time_end else None,
            # The server requires the key to be present; an empty list is what
            # makes a group that collects nothing.
            "fulcra_data_types": fulcra_data_types or [],
            "group_url": group_url,
            "detail_markdown": detail_markdown,
            "agreement_markdown": agreement_markdown,
            "withdraw_markdown": withdraw_markdown,
            "header_image_url": header_image_url,
            "preview_image_url": preview_image_url,
            "friendly_id": friendly_id,
        }
        resp = self.fulcra_api("/user/v1/group", data=group_body, method="POST")
        return json.loads(resp)["group"]

    def update_group(
        self,
        group_id: str,
        description: Optional[str] = UNSET,
        header_image_url: Optional[str] = UNSET,
        preview_image_url: Optional[str] = UNSET,
        view_description: Optional[dict] = UNSET,
    ) -> dict:
        """
        Updates the editable fields of a group that you own.

        Only the fields listed here can be changed after creation; all other
        group parameters are immutable.  Fields that are not passed are not
        modified.  Passing None explicitly clears the field
        (`header_image_url`, `preview_image_url`, and `view_description`
        only; the server does not allow clearing `description`).

        Args:
            group_id: UUID of the group to update
            description: New description for the group
            header_image_url: New URL of the group's header image, or None
                to clear it
            preview_image_url: New URL of the group's preview image, or None
                to clear it
            view_description: New dict describing the group's view, or None
                to clear it

        Returns:
            The updated group, represented by a dict.

        Examples:
            To change a group's description (other fields are untouched):

            >>> group = fulcra_client.update_group(
            ...     group_id="cf362f80-ef41-4c08-b5e3-b18bd3d1524b",
            ...     description="A month-long step challenge, now with prizes.",
            ... )

            To set a header image and clear the preview image in one call:

            >>> group = fulcra_client.update_group(
            ...     group_id="cf362f80-ef41-4c08-b5e3-b18bd3d1524b",
            ...     header_image_url="https://example.com/header.png",
            ...     preview_image_url=None,
            ... )
            >>> group["preview_image_url"] is None
            True
        """
        group_body = {
            k: v
            for k, v in {
                "description": description,
                "header_image_url": header_image_url,
                "preview_image_url": preview_image_url,
                "view_description": view_description,
            }.items()
            if v is not UNSET
        }
        resp = self.fulcra_api(
            f"/user/v1/group/{group_id}", data=group_body, method="PUT"
        )
        return json.loads(resp)

    def delete_group(self, group_id: str):
        """
        Deletes a group that you own.

        Args:
            group_id: UUID of the group to delete
        """
        self.fulcra_api(f"/user/v1/group/{group_id}", method="DELETE")

    def join_group(self, group_id: str) -> dict:
        """
        Joins a data group as a participant.

        Joining shares read-only access to your data (limited to the group's
        data types and time range) with the group's owner until you leave.
        The owner sees you only as the returned anonymized `participant_id`,
        never your Fulcra UserID.

        Args:
            group_id: UUID of the group to join

        Returns:
            A dict containing the `group_id`, your `participant_id`, and your
            `joined_at` time.
        """
        resp = self.fulcra_api(f"/user/v1/group/{group_id}/membership", method="POST")
        return json.loads(resp)

    def leave_group(self, group_id: str):
        """
        Leaves a data group, revoking the owner's access to your data.

        Args:
            group_id: UUID of the group to leave
        """
        self.fulcra_api(f"/user/v1/group/{group_id}/membership", method="DELETE")

    def get_group_participants(self, group_id: str) -> List[str]:
        """
        Retrieves the participant IDs of a group that you own.

        Participant IDs are anonymized UUIDs that are only meaningful within
        this group; they do not reveal participants' Fulcra UserIDs.

        Args:
            group_id: UUID of the group

        Returns:
            A list of participant ID strings.
        """
        resp = self.fulcra_api(f"/user/v1/group/{group_id}/participants")
        return json.loads(resp)

    def get_group_participant_metadata(
        self, group_id: str, participant_id: str
    ) -> dict:
        """
        Retrieves the metadata object for a participant in a group you own.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group

        Returns:
            The participant's metadata, represented by a dict.
        """
        resp = self.fulcra_api(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata"
        )
        return json.loads(resp)

    def set_group_participant_metadata(
        self, group_id: str, participant_id: str, metadata: dict
    ):
        """
        Replaces the metadata object for a participant in a group you own.

        This overwrites the participant's entire metadata object; to modify
        individual values, use `update_group_participant_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            metadata: The new metadata object
        """
        self.fulcra_api(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata",
            data=metadata,
            method="PUT",
        )

    def update_group_participant_metadata(
        self, group_id: str, participant_id: str, values: dict
    ):
        """
        Updates some values on a participant's metadata in a group you own.

        The given values are merged into the participant's existing metadata
        object; other values are left unchanged.  To replace the entire
        object, use `set_group_participant_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            values: The metadata values to set
        """
        self.fulcra_api(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata",
            data=values,
            method="PATCH",
        )

    def get_group_jwks(self) -> dict:
        """
        Retrieves the group public keys as a JWKS.

        Group webapps can use these keys to validate the participant JWTs
        that Context sends when authenticating requests.

        Requires a valid access token.  (The underlying route defines no
        authentication requirement, but the API gateway currently rejects
        unauthenticated requests.)

        Returns:
            The JWKS, represented by a dict.
        """
        resp = self.fulcra_api("/user/v1/group/.well-known/jwks.json")
        return json.loads(resp)

    def group_participant(
        self, group_id: str, participant_id: str
    ) -> "FulcraGroupParticipant":
        """
        Returns an accessor for the data that a group participant shares
        with you.

        The returned object has the same data-access methods as this client
        (`metric_time_series`, `metric_samples`, `sleep_agg`, ...), scoped to
        the participant's shared data, along with the participant metadata
        operations.

        Args:
            group_id: UUID of a group that you own
            participant_id: Participant ID within the group

        Returns:
            A `FulcraGroupParticipant` accessor.

        Examples:
                >>> for pid in fulcra_client.get_group_participants(group_id):
                ...     participant = fulcra_client.group_participant(group_id, pid)
                ...     df = participant.metric_time_series(
                ...         start_time="2026-07-01T00:00:00Z",
                ...         end_time="2026-07-02T00:00:00Z",
                ...         metric="StepCount",
                ...     )
        """
        return FulcraGroupParticipant(self, group_id, participant_id)


class FulcraGroupParticipant(FulcraDataAccessMixin):
    """
    Accessor for the data that a group participant shares with the group
    owner.

    Obtain an instance via `FulcraAPI.group_participant`.  The data-access
    methods (`metric_time_series`, `metric_samples`, `moment_annotations`,
    `sleep_agg`, ...) have the same parameters and return types as their
    `FulcraAPI` counterparts, but are scoped to the participant's shared
    data; requests outside the group's data types or time range are
    rejected by the server.  The `fulcra_userid` parameter of these methods
    cannot be used here.

    Requests are authenticated by the `FulcraAPI` client that created this
    accessor; only the group's owner can access participant data.
    """

    def __init__(self, client: FulcraAPI, group_id: str, participant_id: str):
        self.client = client
        self.group_id = group_id
        self.participant_id = participant_id

    def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: Optional[dict] = None,
        data: Optional[Union[dict, List[dict]]] = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
    ) -> Any:
        """
        Make an authenticated request to the Fulcra API, using the parent
        client's credentials.
        """
        return self.client.fulcra_api(
            url_path,
            method=method,
            query=query,
            data=data,
            return_http_response=return_http_response,
            content_type=content_type,
        )

    def _v0_data_path(
        self, operation: str, fulcra_userid: Optional[str] = None
    ) -> str:
        """
        Build the request path for a v0 data operation on the participant's
        shared data.

        The data API still spells a group "pool" in its route; that is a
        wire-level name only, and does not appear anywhere in this library's
        interface.
        """
        if fulcra_userid is not None:
            raise ValueError(
                "fulcra_userid cannot be specified when accessing group "
                "participant data"
            )
        return (
            f"/data/v0/pool/{self.group_id}/participant"
            f"/{self.participant_id}/{operation}"
        )

    def _v1_group_params(self, params: Optional[dict]) -> dict:
        """
        Return v1 API query params scoped to the participant's shared data.

        As in `_v0_data_path`, the data API's query parameter for the group is
        still named `pool_id` on the wire.
        """
        params = dict(params) if params else {}
        if params.get("fulcra_userid") is not None:
            raise ValueError(
                "fulcra_userid cannot be specified when accessing group "
                "participant data"
            )
        params["pool_id"] = self.group_id
        params["participant_id"] = self.participant_id
        return params

    def fulcra_v1alpha1_api(
        self, data_class: str, data_type: str, params: Optional[dict] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API, scoped to the participant's shared data.
        """
        return self.client.fulcra_v1alpha1_api(
            data_class, data_type, self._v1_group_params(params)
        )

    def fulcra_v1alpha1_api_path(
        self, path: str, params: Optional[dict[str, str]] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API using a full path, scoped to the
        participant's shared data.
        """
        return self.client.fulcra_v1alpha1_api_path(path, self._v1_group_params(params))

    def get_metadata(self) -> dict:
        """
        Retrieves this participant's metadata object.

        Returns:
            The participant's metadata, represented by a dict.
        """
        return self.client.get_group_participant_metadata(
            self.group_id, self.participant_id
        )

    def set_metadata(self, metadata: dict):
        """
        Replaces this participant's entire metadata object.

        To modify individual values instead, use `update_metadata`.

        Args:
            metadata: The new metadata object
        """
        self.client.set_group_participant_metadata(
            self.group_id, self.participant_id, metadata
        )

    def update_metadata(self, values: dict):
        """
        Updates some values on this participant's metadata.

        The given values are merged into the existing metadata object; other
        values are left unchanged.  To replace the entire object, use
        `set_metadata`.

        Args:
            values: The metadata values to set
        """
        self.client.update_group_participant_metadata(
            self.group_id, self.participant_id, values
        )
