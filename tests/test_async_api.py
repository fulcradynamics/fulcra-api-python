"""
AsyncFulcraAPI behavior that has no sync counterpart: concurrent requests,
and doing the credentials file's blocking IO off the event loop.

What both clients share (requests sent, results, errors, refresh and retry)
is covered by the characterization tests, which run on both.
"""

import asyncio
import base64
import io
import json
import time

import httpx
import pytest

from fulcra_api.client import AsyncFulcraAPI
from fulcra_api.credentials import FulcraCredentials
from fulcra_api.credentials_store import CredentialsFile
from fulcra_api.exceptions import FulcraAPIError, FulcraTimeoutError

USER_ID = "11111111-1111-4111-8111-111111111111"


def make_jwt(expires_in: float, **claims) -> str:
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    exp = int(time.time() + expires_in)
    return f"{part({'alg': 'none'})}.{part({'exp': exp, 'fulcradynamics.com/userid': USER_ID, **claims})}.sig"


class Server:
    """Answers the token endpoint and any API path, counting each."""

    def __init__(self, api_status=200, token_delay=0.0):
        self.token_requests = 0
        self.api_requests: list[str] = []
        self.api_status = api_status
        self.token_delay = token_delay

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            self.token_requests += 1
            await asyncio.sleep(self.token_delay)
            token = make_jwt(3600, n=self.token_requests)
            return httpx.Response(200, json={"access_token": token, "expires_in": 3600})
        auth = request.headers["authorization"]
        self.api_requests.append(auth)
        if self.api_status == 401 and len(self.api_requests) <= 3:
            return httpx.Response(401)
        return httpx.Response(200, content=b"ok")


def client(server, credentials, **kwargs) -> AsyncFulcraAPI:
    return AsyncFulcraAPI(
        oidc_domain="auth.example",
        oidc_audience="https://api.example/",
        credentials=credentials,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
        **kwargs,
    )


def expired() -> FulcraCredentials:
    return FulcraCredentials(access_token=make_jwt(-10), refresh_token="rt")


def test_concurrent_requests_share_one_refresh():
    server = Server(token_delay=0.05)
    api = client(server, expired())

    async def main():
        return await asyncio.gather(*(api.fulcra_api("/p") for _ in range(5)))

    assert asyncio.run(main()) == [b"ok"] * 5
    assert server.token_requests == 1
    assert len(set(server.api_requests)) == 1  # all sent the refreshed token


def test_concurrent_401s_share_one_refresh():
    server = Server(api_status=401, token_delay=0.05)
    api = client(
        server, FulcraCredentials(access_token=make_jwt(3600), refresh_token="rt")
    )

    async def main():
        return await asyncio.gather(*(api.fulcra_api("/p") for _ in range(3)))

    assert asyncio.run(main()) == [b"ok"] * 3
    assert server.token_requests == 1


def test_refresh_is_saved_to_the_credentials_store(tmp_path):
    store = CredentialsFile(tmp_path / "credentials.json")
    store.save(expired())
    server = Server()
    api = client(server, store.load(), credentials_store=store)

    assert asyncio.run(api.fulcra_api("/p")) == b"ok"
    assert server.token_requests == 1
    assert store.load().access_token == api.fulcra_credentials.access_token
    assert store.load().refresh_token == "rt"


def test_a_token_another_process_refreshed_is_reused(tmp_path):
    store = CredentialsFile(tmp_path / "credentials.json")
    held = expired()
    fresh = FulcraCredentials(access_token=make_jwt(3600), refresh_token="rt2")
    store.save(fresh)
    server = Server()
    api = client(server, held, credentials_store=store)

    assert asyncio.run(api.fulcra_api("/p")) == b"ok"
    assert server.token_requests == 0
    assert server.api_requests == [f"Bearer {fresh.access_token}"]


def test_a_failed_refresh_releases_the_store_lock(tmp_path):
    store = CredentialsFile(tmp_path / "credentials.json")
    store.save(expired())

    def rejecting(request):
        return httpx.Response(403, json={"error": "invalid_grant"})

    api = client(rejecting, store.load(), credentials_store=store)
    with pytest.raises(Exception, match="invalid_grant"):
        asyncio.run(api.fulcra_api("/p"))
    with store.lock():  # would time out if still held
        pass


def test_refresh_callback_is_called():
    seen = []
    api = client(Server(), expired(), refresh_callback=seen.append)
    asyncio.run(api.refresh_credentials())
    assert seen == [api.fulcra_credentials]


def test_closes_only_a_client_it_created():
    own = AsyncFulcraAPI(credentials=expired())
    given = httpx.AsyncClient()
    theirs = AsyncFulcraAPI(credentials=expired(), http_client=given)

    async def main():
        async with own, theirs:
            pass

    asyncio.run(main())
    assert own.http_client.is_closed
    assert not given.is_closed


def test_login_methods_get_a_blocking_client():
    api = AsyncFulcraAPI()
    assert isinstance(api.http_client, httpx.AsyncClient)
    assert isinstance(api.oidc.http_client, httpx.Client)


def test_methods_without_io_are_plain():
    api = AsyncFulcraAPI(credentials=FulcraCredentials(access_token=make_jwt(3600)))
    assert api.get_fulcra_userid() == USER_ID
    assert api.get_cached_access_token() == api.fulcra_credentials.access_token


def test_access_token_expiration_is_not_checked_until_a_request():
    # Constructing a client with an expired token and no refresh token is
    # fine; the request is what fails.
    api = client(Server(), FulcraCredentials(access_token=make_jwt(-10)))
    with pytest.raises(Exception, match="No refresh token"):
        asyncio.run(api.fulcra_api("/p"))


def test_unauthenticated_requests_skip_the_token():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b"ok")

    api = client(handler, None)
    assert asyncio.run(api.fulcra_api("/public", authenticated=False)) == b"ok"
    assert "authorization" not in seen[0].headers


def test_a_file_is_uploaded_in_chunks_off_the_event_loop():
    from fulcra_api.client import _async

    size = 3 * _async.UPLOAD_CHUNK_SIZE + 5
    received = {}

    class CountingFile(io.BytesIO):
        reads = 0

        def read(self, n=-1):
            CountingFile.reads += 1
            return super().read(n)

    async def handler(request):
        if request.url.host == "upload.example":
            body = await request.aread()
            received.update(size=len(body), length=request.headers["content-length"])
            return httpx.Response(200)
        return httpx.Response(200, json={"url": "https://upload.example/x"})

    api = client(handler, FulcraCredentials(access_token=make_jwt(3600)))
    data = CountingFile(b"x" * size)
    asyncio.run(api.files.upload(data, "application/octet-stream", size, "/big.bin"))

    assert received == {"size": size, "length": str(size)}
    assert CountingFile.reads == 5  # four chunks, then the empty read at the end


def test_a_file_is_downloaded_as_it_arrives():
    chunks = [b"one-", b"two-", b"three"]
    sent: list[bytes] = []
    paths: list[str] = []

    async def handler(request):
        paths.append(request.url.path)

        async def body():
            for chunk in chunks:
                sent.append(chunk)
                yield chunk

        return httpx.Response(200, content=body())

    api = client(handler, FulcraCredentials(access_token=make_jwt(3600)))

    async def download():
        async with await api.files.download("file-123") as f:
            assert sent == []
            first = await f.aread(3)
            rest = [chunk async for chunk in f.aiter_bytes()]
        return f, first, rest

    f, first, rest = asyncio.run(download())
    assert first == b"one"
    assert rest == [b"-", b"two-", b"three"]
    assert f.closed and f.response.is_closed
    assert paths == ["/input/v1/file_upload/file-123/download"]


def test_closing_an_async_download_early_releases_it():
    async def handler(request):
        async def body():
            yield b"a"
            yield b"b"

        return httpx.Response(200, content=body())

    api = client(handler, FulcraCredentials(access_token=make_jwt(3600)))

    async def download():
        f = await api.files.download("file-123")
        assert await f.aread(1) == b"a"
        await f.aclose()
        return f

    f = asyncio.run(download())
    assert f.closed and f.response.is_closed


class _Body(httpx.AsyncByteStream):
    """A response body that records being closed, and can time out partway."""

    def __init__(self, stalls: bool = False):
        self.stalls = stalls
        self.closed = False

    async def __aiter__(self):
        yield b"partial"
        if self.stalls:
            raise httpx.ReadTimeout("timed out")

    async def aclose(self):
        self.closed = True


def _download_answered_with(status: int, body: _Body):
    async def handler(request):
        return httpx.Response(status, stream=body)

    api = client(handler, FulcraCredentials(access_token=make_jwt(3600)))
    return asyncio.run(api.files.download("file-123"))


@pytest.mark.parametrize("status", [302, 304])
def test_an_async_download_answered_with_an_unfollowed_redirect_is_released(status):
    body = _Body()  # and no Location to follow
    with pytest.raises(FulcraAPIError) as exc_info:
        _download_answered_with(status, body)
    assert exc_info.value.status_code == status
    assert exc_info.value.body == b"partial"
    assert body.closed


def test_a_timeout_reading_a_refused_async_downloads_body_is_released():
    body = _Body(stalls=True)
    with pytest.raises(FulcraTimeoutError):
        _download_answered_with(500, body)
    assert body.closed


def test_dataframe_methods_are_sync_only():
    """The async client returns plain data: each DataFrame method's `_rows`
    counterpart is there instead."""
    from fulcra_api.client import FulcraDataFrameMixin

    api = AsyncFulcraAPI()
    for name in ("metric_time_series", "sleep_cycles", "sleep_stages", "sleep_agg"):
        assert name in vars(FulcraDataFrameMixin)
        assert not hasattr(api, name)
        assert hasattr(api, f"{name}_rows")
