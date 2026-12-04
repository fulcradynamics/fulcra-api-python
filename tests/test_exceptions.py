"""Tests for the transport-independent Fulcra exception hierarchy and boundary translation."""

import io

import httpx
import pytest
from click.testing import CliRunner

import fulcra_api
from fulcra_api.cli import EXIT_REAUTH_REQUIRED, cli
from fulcra_api.cli.commands import list_calendars
from fulcra_api.core import FulcraAPI
from fulcra_api.credentials_store import CredentialsFile
from fulcra_api.exceptions import (
    FulcraAPIError,
    FulcraAuthError,
    FulcraAuthUnavailable,
    FulcraError,
    FulcraHTTPError,
    FulcraReauthRequired,
    FulcraRequestError,
    FulcraTimeoutError,
)
from fulcra_api.oidc import (
    FulcraAuthError as OidcAuthError,
    FulcraAuthUnavailable as OidcAuthUnavailable,
    FulcraOIDCProvider,
    FulcraReauthRequired as OidcReauthRequired,
)

from .conftest import capture_request, offline_client


def test_exception_hierarchy_and_exports():
    assert issubclass(FulcraAuthError, FulcraError)
    assert issubclass(FulcraReauthRequired, FulcraAuthError)
    assert issubclass(FulcraAuthUnavailable, FulcraAuthError)

    assert issubclass(FulcraHTTPError, FulcraError)
    assert issubclass(FulcraAPIError, FulcraHTTPError)
    assert issubclass(FulcraRequestError, FulcraHTTPError)
    assert issubclass(FulcraTimeoutError, FulcraRequestError)

    # Auth errors are distinct from HTTP errors so catching FulcraHTTPError
    # never accidentally swallows auth refresh failures.
    assert not issubclass(FulcraAuthError, FulcraHTTPError)

    # Backwards-compatible re-exports from fulcra_api.oidc and package root
    assert OidcAuthError is FulcraAuthError
    assert OidcReauthRequired is FulcraReauthRequired
    assert OidcAuthUnavailable is FulcraAuthUnavailable
    for name in (
        "FulcraError",
        "FulcraAuthError",
        "FulcraReauthRequired",
        "FulcraAuthUnavailable",
        "FulcraHTTPError",
        "FulcraAPIError",
        "FulcraRequestError",
        "FulcraTimeoutError",
    ):
        assert hasattr(fulcra_api, name)


def test_api_error_properties_and_formatting():
    err = FulcraAPIError(
        422,
        "Unprocessable Entity",
        body=b'{"detail": "id must be a UUID"}',
        headers={"X-Request-Id": "req-1"},
        url="https://api.example/v1/x",
        method="POST",
    )
    assert err.status_code == 422
    assert err.reason == "Unprocessable Entity"
    assert err.body == b'{"detail": "id must be a UUID"}'
    assert err.text == '{"detail": "id must be a UUID"}'
    assert err.json() == {"detail": "id must be a UUID"}
    assert err.headers == {"X-Request-Id": "req-1"}
    assert err.url == "https://api.example/v1/x"
    assert err.method == "POST"
    assert err.detail == "id must be a UUID"
    assert str(err) == "HTTP 422: id must be a UUID"


def test_api_error_detail_variants():
    validation = FulcraAPIError(
        422,
        "Unprocessable Entity",
        body='{"detail": [{"msg": "Field required"}, {"msg": "Must be positive"}]}',
    )
    assert validation.detail == "Field required; Must be positive"
    assert str(validation) == "HTTP 422: Field required; Must be positive"

    plain = FulcraAPIError(502, "Bad Gateway", body=b"upstream down")
    assert plain.detail == "upstream down"
    assert str(plain) == "HTTP 502: upstream down"

    empty_with_reason = FulcraAPIError(500, "Internal Server Error")
    assert empty_with_reason.detail == "HTTP 500: Internal Server Error"
    assert str(empty_with_reason) == "HTTP 500: Internal Server Error"

    empty_without_reason = FulcraAPIError(503)
    assert empty_without_reason.detail == "HTTP 503"
    assert str(empty_without_reason) == "HTTP 503"


def test_fulcra_api_translates_http_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-Trace": "abc"},
            json={"detail": "not allowed"},
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(FulcraAPIError) as excinfo:
        offline_client(http_client=http_client).fulcra_api("/user/v1alpha1/info")

    err = excinfo.value
    assert err.status_code == 403
    assert err.reason == "Forbidden"
    assert err.detail == "not allowed"
    assert err.headers.get("x-trace") == "abc"
    assert err.method == "GET"
    assert err.url is not None and err.url.endswith("/user/v1alpha1/info")
    assert isinstance(err.__cause__, httpx.HTTPStatusError)


@pytest.mark.parametrize(
    ("transport_exc", "expected_cls"),
    [
        (httpx.ConnectError("DNS lookup failed"), FulcraRequestError),
        (httpx.ConnectTimeout("connect timed out"), FulcraTimeoutError),
        (httpx.ReadTimeout("read timed out"), FulcraTimeoutError),
        (httpx.RemoteProtocolError("peer closed"), FulcraRequestError),
    ],
)
def test_fulcra_api_translates_transport_errors(transport_exc, expected_cls):
    def handler(request: httpx.Request) -> httpx.Response:
        raise transport_exc

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(expected_cls) as excinfo:
        offline_client(http_client=http_client).fulcra_api("/user/v1alpha1/info")

    assert isinstance(excinfo.value, FulcraHTTPError)
    assert excinfo.value.method == "GET"
    assert excinfo.value.__cause__ is transport_exc


def test_upload_file_translates_presigned_upload_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(413, content=b"too big")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = offline_client(http_client=http_client)
    capture_request(client, response=b'{"url": "https://upload.example/x"}')

    with pytest.raises(FulcraAPIError) as excinfo:
        client.upload_file(io.BytesIO(b"hi"), "text/plain", 2, "/notes/a.txt")

    assert excinfo.value.status_code == 413
    assert excinfo.value.detail == "too big"
    assert excinfo.value.url == "https://upload.example/x"


def test_oidc_translates_http_and_transport_errors():
    def fail_http(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_request"})

    provider = FulcraOIDCProvider(
        domain="auth.example",
        client_id="cid",
        scope="openid",
        audience="aud",
        http_client=httpx.Client(transport=httpx.MockTransport(fail_http)),
    )
    with pytest.raises(FulcraAPIError) as excinfo:
        provider.get_device_code()
    assert excinfo.value.status_code == 400
    assert excinfo.value.json() == {"error": "invalid_request"}

    def fail_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    provider.http_client = httpx.Client(transport=httpx.MockTransport(fail_timeout))
    with pytest.raises(FulcraTimeoutError):
        provider.get_token("refresh_token", {"refresh_token": "rt"})


def test_fulcra_api_path_without_leading_slash():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=b"{}")

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    offline_client(http_client=http_client).fulcra_api("user/v1alpha1/preferences")
    assert seen == ["https://api.fulcradynamics.com/user/v1alpha1/preferences"]


def test_cli_formats_request_errors_cleanly():
    client = offline_client()

    def refuse():
        raise FulcraTimeoutError("connection timed out")

    client.calendars = refuse
    result = CliRunner().invoke(list_calendars, [], obj=client)

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "connection timed out" in result.output


def test_cli_auth_error_keeps_dedicated_exit_code(monkeypatch, tmp_path):
    CredentialsFile(tmp_path / "credentials.json").save(
        offline_client().fulcra_credentials
    )

    def fail(self):
        raise FulcraReauthRequired("invalid_grant")

    monkeypatch.setattr(FulcraAPI, "calendars", fail)

    result = CliRunner().invoke(
        cli, ["--config-path", str(tmp_path), "calendars"]
    )
    assert result.exit_code == EXIT_REAUTH_REQUIRED
    assert "invalid_grant" in result.output
