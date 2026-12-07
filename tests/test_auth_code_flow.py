import datetime
import urllib.parse
from unittest.mock import patch

import httpx
import pytest

from fulcra_api.core import FulcraAPI
from fulcra_api.credentials import FulcraCredentials


@pytest.fixture
def client() -> FulcraAPI:
    """Provides a fresh FulcraAPI client for each test."""
    return FulcraAPI()


def answer_logins(client: FulcraAPI, response: httpx.Response) -> list:
    """Answer the client's requests to the login service with `response`;
    returns the forms sent."""
    forms: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/oauth/token", request.url
        forms.append(dict(urllib.parse.parse_qsl(request.content.decode())))
        return response

    client.http_client = client.oidc.http_client = httpx.Client(
        transport=httpx.MockTransport(handler)
    )
    return forms


def token(access_token: str, refresh_token: str | None = None) -> httpx.Response:
    body = {"access_token": access_token, "expires_in": 3600}
    if refresh_token is not None:
        body["refresh_token"] = refresh_token
    return httpx.Response(200, json=body)


def in_an_hour(expiration: datetime.datetime) -> bool:
    expected = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
        hours=1
    )
    return abs((expiration - expected).total_seconds()) < 60


def test_get_authorization_code_url_basic(client: FulcraAPI):
    redirect_uri = "https://testing.fulcradynamics.com/callback"
    url_str = client.get_authorization_code_url(redirect_uri=redirect_uri)

    assert url_str.startswith(f"https://{client.oidc.domain}/authorize?")

    parsed_url = urllib.parse.urlparse(url_str)
    query_params = urllib.parse.parse_qs(parsed_url.query)

    assert query_params["client_id"] == [client.oidc.client_id]
    assert query_params["audience"] == [client.oidc.audience]
    assert query_params["scope"] == [client.oidc.scope]
    assert query_params["response_type"] == ["code"]
    assert query_params["redirect_uri"] == [redirect_uri]
    assert "state" not in query_params


def test_get_authorization_code_url_with_state(client: FulcraAPI):
    redirect_uri = "https://testing.fulcradynamics.com/callback"
    state = "randomstate123"
    url_str = client.get_authorization_code_url(redirect_uri=redirect_uri, state=state)

    parsed_url = urllib.parse.urlparse(url_str)
    query_params = urllib.parse.parse_qs(parsed_url.query)

    assert query_params["state"] == [state]
    assert query_params["redirect_uri"] == [redirect_uri]


def test_authorize_with_authorization_code_success(client: FulcraAPI):
    code = "auth_code_123"
    redirect_uri = "https://testing.fulcradynamics.com/callback"

    mock_access_token = "mock_access_token_val"
    mock_refresh_token = "mock_refresh_token_val"
    forms = answer_logins(client, token(mock_access_token, mock_refresh_token))

    client.authorize_with_authorization_code(code=code, redirect_uri=redirect_uri)

    assert forms == [
        {
            "client_id": client.oidc.client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }
    ]
    assert client.get_cached_access_token() == mock_access_token
    assert in_an_hour(client.get_cached_access_token_expiration())
    assert client.get_cached_refresh_token() == mock_refresh_token


def test_authorize_with_authorization_code_failure(client: FulcraAPI):
    code = "auth_code_123"
    redirect_uri = "https://testing.fulcradynamics.com/callback"

    # this should raise an exception
    answer_logins(client, httpx.Response(403, json={"error": "invalid_grant"}))

    with pytest.raises(
        Exception, match="Failed to exchange authorization code for token."
    ):
        client.authorize_with_authorization_code(code=code, redirect_uri=redirect_uri)

    assert client.get_cached_access_token() is None
    assert client.get_cached_access_token_expiration() is None
    assert client.get_cached_refresh_token() is None


def test_refresh_access_token_no_initial_refresh_token(client: FulcraAPI):
    client.fulcra_cached_refresh_token = None
    with pytest.raises(
        Exception, match="No refresh token available to refresh the access token."
    ):
        client.refresh_access_token()


def test_refresh_access_token_success_with_new_refresh_token(client: FulcraAPI):
    initial_refresh_token = "initial_refresh_token"

    client.fulcra_credentials = FulcraCredentials(
        access_token="initial_access_token",
        access_token_expiration=datetime.datetime.now() - datetime.timedelta(hours=1),
        refresh_token=initial_refresh_token,
    )

    new_access_token = "new_access_token_val"
    new_refresh_token = "new_refresh_token_val"  # Simulating refresh token rotation
    forms = answer_logins(client, token(new_access_token, new_refresh_token))

    result = client.refresh_access_token()

    assert result is True
    assert forms == [
        {
            "client_id": client.oidc.client_id,
            "grant_type": "refresh_token",
            "refresh_token": initial_refresh_token,
            "scope": client.oidc.scope,
        }
    ]

    assert client.get_cached_access_token() == new_access_token
    assert in_an_hour(client.get_cached_access_token_expiration())
    assert client.get_cached_refresh_token() == new_refresh_token


def test_refresh_access_token_success_no_new_refresh_token(client: FulcraAPI):
    initial_refresh_token = "initial_refresh_token_no_rotate"

    client.fulcra_credentials = FulcraCredentials(
        access_token="initial_access_token",
        access_token_expiration=datetime.datetime.now() - datetime.timedelta(hours=1),
        refresh_token=initial_refresh_token,
    )

    new_access_token = "new_access_token_val_no_rotate"
    # Server does not return a new refresh token
    answer_logins(client, token(new_access_token))

    result = client.refresh_access_token()

    assert result is True
    assert client.get_cached_access_token() == new_access_token
    assert in_an_hour(client.get_cached_access_token_expiration())
    # Refresh token should remain the old one
    assert client.get_cached_refresh_token() == initial_refresh_token


def test_refresh_access_token_failure(client: FulcraAPI):
    initial_refresh_token = "initial_refresh_token_fail"

    client.fulcra_credentials = FulcraCredentials(
        access_token="initial_access_token",
        access_token_expiration=datetime.datetime.now() - datetime.timedelta(hours=1),
        refresh_token=initial_refresh_token,
    )

    # Store original token values to check they are not cleared on simple failure
    original_access_token = "original_access_token"
    original_expiration = datetime.datetime.now() - datetime.timedelta(
        hours=1
    )  # Expired
    client.set_cached_access_token(original_access_token)
    client.set_cached_access_token_expiration(original_expiration)

    with (
        patch(
            "fulcra_api.oidc.FulcraOIDCProvider.post_form",
            side_effect=Exception("Token refresh failed"),
        ),
        patch("fulcra_api.oidc.time.sleep"),
    ):
        result = client.refresh_access_token()

    assert result is False
    # Current implementation does not clear tokens on refresh failure, it just returns False.
    assert client.get_cached_access_token() == original_access_token
    assert client.get_cached_access_token_expiration() == original_expiration
    assert client.get_cached_refresh_token() == initial_refresh_token
