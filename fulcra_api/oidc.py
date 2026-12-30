"""OIDC mechanics for authenticating with the Fulcra API"""

import datetime
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple

import httpx

from .credentials import FulcraCredentials, jwt_expiration
from .exceptions import (
    FulcraAPIError,
    FulcraAuthError,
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

    def _post_form(self, url: str, payload: dict) -> dict:
        try:
            response = self.http_client.post(
                url,
                data=payload,
                headers={"User-Agent": self.user_agent},
                timeout=TOKEN_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            if response.status_code != 200:
                raise FulcraAPIError(
                    status_code=response.status_code,
                    reason=response.reason_phrase,
                    body=response.content,
                    headers=dict(response.headers),
                    url=str(response.request.url),
                    method=response.request.method,
                )
            return response.json()
        except httpx.HTTPStatusError as exc:
            raise _from_httpx_status_error(exc) from exc
        except httpx.TimeoutException as exc:
            raise FulcraTimeoutError(str(exc), url=url, method="POST") from exc
        except httpx.RequestError as exc:
            raise FulcraRequestError(str(exc), url=url, method="POST") from exc

    def authorize_via_device_flow(
        self,
        prompt_callback: Optional[Callable] = None,
    ) -> FulcraCredentials:
        """Get a device code, prompt the user via a callback, then poll for a valid token"""

        device_code, uri, code, timeout, interval = self.get_device_code()

        poll_timeout = datetime.timedelta(seconds=timeout)
        poll_interval = datetime.timedelta(seconds=interval)

        if prompt_callback is not None:
            prompt_callback(device_code, uri, code)

        return self.poll_for_token(
            device_code=device_code,
            poll_timeout=poll_timeout,
            poll_interval=poll_interval,
        )

    def poll_for_token(
        self,
        device_code: str,
        poll_timeout: datetime.timedelta = datetime.timedelta(seconds=900),
        poll_interval: datetime.timedelta = datetime.timedelta(seconds=5),
    ) -> FulcraCredentials:
        end_at = datetime.datetime.now() + poll_timeout
        creds = None
        while True:
            try:
                creds = self.get_token(
                    "urn:ietf:params:oauth:grant-type:device_code",
                    {"device_code": device_code},
                )
                break
            except FulcraAPIError as e:
                try:
                    body = e.json()
                except ValueError:
                    body = {}

                if e.status_code == 403 and body.get("error") == "authorization_pending":
                    if datetime.datetime.now() > end_at:
                        raise Exception("Polling timeout")

                    time.sleep(poll_interval.total_seconds())
                    continue

                if e.status_code == 403 and body.get("error") == "expired_token":
                    raise Exception(body.get("error_description"))

                if e.status_code == 403 and body.get("error") == "access_denied":
                    raise Exception("User cancelled request")

                if e.status_code == 429:
                    if datetime.datetime.now() > end_at:
                        raise Exception("Polling timeout")

                    poll_interval += poll_interval
                    time.sleep(poll_interval.total_seconds())
                    continue

                raise e

            except Exception as e:
                raise e

        return creds

    def authorize_via_authorization_code_flow(
        self,
        code: str,
        redirect_uri: str,
    ) -> FulcraCredentials:
        """Exchange an authorization code for credentials, then fire an optional callback"""
        creds = self.get_token(
            "authorization_code",
            {"code": code, "redirect_uri": redirect_uri},
        )
        return creds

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

        data = self._post_form(
            f"https://{self.domain}/oauth/device/code",
            {
                "client_id": self.client_id,
                "audience": self.audience,
                "scope": self.scope,
            },
        )

        return (
            data["device_code"],
            data["verification_uri_complete"],
            data["user_code"],
            data["expires_in"],
            data["interval"],
        )

    def get_token(self, grant_type: str, payload: dict) -> FulcraCredentials:
        """fetch a token from /oauth/token and return credentials"""

        body = self._post_form(
            f"https://{self.domain}/oauth/token",
            {
                "client_id": self.client_id,
                "grant_type": grant_type,
            }
            | payload,
        )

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

    def refresh_credentials(self, credentials: FulcraCredentials) -> FulcraCredentials:
        """
        Exchange the refresh token for new credentials, retrying failures
        that are likely to be temporary.

        Raises:
            FulcraReauthRequired: Auth0 rejected the refresh token.
            FulcraAuthUnavailable: Auth0 couldn't be reached or kept failing.
        """

        if credentials.refresh_token is None:
            raise Exception("No refresh token available to refresh credentials with")

        payload = {"refresh_token": credentials.refresh_token, "scope": self.scope}

        delay = REFRESH_RETRY_DELAY
        for attempt in range(REFRESH_ATTEMPTS):
            try:
                return self.get_token("refresh_token", payload)
            except FulcraAPIError as exc:
                if 400 <= exc.status_code < 500 and exc.status_code not in (408, 429):
                    raise FulcraReauthRequired(_token_error(exc)) from exc
                error: Exception = exc
            except Exception as exc:
                # FulcraRequestError, timeouts, and malformed responses
                error = exc
            if attempt + 1 < REFRESH_ATTEMPTS:
                time.sleep(delay)
                delay *= 2
        raise FulcraAuthUnavailable(
            f"could not reach the Fulcra login service to refresh the access token: {error}"
        ) from error


def _token_error(exc: FulcraAPIError) -> str:
    """The OAuth error from a failed /oauth/token response, e.g. "invalid_grant: ..." """
    try:
        body = exc.json()
        return ": ".join(
            str(part)
            for part in (body.get("error"), body.get("error_description"))
            if part
        ) or str(exc)
    except Exception:
        return str(exc)
