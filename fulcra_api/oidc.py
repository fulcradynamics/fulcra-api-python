"""OIDC mechanics for authenticating with the Fulcra API"""

import datetime
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Generator, Optional, Tuple, TypeVar, Union

import httpx

from .credentials import FulcraCredentials, jwt_expiration
from .exceptions import (
    FulcraAPIError,
    FulcraAuthError,  # noqa: F401 (re-exported to the CLI)
    FulcraAuthUnavailable,
    FulcraReauthRequired,
    FulcraRequestError,
    FulcraTimeoutError,
)
from .user_agent import default_user_agent

# Seconds to wait for Auth0 before giving up on a request.
TOKEN_REQUEST_TIMEOUT = 30

# Attempts at a refresh that fails for a reason worth retrying, and the delay
# before the first retry (doubled each time).
REFRESH_ATTEMPTS = 3
REFRESH_RETRY_DELAY = 2.0

DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

_T = TypeVar("_T")


def _from_httpx_status_error(exc: httpx.HTTPStatusError) -> FulcraAPIError:
    response = exc.response
    return FulcraAPIError(
        status_code=response.status_code,
        reason=response.reason_phrase,
        body=response.content,
        headers=dict(response.headers),
        url=str(exc.request.url),
        method=exc.request.method,
    )


@dataclass
class FulcraOIDCProvider:
    domain: str
    client_id: str
    scope: str
    audience: str
    user_agent: str = field(default_factory=default_user_agent)
    http_client: httpx.Client = field(
        default_factory=lambda: httpx.Client(timeout=TOKEN_REQUEST_TIMEOUT),
        repr=False,
        compare=False,
    )

    # --- what to send and what the answers mean (no IO)

    def form_request(self, url: str, payload: dict) -> dict:
        """Keyword arguments for `httpx.Client.request` to POST a form to Auth0."""
        return {
            "method": "POST",
            "url": url,
            "data": payload,
            "headers": {"User-Agent": self.user_agent},
            "timeout": TOKEN_REQUEST_TIMEOUT,
        }

    @classmethod
    def form_response_body(cls, response: httpx.Response) -> dict:
        """The JSON body of an Auth0 response, raising a `FulcraAPIError` if it failed."""
        cls.check_form_response(response)
        return response.json()

    @staticmethod
    def check_form_response(response: httpx.Response) -> None:
        """Raise a `FulcraAPIError` if an Auth0 response is a failure."""
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise _from_httpx_status_error(exc) from exc
        if response.status_code != 200:
            raise FulcraAPIError(
                status_code=response.status_code,
                reason=response.reason_phrase,
                body=response.content,
                headers=dict(response.headers),
                url=str(response.request.url),
                method=response.request.method,
            )

    def device_code_request(self) -> Tuple[str, dict]:
        """The URL and form that request a device code."""
        return (
            f"https://{self.domain}/oauth/device/code",
            {
                "client_id": self.client_id,
                "audience": self.audience,
                "scope": self.scope,
            },
        )

    @staticmethod
    def parse_device_code(data: dict) -> Tuple[str, str, str, int, int]:
        """(device code, verification URI, user code, expires in, interval)"""
        return (
            data["device_code"],
            data["verification_uri_complete"],
            data["user_code"],
            data["expires_in"],
            data["interval"],
        )

    def token_request(self, grant_type: str, payload: dict) -> Tuple[str, dict]:
        """The URL and form that request a token."""
        return (
            f"https://{self.domain}/oauth/token",
            {
                "client_id": self.client_id,
                "grant_type": grant_type,
            }
            | payload,
        )

    @staticmethod
    def credentials_from_token_response(body: dict) -> FulcraCredentials:
        """Credentials from a successful /oauth/token response."""
        if "access_token" not in body:
            raise Exception("Got invalid response when requesting token")

        access_token = body["access_token"]
        expires_in = jwt_expiration(access_token) or datetime.datetime.now(
            datetime.timezone.utc
        ) + datetime.timedelta(seconds=float(body["expires_in"]))

        refresh_token = body.get("refresh_token")
        id_token = body.get("id_token")

        return FulcraCredentials(
            access_token=access_token,
            access_token_expiration=expires_in,
            refresh_token=refresh_token,
            id_token=id_token,
        )

    def refresh_payload(self, credentials: FulcraCredentials) -> dict:
        """The form fields, beyond the grant type, that refresh `credentials`."""
        if credentials.refresh_token is None:
            raise Exception("No refresh token available to refresh credentials with")
        return {"refresh_token": credentials.refresh_token, "scope": self.scope}

    @staticmethod
    def refresh_failure_is_permanent(exc: Exception) -> bool:
        """Whether a failed refresh means logging in again, rather than retrying."""
        return (
            isinstance(exc, FulcraAPIError)
            and 400 <= exc.status_code < 500
            and exc.status_code not in (408, 429)
        )

    # --- the flows, as steps (no IO): each yields a `FormPost` to send (and
    # is sent its response, or has its error thrown in) or a `Sleep`.

    def device_code_steps(self) -> "AuthSteps[Tuple[str, str, str, int, int]]":
        """Request a device code: see `parse_device_code`."""
        response = yield FormPost(*self.device_code_request())
        return self.parse_device_code(response.json())

    def token_steps(
        self, grant_type: str, payload: dict
    ) -> "AuthSteps[FulcraCredentials]":
        """Fetch a token from /oauth/token, returning credentials."""
        response = yield FormPost(*self.token_request(grant_type, payload))
        return self.credentials_from_token_response(response.json())

    def poll_for_token_steps(
        self,
        device_code: str,
        poll_timeout: datetime.timedelta = datetime.timedelta(seconds=900),
        poll_interval: datetime.timedelta = datetime.timedelta(seconds=5),
    ) -> "AuthSteps[FulcraCredentials]":
        """Wait for the user to approve a device code, returning credentials."""
        end_at = datetime.datetime.now() + poll_timeout
        while True:
            try:
                return (
                    yield from self.token_steps(
                        DEVICE_CODE_GRANT, {"device_code": device_code}
                    )
                )
            except FulcraAPIError as e:
                try:
                    body = e.json()
                except ValueError:
                    body = {}

                if (
                    e.status_code == 403
                    and body.get("error") == "authorization_pending"
                ):
                    if datetime.datetime.now() > end_at:
                        raise Exception("Polling timeout")

                    yield Sleep(poll_interval.total_seconds())
                    continue

                if e.status_code == 403 and body.get("error") == "expired_token":
                    raise Exception(body.get("error_description"))

                if e.status_code == 403 and body.get("error") == "access_denied":
                    raise Exception("User cancelled request")

                if e.status_code == 429:
                    if datetime.datetime.now() > end_at:
                        raise Exception("Polling timeout")

                    poll_interval += poll_interval
                    yield Sleep(poll_interval.total_seconds())
                    continue

                raise e

    def device_flow_steps(
        self, prompt_callback: Optional[Callable] = None
    ) -> "AuthSteps[FulcraCredentials]":
        """Get a device code, prompt the user via a callback (with the device
        code, the URL to visit and the code it shows), then poll for a token."""
        device_code, uri, code, timeout, interval = yield from self.device_code_steps()

        if prompt_callback is not None:
            prompt_callback(device_code, uri, code)

        return (
            yield from self.poll_for_token_steps(
                device_code=device_code,
                poll_timeout=datetime.timedelta(seconds=timeout),
                poll_interval=datetime.timedelta(seconds=interval),
            )
        )

    def refresh_steps(
        self, credentials: FulcraCredentials
    ) -> "AuthSteps[FulcraCredentials]":
        """
        A refresh of `credentials`, with its retry policy, returning the new
        credentials.

        Raises:
            FulcraReauthRequired: Auth0 rejected the refresh token.
            FulcraAuthUnavailable: Auth0 couldn't be reached or kept failing.
        """
        payload = self.refresh_payload(credentials)

        delay = REFRESH_RETRY_DELAY
        error: Optional[Exception] = None
        for attempt in range(REFRESH_ATTEMPTS):
            try:
                return (yield from self.token_steps("refresh_token", payload))
            except Exception as exc:
                # FulcraRequestError, timeouts, and malformed responses are
                # worth retrying; Auth0 rejecting the refresh token isn't.
                if self.refresh_failure_is_permanent(exc):
                    raise FulcraReauthRequired(_token_error(exc)) from exc
                error = exc
            if attempt + 1 < REFRESH_ATTEMPTS:
                yield Sleep(delay)
                delay *= 2
        raise FulcraAuthUnavailable(
            f"could not reach the Fulcra login service to refresh the access token: {error}"
        ) from error

    # --- the same flows, blocking, on `http_client`

    def run(self, steps: "AuthSteps[_T]") -> _T:
        """Perform a flow's steps, blocking, and return its result."""
        response: Any = None  # the last step's response (None for a Sleep)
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
                response = self.post_form(step)
            except Exception as exc:
                error = exc

    def post_form(self, step: "FormPost") -> httpx.Response:
        """Send a `FormPost` on `http_client`, raising if it fails."""
        try:
            response = self.http_client.request(
                **self.form_request(step.url, step.form)
            )
        except httpx.TimeoutException as exc:
            raise FulcraTimeoutError(str(exc), url=step.url, method="POST") from exc
        except httpx.RequestError as exc:
            raise FulcraRequestError(str(exc), url=step.url, method="POST") from exc
        self.check_form_response(response)
        return response

    def authorize_via_device_flow(
        self,
        prompt_callback: Optional[Callable] = None,
    ) -> FulcraCredentials:
        """Get a device code, prompt the user via a callback, then poll for a valid token"""
        return self.run(self.device_flow_steps(prompt_callback))

    def poll_for_token(
        self,
        device_code: str,
        poll_timeout: datetime.timedelta = datetime.timedelta(seconds=900),
        poll_interval: datetime.timedelta = datetime.timedelta(seconds=5),
    ) -> FulcraCredentials:
        return self.run(
            self.poll_for_token_steps(device_code, poll_timeout, poll_interval)
        )

    def authorize_via_authorization_code_flow(
        self,
        code: str,
        redirect_uri: str,
    ) -> FulcraCredentials:
        """Exchange an authorization code for credentials"""
        return self.get_token(
            "authorization_code",
            {"code": code, "redirect_uri": redirect_uri},
        )

    def make_authorization_code_url(
        self, redirect_uri: str, state: Optional[str] = None
    ) -> str:
        params = {
            "client_id": self.client_id,
            "audience": self.audience,
            "scope": self.scope,
            "response_type": "code",
            "redirect_uri": redirect_uri,
        }
        if state:
            params["state"] = state

        return f"https://{self.domain}/authorize?{urllib.parse.urlencode(params)}"

    def get_device_code(self) -> Tuple[str, str, str, int, int]:
        """requests a device code and complete verification URI from auth0"""
        return self.run(self.device_code_steps())

    def get_token(self, grant_type: str, payload: dict) -> FulcraCredentials:
        """fetch a token from /oauth/token and return credentials"""
        return self.run(self.token_steps(grant_type, payload))

    def refresh_credentials(self, credentials: FulcraCredentials) -> FulcraCredentials:
        """
        Exchange the refresh token for new credentials, retrying failures
        that are likely to be temporary. See `refresh_steps`.
        """
        return self.run(self.refresh_steps(credentials))


@dataclass(frozen=True)
class FormPost:
    """A form POSTed to the login service (see `FulcraOIDCProvider.form_request`),
    without the access token. Answered with its response, or a
    `FulcraAPIError` if it failed."""

    url: str
    form: dict


@dataclass(frozen=True)
class Sleep:
    """Wait before the next step."""

    seconds: float


# The steps of a login flow: what a client performs to run it.
AuthSteps = Generator[Union[FormPost, Sleep], httpx.Response, _T]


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
