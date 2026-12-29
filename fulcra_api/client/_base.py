"""
The parts of the Fulcra API client shared by both drivers.

`FulcraAPIBase` holds a client's configuration and credentials, prepares each
`Request` into concrete HTTP arguments, and makes the token decisions (refresh
before this request? retry after this 401?). A concrete client adds the IO:
`FulcraAPI` performs requests with a blocking `httpx.Client`.
"""

import abc
import base64
import datetime
import json
import threading
import urllib.parse
import warnings
from contextlib import nullcontext
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Self,
    Tuple,
    TypeVar,
    Union,
)

import httpx
from typing_extensions import deprecated

from ..credentials import FulcraCredentials, jwt_expiration
from ..exceptions import (
    FulcraAPIError,
    FulcraAuthUnavailable,
    FulcraError,
    FulcraReauthRequired,
    FulcraRequestError,
)
from ..user_agent import build_user_agent
from ._catalog import Catalog
from ._common import (
    DEVICE_CODE_GRANT,
    FULCRA_OIDC_AUDIENCE,
    FULCRA_OIDC_CLIENT_ID,
    FULCRA_OIDC_DOMAIN,
    FULCRA_OIDC_SCOPE,
    REFRESH_ATTEMPTS,
    REFRESH_LEEWAY,
    REFRESH_RETRY_DELAY,
    TOKEN_REQUEST_TIMEOUT,
    UPLOAD_TIMEOUT,
    prompt_device_login,
    show,
)
from ._connections import Connections
from ._data_types import DataTypes
from ._files import Files
from ._groups import Groups
from ._namespace import operation
from ._records import Records
from ._shares import Shares
from ._tags import Tags
from ._transport import (
    FormPost,
    Login,
    PreparedRequest,
    Request,
    Sleep,
    Steps,
    Upload,
    encode_body,
)
from ._user import User
from ._webhooks import Webhooks

if TYPE_CHECKING:
    from ..credentials_store import CredentialsFile

_T = TypeVar("_T")
_N = TypeVar("_N")


class FulcraAPIBase(abc.ABC):
    """
    What every Fulcra API client shares, apart from how it does IO.

    Subclasses provide `_default_http_client` and `_run`, which performs an API
    method's `Steps`.
    """

    fulcra_credentials: Optional[FulcraCredentials] = None

    # The HTTP client requests are sent on: an `httpx.Client` or, for
    # `AsyncFulcraAPI`, an `httpx.AsyncClient`.
    http_client: Any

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
        http_client: Optional[httpx.Client] = None,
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
                processes. Successful logins replace its contents under its
                lock. Refreshes happen under the same lock and are saved to
                it, and a token another process already refreshed is reused
                instead of spending the refresh token again.
            user_agent_extra: Optional. Product tokens to add after the
                library's own in the User-Agent header of every request, so
                Fulcra can tell your tool's traffic apart (e.g. "my-tool/1.0").
                Printable ASCII only; don't put anything identifying the user
                in it.
            http_client: Optional. An `httpx.Client` to use for HTTP requests.
                When omitted, a default `httpx.Client` is created.
        """

        if user_agent_extra is not None:
            self.user_agent_extra = user_agent_extra
        # Raises ValueError for an invalid `user_agent_extra`.
        self.user_agent = build_user_agent(self.user_agent_extra)

        self.http_client = http_client or self._default_http_client()
        self._namespaces: Dict[str, Any] = {}

        # The login service (Auth0) and what to ask it for.
        self.oidc_domain = oidc_domain or FULCRA_OIDC_DOMAIN
        self.oidc_client_id = oidc_client_id or FULCRA_OIDC_CLIENT_ID
        self.oidc_scope = oidc_scope or FULCRA_OIDC_SCOPE
        self.oidc_audience = oidc_audience or FULCRA_OIDC_AUDIENCE

        # Keep checking and replacing credentials atomic on a client shared
        # by threads. Never hold this lock during IO or a callback.
        self._credentials_lock = threading.Lock()
        # The sync client serializes token exchanges separately so a login
        # can still complete while the refresh is waiting for a response.
        self._sync_refresh_lock = threading.RLock()
        self._login_generation = 0  # Changes on login, never on token refresh.
        self.fulcra_credentials = credentials

        audience_url = urllib.parse.urlparse(self.oidc_audience)
        self.fulcra_api_domain = audience_url.hostname
        self.fulcra_api_is_http = False
        if audience_url.scheme == "http":
            if self.fulcra_api_domain in ["localhost", "127.0.0.1"]:
                self.fulcra_api_is_http = True
            else:
                raise ValueError("HTTP audience scheme only allowed for localhost")
        self.fulcra_api_port = audience_url.port

        # Support for deprecated constructor credential params
        if (
            access_token is not None
            or access_token_expiration is not None
            or refresh_token is not None
        ):
            warnings.warn(
                "FulcraAPI's access_token, access_token_expiration and "
                "refresh_token parameters are deprecated; pass "
                "credentials=FulcraCredentials(...) instead.",
                DeprecationWarning,
                stacklevel=2,
            )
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
        params = {
            "client_id": self.oidc_client_id,
            "audience": self.oidc_audience,
            "scope": self.oidc_scope,
            "response_type": "code",
            "redirect_uri": redirect_uri,
        }
        if state:
            params["state"] = state
        return f"https://{self.oidc_domain}/authorize?{urllib.parse.urlencode(params)}"

    @deprecated(
        "FulcraAPI.set_cached_access_token() is deprecated; use fulcra_credentials.access_token instead."
    )
    def set_cached_access_token(self, token: str):
        """
        Directly set access token on credentials.

        Deprecated:
            Use `fulcra_credentials.access_token` instead.
        """
        self.fulcra_credentials.access_token = token

    @deprecated(
        "FulcraAPI.set_cached_access_token_expiration() is deprecated; use fulcra_credentials.access_token_expiration instead."
    )
    def set_cached_access_token_expiration(self, expiration: datetime.datetime):
        """
        Directly set access token expiration on credentials.

        Deprecated:
            Use `fulcra_credentials.access_token_expiration` instead.
        """
        self.fulcra_credentials.access_token_expiration = expiration

    @deprecated(
        "FulcraAPI.set_cached_refresh_token() is deprecated; use fulcra_credentials.refresh_token instead."
    )
    def set_cached_refresh_token(self, token: str):
        """
        Directly set refresh token on credentials.

        Deprecated:
            Use `fulcra_credentials.refresh_token` instead.
        """
        self.fulcra_credentials.refresh_token = token

    @deprecated(
        "FulcraAPI.get_cached_access_token() is deprecated; use fulcra_credentials.access_token instead."
    )
    def get_cached_access_token(self) -> str | None:
        """
        Return access token from current credentials.

        Deprecated:
            Use `fulcra_credentials.access_token` instead.
        """
        if self.fulcra_credentials:
            return self.fulcra_credentials.access_token
        return None

    @deprecated(
        "FulcraAPI.get_cached_refresh_token() is deprecated; use fulcra_credentials.refresh_token instead."
    )
    def get_cached_refresh_token(self) -> str | None:
        """
        Return refresh token from current credentials

        Deprecated:
            Use `fulcra_credentials.refresh_token` instead.
        """
        if self.fulcra_credentials:
            return self.fulcra_credentials.refresh_token
        return None

    @deprecated(
        "FulcraAPI.get_cached_access_token_expiration() is deprecated; use fulcra_credentials.access_token_expiration instead."
    )
    def get_cached_access_token_expiration(self) -> datetime.datetime | None:
        """
        Return access token expiration from credentials

        Deprecated:
            Use `fulcra_credentials.access_token_expiration` instead.
        """
        if self.fulcra_credentials:
            return self.fulcra_credentials.access_token_expiration
        return None

    def _v0_data_path(self, operation: str, fulcra_userid: Optional[str] = None) -> str:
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

    @abc.abstractmethod
    def _default_http_client(self) -> Any:
        """The HTTP client to use when none is passed to the constructor."""

    @abc.abstractmethod
    def _run(self, steps: Steps[_T]) -> Any:
        """Perform an API method's steps and return (or await to) its result."""

    # --- namespaces (see `_namespace`)

    def _namespace(self, name: str, make: Callable[[Self], _N]) -> _N:
        """The client's namespace `name`, made (by `make`) on first use, so
        each is one object for the client's life."""
        if name not in self._namespaces:
            self._namespaces[name] = make(self)
        return self._namespaces[name]

    @property
    def records(self) -> Records[Self]:
        """Fetching, validating and recording records."""
        return self._namespace("records", Records)

    @property
    def catalog(self) -> Catalog[Self]:
        """The data types the user can query or record, and their schemas."""
        return self._namespace("catalog", Catalog)

    @property
    def connections(self) -> Connections[Self]:
        """Messages to the agents of people you're connected with."""
        return self._namespace("connections", Connections)

    @property
    def data_types(self) -> DataTypes[Self]:
        """Creating and changing custom data types."""
        return self._namespace("data_types", DataTypes)

    @property
    def files(self) -> Files[Self]:
        """The user's files, with their version history."""
        return self._namespace("files", Files)

    @property
    def groups(self) -> Groups[Self]:
        """Data groups: those you own, and those you've joined."""
        return self._namespace("groups", Groups)

    @property
    def shares(self) -> Shares[Self]:
        """The shares you've made (outgoing), and those made to you (incoming)."""
        return self._namespace("shares", Shares)

    @property
    def tags(self) -> Tags[Self]:
        """The user's tags. Calling it lists them: ``client.tags()``."""
        return self._namespace("tags", Tags)

    @property
    def user(self) -> User[Self]:
        """The authenticated user's information and preferences."""
        return self._namespace("user", User)

    @property
    def webhooks(self) -> Webhooks[Self]:
        """The user's webhook subscriptions."""
        return self._namespace("webhooks", Webhooks)

    # --- logging in

    @operation
    def authorize(self) -> Steps[None]:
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
            show(
                "Your access token is still valid.",
                html="<p>Your access token is still valid.</p>",
            )
            return

        try:
            (
                device_code,
                uri,
                code,
                timeout,
                interval,
            ) = yield from FulcraAPIBase.get_device_code.steps(self)
            prompt_device_login(device_code, uri, code)
            credentials = yield from FulcraAPIBase.poll_for_token.steps(
                self,
                device_code,
                poll_timeout=datetime.timedelta(seconds=timeout),
                poll_interval=datetime.timedelta(seconds=interval),
            )
        except Exception as exc:
            raise Exception("Authorization failed. Re-run these calls") from exc
        yield Login(credentials)
        show("Authorization succeeded.")

    @operation
    def authorize_with_authorization_code(
        self, code: str, redirect_uri: str
    ) -> Steps[None]:
        """
        Exchanges an authorization code for an access token, refresh token,
        and ID token.

        This method should be called after the user has been redirected back
        to your application's `redirect_uri` with an authorization `code`.
        If the exchange fails, the current session stays active.

        Params:
            code: The authorization code received from Auth0.
            redirect_uri: The same `redirect_uri` that was used when requesting
                          the authorization code.

        Raises:
            Exception: If the token exchange fails.
        """
        try:
            credentials = yield from self._token_steps(
                "authorization_code", {"code": code, "redirect_uri": redirect_uri}
            )
        except Exception as exc:
            # A failed login leaves the current session and any refresh intact.
            raise Exception("Failed to exchange authorization code for token.") from exc
        yield Login(credentials)
        show("Authorization succeeded using authorization code.")

    def _commit_login(self, credentials: FulcraCredentials) -> None:
        """Run the Login step. With a store this blocks, so run it off the event loop."""
        store = self.credentials_store
        with store.lock() if store is not None else nullcontext():
            if store is not None:
                store.save(credentials)
            with self._credentials_lock:
                self.fulcra_credentials = credentials
                self._login_generation += 1

    # --- the login service's OAuth 2.0 endpoints

    @operation
    def get_device_code(self) -> Steps[Tuple[str, str, str, int, int]]:
        """
        Start a device login (OAuth 2.0 Device Authorization Flow), for
        logging in without waiting: show the person the URL, then call
        `poll_for_token` with the device code.

        Returns:
            (device code, verification URL for the person to open, the code
            that page shows, seconds the device code is valid for, seconds
            to wait between polls)
        """
        response = yield FormPost(
            f"https://{self.oidc_domain}/oauth/device/code",
            {
                "client_id": self.oidc_client_id,
                "audience": self.oidc_audience,
                "scope": self.oidc_scope,
            },
        )
        data = response.json()
        return (
            data["device_code"],
            data["verification_uri_complete"],
            data["user_code"],
            data["expires_in"],
            data["interval"],
        )

    def _token_steps(self, grant_type: str, form: dict) -> Steps[FulcraCredentials]:
        """Fetch a token from /oauth/token with the given grant."""
        response = yield FormPost(
            f"https://{self.oidc_domain}/oauth/token",
            {"client_id": self.oidc_client_id, "grant_type": grant_type} | form,
        )
        return _credentials_from_token_response(response.json())

    @operation
    def poll_for_token(
        self,
        device_code: str,
        poll_timeout: datetime.timedelta = datetime.timedelta(seconds=900),
        poll_interval: datetime.timedelta = datetime.timedelta(seconds=5),
    ) -> Steps[FulcraCredentials]:
        """
        Wait for the person to approve a device code from `get_device_code`,
        and return the new credentials. This doesn't log the client in with
        them.

        Raises:
            Exception: the code expired, the person declined, or
                `poll_timeout` passed first.
        """
        end_at = datetime.datetime.now() + poll_timeout
        while True:
            try:
                return (
                    yield from self._token_steps(
                        DEVICE_CODE_GRANT, {"device_code": device_code}
                    )
                )
            except FulcraAPIError as e:
                try:
                    error = e.json().get("error")
                except ValueError:
                    error = None
                if e.status_code == 403 and error == "expired_token":
                    raise Exception(e.json().get("error_description"))
                if e.status_code == 403 and error == "access_denied":
                    raise Exception("User cancelled request")
                if e.status_code == 429:
                    poll_interval += poll_interval
                elif not (e.status_code == 403 and error == "authorization_pending"):
                    raise
                if datetime.datetime.now() > end_at:
                    raise Exception("Polling timeout")
                yield Sleep(poll_interval.total_seconds())

    def _refresh_steps(
        self, credentials: FulcraCredentials
    ) -> Steps[FulcraCredentials]:
        """
        Exchange `credentials`' refresh token for new credentials, retrying
        failures that are likely to be temporary.

        Raises:
            FulcraReauthRequired: the login service rejected the refresh token.
            FulcraAuthUnavailable: it couldn't be reached, or kept failing.
        """
        if credentials.refresh_token is None:
            raise Exception("No refresh token available to refresh credentials with")
        form = {"refresh_token": credentials.refresh_token, "scope": self.oidc_scope}

        delay = REFRESH_RETRY_DELAY
        error: Optional[Exception] = None
        for attempt in range(REFRESH_ATTEMPTS):
            try:
                return (yield from self._token_steps("refresh_token", form))
            except Exception as exc:
                # Connection errors, timeouts, 5xx, 408, 429 and malformed
                # responses are worth retrying; a rejected refresh token isn't.
                if (
                    isinstance(exc, FulcraAPIError)
                    and 400 <= exc.status_code < 500
                    and exc.status_code not in (408, 429)
                ):
                    raise FulcraReauthRequired(_token_error(exc)) from exc
                error = exc
            if attempt + 1 < REFRESH_ATTEMPTS:
                yield Sleep(delay)
                delay *= 2
        raise FulcraAuthUnavailable(
            f"could not reach the Fulcra login service to refresh the access token: {error}"
        ) from error

    # --- calendars

    @operation
    def calendars(
        self,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(f"/data/v0/{fulcra_userid}/calendars")
        return json.loads(response.content)

    @operation
    def calendar_events(
        self,
        start_time: Union[str, datetime.datetime],
        end_time: Union[str, datetime.datetime],
        calendar_ids: Optional[List[str]] = None,
        fulcra_userid: Optional[str] = None,
    ) -> Steps[List[Dict]]:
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
        response = yield Request(
            f"/data/v0/{fulcra_userid}/calendar_events", query=params
        )
        return json.loads(response.content)

    # --- what changed

    @operation
    def data_updates(
        self,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
        fulcra_userid: str | None = None,
        include_shared: bool = False,
        max_peers: int | None = None,
    ) -> Steps[dict]:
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

        params = {"start_time": start_time, "end_time": end_time}
        if fulcra_userid is not None:
            params["fulcra_userid"] = fulcra_userid

        response = yield Request("/data/v1/updates", query=params)
        updates = json.loads(response.content)
        if include_shared:
            shared = yield from self._shared_data_updates(
                start_time, end_time, max_peers
            )
            updates.update(shared)
        return updates

    def _shared_data_updates(
        self,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
        max_peers: int | None,
    ) -> Steps[dict]:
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
        grants = yield from Shares.list_incoming.steps(self.shares)
        for grant in grants:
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
                peer_updates = yield from FulcraAPIBase.data_updates.steps(
                    self, start_time, end_time, fulcra_userid=uid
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

    # --- whose data a query reads

    # Whether v1 records can be read through this source.
    _supports_v1_records = True

    def _owner_scope(self, data_type: dict) -> Optional[str]:
        """The user id to scope a query of `data_type` (a catalog entry) to:
        its owner when that isn't the authenticated user, else None."""
        if self.get_fulcra_userid() != data_type["fulcra_userid"]:
            return data_type["fulcra_userid"]
        return None

    def _v1alpha1_query(self, params: Optional[dict]) -> Optional[dict]:
        """The query parameters of a v1alpha1 data request."""
        return params

    # --- preparing requests

    def _api_url(self, url_path: str) -> str:
        """The full URL of an API path."""
        proto = "http" if self.fulcra_api_is_http else "https"
        host = self.fulcra_api_domain
        if self.fulcra_api_port:
            host = f"{host}:{self.fulcra_api_port}"
        path = url_path if url_path.startswith("/") else f"/{url_path}"
        return f"{proto}://{host}{path}"

    def _prepare(self, request: Request, login_generation: int) -> PreparedRequest:
        """The HTTP arguments for an API request, with the current access token."""
        if request.authenticated:
            # A refresh or a 401 retry may have waited behind a new login.
            # Never send the original request under the new session.
            with self._credentials_lock:
                if self._login_generation != login_generation:
                    raise FulcraError("Session changed during request")
                headers = {"Authorization": f"Bearer {self._logged_in().access_token}"}
        else:
            headers = {}
        headers["User-Agent"] = self.user_agent
        if request.data is not None:
            headers["Content-Type"] = request.content_type
        return PreparedRequest(
            method=request.method,
            url=self._api_url(request.path),
            headers=headers,
            params=request.query if request.query else None,
            content=encode_body(request.data, request.content_type),
            follow_redirects=True,
        )

    def _prepare_upload(self, upload: Upload) -> PreparedRequest:
        """The HTTP arguments for sending a file to its storage URL."""
        return PreparedRequest(
            method="POST",
            url=upload.url,
            headers={
                "Content-Length": str(upload.size),
                "Content-Type": upload.content_type,
                "User-Agent": self.user_agent,
            },
            content=upload.content,
            timeout=UPLOAD_TIMEOUT,
        )

    def _prepare_form(self, post: FormPost) -> PreparedRequest:
        """The HTTP arguments for a form POSTed to the login service."""
        return PreparedRequest(
            method="POST",
            url=post.url,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": self.user_agent,
            },
            content=urllib.parse.urlencode(post.form).encode(),
            timeout=TOKEN_REQUEST_TIMEOUT,
        )

    # --- token decisions

    def _should_refresh_before_request(self) -> bool:
        """
        Whether to refresh the access token before an authenticated request:
        it expires within `REFRESH_LEEWAY` and there's a refresh token.

        Raises:
            Exception: The token has expired and can't be refreshed.
        """
        creds = self.fulcra_credentials
        if creds is None or not creds.is_expired(REFRESH_LEEWAY):
            return False
        if creds.refresh_token is None:
            if creds.is_expired():
                raise Exception(
                    "No refresh token available to refresh the access token."
                )
            return False
        return True

    def _logged_in(self) -> FulcraCredentials:
        """The credentials, where they're needed (e.g. to refresh them)."""
        if self.fulcra_credentials is None:
            raise Exception("Not logged in: call authorize() first.")
        return self.fulcra_credentials

    def _can_retry_unauthorized(self) -> bool:
        """Whether a 401 can be retried once with a refreshed token."""
        return (
            self.fulcra_credentials is not None
            and self.fulcra_credentials.refresh_token is not None
        )

    def _adopt_stored_credentials(
        self, stored: Optional[FulcraCredentials], held_token: Optional[str]
    ) -> bool:
        """
        Take the credentials another process saved to the credentials store.

        Returns whether their access token is usable as is: another process
        already replaced the one this client held, so there's no need to spend
        the refresh token again.
        """
        if stored is None or stored.refresh_token is None:
            return False
        # The stored refresh token is the newest one: with rotation, the one
        # this client was loaded with may already be spent.
        self.fulcra_credentials = stored
        return stored.access_token != held_token and not stored.is_expired(
            REFRESH_LEEWAY
        )

    def _accept_refreshed_credentials(
        self, before: FulcraCredentials, new_creds: FulcraCredentials
    ) -> None:
        """Use credentials from a refresh, and tell the refresh callback."""
        with self._credentials_lock:
            if self.fulcra_credentials is not before:
                # Don't let the triggering request continue under another login.
                raise FulcraError("Session changed during token refresh")
            if new_creds.refresh_token is None:
                new_creds.refresh_token = before.refresh_token
            self.fulcra_credentials = new_creds

        if self.refresh_callback is not None:
            self.refresh_callback(new_creds)


def _credentials_from_token_response(body: dict) -> FulcraCredentials:
    """Credentials from a successful /oauth/token response."""
    if "access_token" not in body:
        raise Exception("Got invalid response when requesting token")
    access_token = body["access_token"]
    expiration = jwt_expiration(access_token) or datetime.datetime.now(
        datetime.timezone.utc
    ) + datetime.timedelta(seconds=float(body["expires_in"]))
    return FulcraCredentials(
        access_token=access_token,
        access_token_expiration=expiration,
        refresh_token=body.get("refresh_token"),
        id_token=body.get("id_token"),
    )


def _token_error(exc: Exception) -> str:
    """The OAuth error from a failed /oauth/token response, e.g. "invalid_grant: ..." """
    if not isinstance(exc, FulcraAPIError):
        return str(exc)
    try:
        body = exc.json()
        return ": ".join(
            str(part)
            for part in (body.get("error"), body.get("error_description"))
            if part
        ) or str(exc)
    except Exception:
        return str(exc)
