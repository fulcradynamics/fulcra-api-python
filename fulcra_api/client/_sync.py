"""The synchronous Fulcra API client."""

import datetime
import io
import time
from typing import Any, Dict, List, Optional, Tuple, TypeVar, Union

import httpx
import jsonschema
from typing_extensions import deprecated

from ..exceptions import (
    FulcraAuthError,
)
from ..oidc import DEVICE_CODE_GRANT, FormPost, Sleep
from ._access import FulcraDataFrameMixin
from ._base import FulcraAPIBase
from ._common import (
    DEFAULT_TIMEOUT,
    UNSET,
)
from ._files import FileDownload
from ._group_participant import FulcraGroupParticipant
from ._transport import (
    Login,
    PreparedRequest,
    Request,
    Steps,
    Upload,
    check_response,
    single,
    transport_error,
)

_T = TypeVar("_T")


class FulcraAPI(FulcraAPIBase, FulcraDataFrameMixin):
    """
    The main class for making Fulcra API functions.

    This contains functions for authorizing a token, authenticating HTTP requests,
    making calls, and loading data.
    """

    http_client: httpx.Client

    def _default_http_client(self) -> httpx.Client:
        return httpx.Client(timeout=DEFAULT_TIMEOUT, follow_redirects=True)

    def _run(self, steps: Steps[_T]) -> _T:
        """
        Perform an API method's steps (see `Steps`) and return its result.

        Each failed request's error is thrown into the steps, which can handle
        it or let it propagate.
        """
        response: Any = None  # None for Sleep and Login
        error: Optional[Exception] = None
        while True:
            try:
                step = steps.throw(error) if error is not None else steps.send(response)
            except StopIteration as done:
                return done.value
            response, error = None, None
            if isinstance(step, Sleep):
                time.sleep(step.seconds)
                continue
            try:
                if isinstance(step, Login):
                    self._commit_login(step.credentials)
                else:
                    response = self._perform(step)
            except Exception as exc:
                error = exc

    def _perform(self, step: Union[Request, Upload, FormPost]) -> httpx.Response:
        """Send one request, refreshing the token as needed, and check it."""
        if isinstance(step, FormPost):
            return self._post_form(step)
        if isinstance(step, Upload):
            response = self._send(self._prepare_upload(step))
        else:
            login_generation = self._login_generation
            # Refresh our access token if it's expired or about to be
            if step.authenticated:
                self.refresh_if_expiring()
            prepared = self._prepare(step, login_generation)
            response = self._send(prepared, step.stream)
            if (
                response.status_code == 401
                and step.authenticated
                and self._can_retry_unauthorized()
            ):
                # The server rejected a token we believed was valid (e.g. a
                # wrong local clock): refresh it and try once more.
                response.close()
                with self._sync_refresh_lock:
                    if (
                        self._login_generation == login_generation
                        and prepared.headers["Authorization"]
                        == f"Bearer {self._logged_in().access_token}"
                    ):
                        self._refresh_credentials()
                response = self._send(
                    self._prepare(step, login_generation), step.stream
                )
            if step.stream and not response.is_success:
                # Read the body, for the FulcraAPIError. Not only 4xx and 5xx:
                # check_response also refuses a redirect that wasn't followed.
                try:
                    response.read()
                except httpx.RequestError as exc:
                    raise transport_error(
                        exc, str(response.request.url), response.request.method
                    ) from exc
                finally:
                    response.close()
        check_response(response)
        return response

    def _send(self, prepared: PreparedRequest, stream: bool = False) -> httpx.Response:
        try:
            if stream:
                request = self.http_client.build_request(**prepared.build_kwargs())
                return self.http_client.send(
                    request, stream=True, follow_redirects=prepared.follow_redirects
                )
            return self.http_client.request(**prepared.send_kwargs())
        except httpx.RequestError as exc:
            raise transport_error(exc, prepared.url, prepared.method) from exc

    def _post_form(self, step: FormPost) -> httpx.Response:
        try:
            response = self.http_client.request(
                **self.oidc.form_request(step.url, step.form)
            )
        except httpx.RequestError as exc:
            raise transport_error(exc, step.url, "POST") from exc
        self.oidc.check_form_response(response)
        return response

    @deprecated(
        "FulcraAPI.get_token() is deprecated; use FulcraAPI.authorize() instead."
    )
    def get_token(
        self, device_code: str
    ) -> Tuple[Optional[str], Optional[datetime.datetime], Optional[str]]:
        """
        Deprecated:
            Use `FulcraAPI.authorize()` instead.

        Deprecated. Polls for an access token using a device code.
        Used by the device authorization flow.
        """

        try:
            creds = self._run(
                self.oidc.token_steps(DEVICE_CODE_GRANT, {"device_code": device_code})
            )
            return (
                creds.access_token,
                creds.access_token_expiration,
                creds.refresh_token,
            )
        except Exception:
            return (None, None, None)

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
        before = self._logged_in()
        with self._sync_refresh_lock:
            if self.fulcra_credentials is before:
                self._refresh_credentials()

    def _refresh_credentials(self) -> None:
        """Refresh with the client's refresh lock already held."""
        if self.credentials_store is None:
            self._exchange_refresh_token()
            return

        held_token = self._logged_in().access_token
        with self.credentials_store.lock():
            if self._adopt_stored_credentials(
                self.credentials_store.load(), held_token
            ):
                return
            self._exchange_refresh_token()
            self.credentials_store.save(self._logged_in())

    def _exchange_refresh_token(self):
        before = self._logged_in()
        refreshed = self.oidc.refresh_credentials(before)
        self._accept_refreshed_credentials(before, refreshed)

    def refresh_if_expiring(self):
        """
        Refresh the access token if it expires within `REFRESH_LEEWAY`.

        A failed refresh is raised only if the token has actually expired;
        until then the current token is still worth sending.
        """
        if not self._should_refresh_before_request():
            return
        with self._sync_refresh_lock:
            # Another request may have refreshed it while this one waited.
            if not self._should_refresh_before_request():
                return
            try:
                self._refresh_credentials()
            except FulcraAuthError:
                if self._logged_in().is_expired():
                    raise

    def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: dict[str, Any] | None = None,
        data: dict | List[dict] | None = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
        authenticated: bool = True,
    ) -> bytes | httpx.Response:
        """
        Make a call to the given url path (e.g. `/v0/data/metric_time_series?...`)
        with the specified access token.

        Params:
            url_path: The path of the URL to use (e.g. `"/v0/data/..."`)
            method: The HTTP method for the request (Default: GET)
            query: Key/value pairs of query params
            data: Dictionary or list of dictionaries to send as request body
            return_http_response: Return an `httpx.Response` object instead of bytes (default: False)
            content_type: Content-Type header (default: "application/json")
            authenticated: When False, make the request without credentials.
                Only valid for public endpoints. (default: True)

        Returns:
            The raw response data (as bytes), or an `httpx.Response` when
            `return_http_response` is True.  Raises a `FulcraHTTPError` on failure.
        """

        request = Request(
            url_path,
            method=method,
            query=query,
            data=data,
            content_type=content_type,
            authenticated=authenticated,
        )
        if return_http_response:
            return self._run(single(request, lambda response: response))
        return self._run(single(request))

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

    @deprecated(
        "FulcraAPI.fulcra_v1_records() is deprecated; use FulcraAPI.records.query() instead."
    )
    def fulcra_v1_records(
        self, query: str, fulcra_userid: Optional[str] = None
    ) -> bytes:
        """
        Deprecated:
            Use `FulcraAPI.records.query()` instead.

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
        return self.records.query(query, fulcra_userid)

    @deprecated(
        "FulcraAPI.metrics_catalog() is deprecated; use FulcraAPI.catalog.metrics() instead."
    )
    def metrics_catalog(
        self,
    ) -> List[Dict]:
        """
        Deprecated:
            Use `FulcraAPI.catalog.metrics()` instead.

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
        return self.catalog.metrics()

    @deprecated(
        "FulcraAPI.v1_catalog() is deprecated; use FulcraAPI.catalog.list() instead."
    )
    def v1_catalog(
        self,
        data_type: str | None = None,
        category: str | None = None,
        fulcra_userid: str | None = None,
    ) -> List[Dict]:
        """
        Deprecated:
            Use `FulcraAPI.catalog.list()` instead.
        """
        return self.catalog.list(
            data_type=data_type, category=category, fulcra_userid=fulcra_userid
        )

    @deprecated(
        "FulcraAPI.v1_catalog_data_type() is deprecated; use FulcraAPI.catalog.get() instead."
    )
    def v1_catalog_data_type(
        self,
        data_type: str,
        api_version: str,
        fulcra_userid: str | None = None,
    ) -> Dict:
        """
        Deprecated:
            Use `FulcraAPI.catalog.get()` instead.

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
        return self.catalog.get(data_type, api_version, fulcra_userid)

    @deprecated(
        "FulcraAPI.v1_catalog_schema() is deprecated; use FulcraAPI.catalog.schema() instead."
    )
    def v1_catalog_schema(
        self, data_type: str, api_version: str, fulcra_userid: str | None = None
    ) -> Dict:
        """
        Deprecated:
            Use `FulcraAPI.catalog.schema()` instead.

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
        return self.catalog.schema(data_type, api_version, fulcra_userid)

    @deprecated(
        "FulcraAPI.resolve_data_type() is deprecated; use FulcraAPI.catalog.resolve() instead."
    )
    def resolve_data_type(
        self,
        data_type: str,
        api_version: str | None = None,
        fulcra_userid: str | None = None,
    ) -> List[Dict]:
        """
        Deprecated:
            Use `FulcraAPI.catalog.resolve()` instead.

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
        return self.catalog.resolve(data_type, api_version, fulcra_userid)

    @deprecated(
        "FulcraAPI.create_datashare() is deprecated; use FulcraAPI.shares.create() instead."
    )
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
        Deprecated:
            Use `FulcraAPI.shares.create()` instead.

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
        return self.shares.create(
            datashare_name,
            fulcra_data_types,
            allowed_user_ids,
            share_all_data,
            time_start,
            time_end,
            allowed_group_ids,
        )

    @deprecated(
        "FulcraAPI.update_datashare() is deprecated; use FulcraAPI.shares.update() instead."
    )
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
        Deprecated:
            Use `FulcraAPI.shares.update()` instead.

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
        return self.shares.update(
            datashare_id,
            datashare_name,
            fulcra_data_types,
            allowed_user_ids,
            share_all_data,
            time_start,
            time_end,
            allowed_group_ids,
        )

    @deprecated(
        "FulcraAPI.get_datashares() is deprecated; use FulcraAPI.shares.list_outgoing() instead."
    )
    def get_datashares(self) -> List[dict]:
        """
        Deprecated:
            Use `FulcraAPI.shares.list_outgoing()` instead.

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
        return self.shares.list_outgoing()

    @deprecated(
        "FulcraAPI.get_datashare() is deprecated; use FulcraAPI.shares.get() instead."
    )
    def get_datashare(self, datashare_id: str) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.shares.get()` instead.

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
        return self.shares.get(datashare_id)

    @deprecated(
        "FulcraAPI.delete_datashare() is deprecated; use FulcraAPI.shares.delete() instead."
    )
    def delete_datashare(self, datashare_id: str):
        """
        Deprecated:
            Use `FulcraAPI.shares.delete()` instead.

        Deletes a datashare that you created, revoking every grant it confers.

        Args:
            datashare_id: UUID of the datashare to delete

        Examples:
                >>> fulcra_client.delete_datashare("cf362f80-ef41-4c08-b5e3-b18bd3d1524b")
        """
        self.shares.delete(datashare_id)

    @deprecated(
        "FulcraAPI.get_shared_datasets() is deprecated; use FulcraAPI.shares.list_incoming() instead."
    )
    def get_shared_datasets(self) -> List[Dict]:
        """
        Deprecated:
            Use `FulcraAPI.shares.list_incoming()` instead.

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
        return self.shares.list_incoming()

    @deprecated(
        "FulcraAPI.delete_dataset_permission() is deprecated; use FulcraAPI.shares.leave() instead."
    )
    def delete_dataset_permission(self, grant_id: str):
        """
        Deprecated:
            Use `FulcraAPI.shares.leave()` instead.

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
        self.shares.leave(grant_id)

    @deprecated(
        "FulcraAPI.list_shared_data_types() is deprecated; use FulcraAPI.shares.shared_data_types() instead."
    )
    def list_shared_data_types(
        self,
        fulcra_userid: str,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.shares.shared_data_types()` instead.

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
        return self.shares.shared_data_types(fulcra_userid, start_time, end_time)

    @deprecated(
        "FulcraAPI.get_user_info() is deprecated; use FulcraAPI.user.info() instead."
    )
    def get_user_info(self) -> Dict:
        """
        Deprecated:
            Use `FulcraAPI.user.info()` instead.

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
        return self.user.info()

    @deprecated(
        "FulcraAPI.update_user_preferences() is deprecated; use FulcraAPI.user.update_preferences() instead."
    )
    def update_user_preferences(self, prefs: Dict):
        """
        Deprecated:
            Use `FulcraAPI.user.update_preferences()` instead.
        """
        return self.user.update_preferences(prefs)

    @deprecated(
        "FulcraAPI.annotations_catalog() is deprecated; use FulcraAPI.catalog.annotations() instead."
    )
    def annotations_catalog(
        self,
        fulcra_userid: Optional[str] = None,
    ) -> List[Dict]:
        """
        Deprecated:
            Use `FulcraAPI.catalog.annotations()` instead.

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
        return self.catalog.annotations(fulcra_userid)

    @deprecated(
        "FulcraAPI.get_tag_by_name() is deprecated; use FulcraAPI.tags.get_by_name() instead."
    )
    def get_tag_by_name(self, name: str) -> dict[str, str]:
        """
        Deprecated:
            Use `FulcraAPI.tags.get_by_name()` instead.

        Retrieves a user defined tag by name.

        Requires a valid access token.

        Returns:
            A user-defined tag represented by a dict.

        """
        return self.tags.get_by_name(name)

    @deprecated(
        "FulcraAPI.get_tag_by_id() is deprecated; use FulcraAPI.tags.get_by_id() instead."
    )
    def get_tag_by_id(self, tag_id: str) -> dict[str, str]:
        """
        Deprecated:
            Use `FulcraAPI.tags.get_by_id()` instead.

        Retrieves a user defined tag by ID.

        Requires a valid access token.

        Returns:
            A user-defined tag represented by a dict.

        """
        return self.tags.get_by_id(tag_id)

    @deprecated(
        "FulcraAPI.create_tag() is deprecated; use FulcraAPI.tags.create() instead."
    )
    def create_tag(self, tag_name: str) -> dict[str, str]:
        """
        Deprecated:
            Use `FulcraAPI.tags.create()` instead.

        Creates a user defined tag.

        Requires a valid access token.

        Returns:
            The created tag; represented by a dict.

        """
        return self.tags.create(tag_name)

    @deprecated(
        "FulcraAPI.create_tags() is deprecated; use FulcraAPI.tags.create_many() instead."
    )
    def create_tags(self, tag_names: list[str]) -> list[dict[str, str]]:
        """
        Deprecated:
            Use `FulcraAPI.tags.create_many()` instead.

        Creates a batch of user defined tags.

        If a tag already exist, the existing tag is returned.

        Requires a valid access token.

        Returns:
            The created tag; represented by a dict.

        """
        return self.tags.create_many(tag_names)

    @deprecated(
        "FulcraAPI.delete_tag() is deprecated; use FulcraAPI.tags.delete() instead."
    )
    def delete_tag(self, tag_id: str):
        """
        Deprecated:
            Use `FulcraAPI.tags.delete()` instead.

        Soft-deletes a user-defined tag by ID.

        Requires a valid access token.
        """
        self.tags.delete(tag_id)

    @deprecated(
        "FulcraAPI.create_annotation() is deprecated; use FulcraAPI.data_types.create_annotation() instead."
    )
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
        """
        Deprecated:
            Use `FulcraAPI.data_types.create_annotation()` instead.
        """
        return self.data_types.create_annotation(
            annotation_type,
            name,
            description,
            tags,
            metric_kind,
            value,
            unit,
            scale_labels,
        )

    @deprecated(
        "FulcraAPI.delete_annotation() is deprecated; use FulcraAPI.data_types.delete_annotation() instead."
    )
    def delete_annotation(self, annotation_id: str):
        """
        Deprecated:
            Use `FulcraAPI.data_types.delete_annotation()` instead.

        Soft-deletes a user-defined annotation by ID.

        Requires a valid access token.
        """
        self.data_types.delete_annotation(annotation_id)

    @deprecated(
        "FulcraAPI.restore_annotation() is deprecated; use FulcraAPI.data_types.restore_annotation() instead."
    )
    def restore_annotation(self, annotation_id: str):
        """
        Deprecated:
            Use `FulcraAPI.data_types.restore_annotation()` instead.

        Restore a soft-deleted user-defined annotation by ID.

        Requires a valid access token.
        """
        return self.data_types.restore_annotation(annotation_id)

    @deprecated(
        "FulcraAPI.get_webhooks() is deprecated; use FulcraAPI.webhooks.list() instead."
    )
    def get_webhooks(self) -> list[dict]:
        """
        List the authenticated user's webhook subscriptions (without secrets).

        Deprecated:
            Use `FulcraAPI.webhooks.list()` instead.
        """
        return self.webhooks.list()

    @deprecated(
        "FulcraAPI.get_webhook_events() is deprecated; use FulcraAPI.webhooks.events() instead."
    )
    def get_webhook_events(self) -> list[dict]:
        """
        List subscribable events and JSON Schemas for their filter arguments.

        Deprecated:
            Use `FulcraAPI.webhooks.events()` instead.
        """
        return self.webhooks.events()

    @deprecated(
        "FulcraAPI.create_webhook() is deprecated; use FulcraAPI.webhooks.create() instead."
    )
    def create_webhook(self, body: dict) -> dict:
        """Create or refresh a subscription, returning its effective signing secret.

        Deprecated:
            Use `FulcraAPI.webhooks.create()` instead.

        The body contains url, event, and optional arguments, delivery_format,
        expires_at, and secret. If secret is omitted, generate one securely.
        Creating the same URL/event/arguments refreshes the subscription and
        replaces its secret. Save the result: subsequent reads omit the secret.
        """
        return self.webhooks.create(body)

    @deprecated(
        "FulcraAPI.update_webhook() is deprecated; use FulcraAPI.webhooks.update() instead."
    )
    def update_webhook(self, webhook_id: str, body: dict) -> dict:
        """Update secret, delivery_format, or expires_at; omitted fields stay unchanged.

        Deprecated:
            Use `FulcraAPI.webhooks.update()` instead.

        An explicit expires_at=None removes expiry. The returned subscription
        does not include the secret.
        """
        return self.webhooks.update(webhook_id, body)

    @deprecated(
        "FulcraAPI.rotate_webhook_secret() is deprecated; use FulcraAPI.webhooks.rotate_secret() instead."
    )
    def rotate_webhook_secret(self, webhook_id: str) -> dict:
        """Generate and set a signing secret, returning it with the subscription.

        Deprecated:
            Use `FulcraAPI.webhooks.rotate_secret()` instead.

        Update the receiving endpoint to use the returned secret for signature
        verification. All other subscription fields are left unchanged.
        """
        return self.webhooks.rotate_secret(webhook_id)

    @deprecated(
        "FulcraAPI.delete_webhook() is deprecated; use FulcraAPI.webhooks.delete() instead."
    )
    def delete_webhook(self, webhook_id: str) -> None:
        """
        Permanently delete a webhook subscription.

        Deprecated:
            Use `FulcraAPI.webhooks.delete()` instead.
        """
        self.webhooks.delete(webhook_id)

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
        return self._run(self.data_types._post_v1(base_type, body))

    @deprecated(
        "FulcraAPI.update_data_type() is deprecated; use FulcraAPI.data_types.update() instead."
    )
    def update_data_type(self, base_type: str, data_type_id: str, body: dict) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.data_types.update()` instead.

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
        return self.data_types.update(base_type, data_type_id, body)

    @deprecated(
        "FulcraAPI.record_data_type() is deprecated; use FulcraAPI.records.upload() instead."
    )
    def record_data_type(
        self,
        data_type: str,
        records: List[dict],
        api_version: str,
        *,
        delivery: str | None = None,
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.records.upload()` instead.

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
        return self.records.upload(data_type, records, api_version, delivery=delivery)

    @deprecated(
        "FulcraAPI.validate_records() is deprecated; use FulcraAPI.records.validate() instead."
    )
    def validate_records(
        self,
        data_type: str,
        records: List[dict],
        api_version: str = "v1alpha1",
        *,
        allow_unknown_fields: bool = False,
    ) -> list[tuple[int, str, jsonschema.ValidationError]]:
        """
        Deprecated:
            Use `FulcraAPI.records.validate()` instead.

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
        return self.records.validate(
            data_type, records, api_version, allow_unknown_fields=allow_unknown_fields
        )

    @deprecated(
        "FulcraAPI.list_files() is deprecated; use FulcraAPI.files.list() instead."
    )
    def list_files(
        self,
        path: str = "/",
        state: str = "uploaded",
        fulcra_userid: str | None = None,
        base_name: str | None = None,
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.files.list()` instead.
        """
        return self.files.list(path, state, fulcra_userid, base_name)

    @deprecated(
        "FulcraAPI.get_file_by_version() is deprecated; use FulcraAPI.files.get_version() instead."
    )
    def get_file_by_version(
        self, version_id: str, fulcra_userid: str | None = None
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.files.get_version()` instead.
        """
        return self.files.get_version(version_id, fulcra_userid)

    @deprecated(
        "FulcraAPI.resolve_filepath() is deprecated; use FulcraAPI.files.resolve() instead."
    )
    def resolve_filepath(
        self,
        filepath: str,
        all_versions: bool = False,
        fulcra_userid: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict]:
        """
        Take a fully qualified file path and resolve it to the resource definition

        Deprecated:
            Use `FulcraAPI.files.resolve()` instead.
        """
        return self.files.resolve(
            filepath, all_versions, fulcra_userid, include_deleted
        )

    @deprecated(
        "FulcraAPI.upload_file() is deprecated; use FulcraAPI.files.upload() instead."
    )
    def upload_file(
        self, data: io.BufferedReader, file_type: str, file_size: int, filepath: str
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.files.upload()` instead.
        """
        return self.files.upload(data, file_type, file_size, filepath)

    @deprecated(
        "FulcraAPI.download_file() is deprecated; use FulcraAPI.files.download() instead."
    )
    def download_file(
        self, file_id: str, fulcra_userid: str | None = None
    ) -> FileDownload:
        """
        Download a file, as a file object read as it arrives (see
        `Files.download`). Close it when done.

        Deprecated:
            Use `FulcraAPI.files.download()` instead.
        """
        return self.files.download(file_id, fulcra_userid)

    @deprecated(
        "FulcraAPI.delete_file() is deprecated; use FulcraAPI.files.delete() instead."
    )
    def delete_file(self, file_id: str):
        """
        Deprecated:
            Use `FulcraAPI.files.delete()` instead.
        """
        self.files.delete(file_id)

    @deprecated(
        "FulcraAPI.restore_file() is deprecated; use FulcraAPI.files.restore() instead."
    )
    def restore_file(self, file_id: str):
        """
        Deprecated:
            Use `FulcraAPI.files.restore()` instead.
        """
        return self.files.restore(file_id)

    @deprecated(
        "FulcraAPI.get_groups() is deprecated; use FulcraAPI.groups.list() instead."
    )
    def get_groups(self, subscribed_only: bool = False) -> List[dict]:
        """
        Deprecated:
            Use `FulcraAPI.groups.list()` instead.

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
        return self.groups.list(subscribed_only)

    @deprecated(
        "FulcraAPI.get_group() is deprecated; use FulcraAPI.groups.get() instead."
    )
    def get_group(self, group_id: str) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.groups.get()` instead.

        Retrieves the description of a single data group.

        Args:
            group_id: UUID of the group

        Returns:
            The group, represented by a dict.
        """
        return self.groups.get(group_id)

    @deprecated(
        "FulcraAPI.create_group() is deprecated; use FulcraAPI.groups.create() instead."
    )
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
        Deprecated:
            Use `FulcraAPI.groups.create()` instead.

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
        return self.groups.create(
            title,
            responsible_entity,
            description,
            fulcra_data_types=fulcra_data_types,
            group_url=group_url,
            time_start=time_start,
            time_end=time_end,
            detail_markdown=detail_markdown,
            agreement_markdown=agreement_markdown,
            withdraw_markdown=withdraw_markdown,
            header_image_url=header_image_url,
            preview_image_url=preview_image_url,
            friendly_id=friendly_id,
        )

    @deprecated(
        "FulcraAPI.update_group() is deprecated; use FulcraAPI.groups.update() instead."
    )
    def update_group(
        self,
        group_id: str,
        description: Optional[str] = UNSET,
        header_image_url: Optional[str] = UNSET,
        preview_image_url: Optional[str] = UNSET,
        view_description: Optional[dict] = UNSET,
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.groups.update()` instead.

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
        return self.groups.update(
            group_id, description, header_image_url, preview_image_url, view_description
        )

    @deprecated(
        "FulcraAPI.delete_group() is deprecated; use FulcraAPI.groups.delete() instead."
    )
    def delete_group(self, group_id: str):
        """
        Deprecated:
            Use `FulcraAPI.groups.delete()` instead.

        Deletes a group that you own.

        Args:
            group_id: UUID of the group to delete
        """
        self.groups.delete(group_id)

    @deprecated(
        "FulcraAPI.join_group() is deprecated; use FulcraAPI.groups.join() instead."
    )
    def join_group(self, group_id: str) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.groups.join()` instead.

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
        return self.groups.join(group_id)

    @deprecated(
        "FulcraAPI.leave_group() is deprecated; use FulcraAPI.groups.leave() instead."
    )
    def leave_group(self, group_id: str):
        """
        Deprecated:
            Use `FulcraAPI.groups.leave()` instead.

        Leaves a data group, revoking the owner's access to your data.

        Args:
            group_id: UUID of the group to leave
        """
        self.groups.leave(group_id)

    @deprecated(
        "FulcraAPI.get_group_participants() is deprecated; use FulcraAPI.groups.participants() instead."
    )
    def get_group_participants(self, group_id: str) -> List[str]:
        """
        Deprecated:
            Use `FulcraAPI.groups.participants()` instead.

        Retrieves the participant IDs of a group that you own.

        Participant IDs are anonymized UUIDs that are only meaningful within
        this group; they do not reveal participants' Fulcra UserIDs.

        Args:
            group_id: UUID of the group

        Returns:
            A list of participant ID strings.
        """
        return self.groups.participants(group_id)

    @deprecated(
        "FulcraAPI.get_group_participant_metadata() is deprecated; use FulcraAPI.groups.get_metadata() instead."
    )
    def get_group_participant_metadata(
        self, group_id: str, participant_id: str
    ) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.groups.get_metadata()` instead.

        Retrieves the metadata object for a participant in a group you own.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group

        Returns:
            The participant's metadata, represented by a dict.
        """
        return self.groups.get_metadata(group_id, participant_id)

    @deprecated(
        "FulcraAPI.set_group_participant_metadata() is deprecated; use FulcraAPI.groups.set_metadata() instead."
    )
    def set_group_participant_metadata(
        self, group_id: str, participant_id: str, metadata: dict
    ):
        """
        Deprecated:
            Use `FulcraAPI.groups.set_metadata()` instead.

        Replaces the metadata object for a participant in a group you own.

        This overwrites the participant's entire metadata object; to modify
        individual values, use `update_group_participant_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            metadata: The new metadata object
        """
        self.groups.set_metadata(group_id, participant_id, metadata)

    @deprecated(
        "FulcraAPI.update_group_participant_metadata() is deprecated; use FulcraAPI.groups.update_metadata() instead."
    )
    def update_group_participant_metadata(
        self, group_id: str, participant_id: str, values: dict
    ):
        """
        Deprecated:
            Use `FulcraAPI.groups.update_metadata()` instead.

        Updates some values on a participant's metadata in a group you own.

        The given values are merged into the participant's existing metadata
        object; other values are left unchanged.  To replace the entire
        object, use `set_group_participant_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            values: The metadata values to set
        """
        self.groups.update_metadata(group_id, participant_id, values)

    @deprecated(
        "FulcraAPI.get_group_jwks() is deprecated; use FulcraAPI.groups.jwks() instead."
    )
    def get_group_jwks(self) -> dict:
        """
        Deprecated:
            Use `FulcraAPI.groups.jwks()` instead.

        Retrieves the group public keys as a JWKS.

        Group webapps can use these keys to validate the participant JWTs
        that Context sends when authenticating requests.

        Requires a valid access token.  (The underlying route defines no
        authentication requirement, but the API gateway currently rejects
        unauthenticated requests.)

        Returns:
            The JWKS, represented by a dict.
        """
        return self.groups.jwks()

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
