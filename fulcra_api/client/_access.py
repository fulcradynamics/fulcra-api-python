"""The data-access operations shared by the client and group participants."""

import datetime
import io
import json
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union

from ._common import (
    _import_pandas,
    _parse_ndjson,
)
from ._namespace import operation
from ._transport import Request, Steps

if TYPE_CHECKING:
    import pandas as pd


class FulcraDataAccessMixin:
    """
    The data-access operations (v0 endpoints and v1alpha1 annotation
    readers), written once as `Steps` (see `_namespace.operation`).

    These methods are available on `FulcraAPI` and `AsyncFulcraAPI` (to
    access your own data, or another user's shared data via the
    `fulcra_userid` parameter) and on `FulcraGroupParticipant` (to access
    the data that a group participant shares with you).  Subclasses choose
    the data source that requests are made against by implementing
    `_v0_data_path` and `_v1alpha1_query`.

    The methods returning a pandas DataFrame are in `FulcraDataFrameMixin`,
    which the asynchronous client doesn't have.
    """

    def _v0_data_path(self, operation: str, fulcra_userid: Optional[str] = None) -> str:
        """
        Build the request path for a v0 data operation.
        """
        raise NotImplementedError

    def _v1alpha1_query(self, params: Optional[dict]) -> Optional[dict]:
        """
        The query parameters of a v1alpha1 data request.
        """
        raise NotImplementedError

    @operation
    def apple_workouts(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("apple_workouts", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def metric_samples(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("metric_samples", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def gmaps_location_updates(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_source_id: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            self._v0_data_path("gmaps_location_updates", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def apple_location_updates(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("apple_location_updates", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def apple_location_visits(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("apple_location_visits", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def metric_time_series_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        metric: str,
        sample_rate: float = 60,
        replace_nulls: Optional[bool] = False,
        fulcra_userid: Optional[str] = None,
        calculations: Optional[list[str]] = None,
    ) -> Steps[List[Dict[str, Any]]]:
        """
        Like `metric_time_series`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = yield from self._metric_time_series(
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
    ) -> Steps[bytes]:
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

        response = yield Request(
            self._v0_data_path("metric_time_series", fulcra_userid), query=params
        )
        return response.content

    @operation
    def location_time_series(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        change_meters: Optional[float] = None,
        sample_rate: int = 900,
        look_back: int = 14400,
        reverse_geocode: bool = False,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("location_time_series", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def location_at_time(
        self,
        time: Union[str, datetime.datetime],
        window_size: int = 14400,
        include_after: bool = False,
        reverse_geocode: bool = False,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            self._v0_data_path("location_at_time", fulcra_userid), query=params
        )
        return json.loads(response.content)

    @operation
    def sleep_cycles_rows(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        cycle_gap: Optional[str] = None,
        stages: Optional[List[int]] = None,
        gap_stages: Optional[List[int]] = None,
        clip_to_range: Optional[bool] = True,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict[str, Any]]]:
        """
        Like `sleep_cycles`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = yield from self._sleep_cycles(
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
    ) -> Steps[bytes]:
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

        response = yield Request(
            self._v0_data_path("sleep_cycles", fulcra_userid), query=params
        )
        return response.content

    @operation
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
    ) -> Steps[List[Dict[str, Any]]]:
        """
        Like `sleep_stages`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = yield from self._sleep_stages(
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
    ) -> Steps[bytes]:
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

        response = yield Request(
            self._v0_data_path("sleep_stages", fulcra_userid), query=params
        )
        return response.content

    @operation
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
    ) -> Steps[List[Dict[str, Any]]]:
        """
        Like `sleep_agg`, but returns the rows as a list of dicts, so it
        works without the optional pandas dependencies.
        """
        resp = yield from self._sleep_agg(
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
    ) -> Steps[bytes]:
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

        response = yield Request(
            self._v0_data_path("sleep_agg", fulcra_userid), query=params
        )
        return response.content

    @operation
    def moment_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            "/data/v1alpha1/event/MomentAnnotation", query=self._v1alpha1_query(params)
        )
        return json.loads(response.content)

    @operation
    def duration_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            "/data/v1alpha1/event/DurationAnnotation",
            query=self._v1alpha1_query(params),
        )
        return json.loads(response.content)

    @operation
    def boolean_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            "/data/v1alpha1/metric/BooleanAnnotation",
            query=self._v1alpha1_query(params),
        )
        return json.loads(response.content)

    @operation
    def numeric_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            "/data/v1alpha1/metric/NumericAnnotation",
            query=self._v1alpha1_query(params),
        )
        return json.loads(response.content)

    @operation
    def scale_annotations(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        source: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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

        response = yield Request(
            "/data/v1alpha1/metric/ScaleAnnotation", query=self._v1alpha1_query(params)
        )
        return json.loads(response.content)


class FulcraDataFrameMixin(FulcraDataAccessMixin):
    """
    The data-access operations, plus those that return a pandas DataFrame
    (and need the optional pandas dependencies): for `FulcraAPI` and
    `FulcraGroupParticipant`, but not `AsyncFulcraAPI`. Each DataFrame method
    has a ``_rows`` counterpart that returns plain dicts on every client.
    """

    def _run(self, steps: Steps[Any]) -> Any:
        raise NotImplementedError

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
        resp = self._run(
            self._metric_time_series(
                start_time=start_time,
                end_time=end_time,
                metric=metric,
                sample_rate=sample_rate,
                replace_nulls=replace_nulls,
                fulcra_userid=fulcra_userid,
                calculations=calculations,
                output="arrow",
            )
        )
        return pd.read_feather(io.BytesIO(resp)).set_index("time")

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
        resp = self._run(
            self._sleep_cycles(
                start_time=start_time,
                end_time=end_time,
                cycle_gap=cycle_gap,
                stages=stages,
                gap_stages=gap_stages,
                clip_to_range=clip_to_range,
                fulcra_userid=fulcra_userid,
                output="arrow",
            )
        )
        return pd.read_feather(io.BytesIO(resp))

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
        resp = self._run(
            self._sleep_stages(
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
        )
        return pd.read_feather(io.BytesIO(resp))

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
        resp = self._run(
            self._sleep_agg(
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
        )
        return pd.read_feather(io.BytesIO(resp))
