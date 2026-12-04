"""The data type catalog: ``client.catalog``."""

import json
from typing import Dict, List, Optional

from ..exceptions import FulcraAPIError
from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


class Catalog(Namespace[C]):
    """The data types the user can query or record, and their schemas."""

    @operation
    def metrics(self) -> Steps[List[Dict]]:
        """
        Gets the list of time-series metrics that are available for this user.
        These metrics can be passed to the `metric_time_series` function.

        Returns:
            The metrics, including descriptions.

        Examples:

                >>> metrics = fulcra_client.catalog.metrics()
                >>> metrics[0]
                {'name': 'AFibBurden', 'description': "A discrete measure of the percentage of time that the user's heart shows signs\n    of atrial fibrillation (AFib) during a given monitoring period.", 'unit': 'percent', 'is_time_series': True, 'metric_kind': 'discrete', 'value_column': 'afib_burden'}
                >>> metrics[1]
                {'name': 'ActiveCaloriesBurned', 'description': 'A cumulative measure of the amount of active energy the user has burned.', 'unit': 'cal', 'is_time_series': True, 'metric_kind': 'cumulative', 'value_column': 'active_calories_burned'}
        """
        response = yield Request("/data/v0/metrics_catalog")
        return json.loads(response.content)

    @operation
    def list(
        self,
        data_type: Optional[str] = None,
        category: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
        """
        The v1 catalog: the data types the user can query or record (their
        own, and those shared with them).

        Params:
            data_type: Only entries for this data type.
            category: Only entries in this category.
            fulcra_userid: Only entries belonging to this user.

        Returns:
            The catalog entries.
        """
        params = {}
        if data_type:
            params["data_type"] = data_type
        if category:
            params["category"] = category
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request("/data/v1/catalog", query=params)
        return json.loads(response.content)

    @operation
    def get(
        self,
        data_type: str,
        api_version: str,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[Dict]:
        """
        Get catalog entry for a specific data type and API version, including schema.

        Params:
            data_type: The Fulcra data type ID
            api_version: API version (e.g., "v1", "v1alpha1")
            fulcra_userid: Optional Fulcra user ID to filter by

        Returns:
            Dictionary containing catalog entry with schema included

        Example:
            entry = client.catalog.get("NumericAnnotation", "v1alpha1")
            schema = entry.get("record_spec", {}).get("schema")
        """
        params = {}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request(
            f"/data/v1/catalog/{data_type}/{api_version}", query=params
        )
        return json.loads(response.content)

    @operation
    def schema(
        self,
        data_type: str,
        api_version: str,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[Dict]:
        """
        Get the JSON schema for a specific data type and API version.

        Params:
            data_type: The Fulcra data type ID
            api_version: API version (e.g., "v1", "v1alpha1")
            fulcra_userid: Optional Fulcra user ID for the data type

        Returns:
            Dictionary containing the JSON schema

        Raises:
            FulcraAPIError: If schema cannot be fetched (e.g., 404 if not found)

        Example:
            schema = client.catalog.schema("NumericAnnotation", "v1alpha1")
            required_fields = schema.get("required", [])
        """
        params = {}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request(
            f"/data/v1/catalog/{data_type}/{api_version}/schema", query=params
        )
        return json.loads(response.content)

    @operation
    def resolve(
        self,
        data_type: str,
        api_version: Optional[str] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
                entry = yield from Catalog.get.steps(
                    self, data_type, api_version, fulcra_userid
                )
                return [entry]
            data_types = yield from Catalog.list.steps(
                self, data_type=data_type, fulcra_userid=fulcra_userid
            )
        except FulcraAPIError as exc:
            if exc.status_code == 404:
                raise ValueError(f"Type not found {' '.join(error_info)}")
            raise

        if api_version is not None:
            data_types = [dt for dt in data_types if dt["api_version"] == api_version]

        # Default to the authenticated user ID if None is specified
        user_ids = {dt["fulcra_userid"] for dt in data_types}
        if fulcra_userid is None and len(user_ids) > 1:
            authenticated_user_id = self._client.get_fulcra_userid()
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

    @operation
    def annotations(self, fulcra_userid: Optional[str] = None) -> Steps[List[Dict]]:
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
        """
        params = {}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request("/user/v1alpha1/annotation", query=params)
        return json.loads(response.content)
