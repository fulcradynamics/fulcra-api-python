"""A login replaces a session, even when the previous session is refreshing."""

import asyncio
import datetime
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, local

import httpx
import pytest

from fulcra_api.client import AsyncFulcraAPI, FulcraAPI
from fulcra_api.credentials import FulcraCredentials
from fulcra_api.credentials_store import CredentialsFile
from fulcra_api.exceptions import FulcraError

REDIRECT = "https://example.org/callback"


def login_response():
    return httpx.Response(
        200,
        json={"access_token": "B", "refresh_token": "B-refresh", "expires_in": 3600},
    )


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("flow", ["device", "code"])
def test_login_replaces_the_stored_session(tmp_path, monkeypatch, kind, flow):
    store = CredentialsFile(tmp_path / "credentials.json")
    store.save(
        FulcraCredentials(
            access_token="A",
            refresh_token="A-refresh",
            access_token_expiration=datetime.datetime.now()
            + datetime.timedelta(hours=1),
        )
    )
    monkeypatch.setattr("webbrowser.open_new_tab", lambda uri: True)
    refreshes = []

    def serve(request):
        if request.url.path == "/oauth/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "device",
                    "verification_uri_complete": "https://example.org/activate",
                    "user_code": "code",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        if b"grant_type=refresh_token" in request.content:
            refreshes.append(request.content)
            return httpx.Response(200, json={"access_token": "B2", "expires_in": 3600})
        return login_response()

    def login(api):
        if flow == "device":
            return api.authorize()
        return api.authorize_with_authorization_code("code", REDIRECT)

    def check_login():
        saved = store.load()
        assert saved is not None
        assert (saved.access_token, saved.refresh_token) == ("B", "B-refresh")

    transport = httpx.MockTransport(serve)
    if kind == "sync":
        with httpx.Client(transport=transport) as http:
            api = FulcraAPI(http_client=http, credentials_store=store)
            login(api)
            check_login()
            api.refresh_credentials()
    else:

        async def run():
            async with httpx.AsyncClient(transport=transport) as http:
                api = AsyncFulcraAPI(http_client=http, credentials_store=store)
                await login(api)
                check_login()
                await api.refresh_credentials()

        asyncio.run(run())

    assert len(refreshes) == 1
    assert b"refresh_token=B-refresh" in refreshes[0]
    refreshed = store.load()
    assert refreshed is not None
    assert (refreshed.access_token, refreshed.refresh_token) == ("B2", "B-refresh")


def test_failed_save_does_not_install_the_new_session(tmp_path, monkeypatch):
    store = CredentialsFile(tmp_path / "credentials.json")
    original = FulcraCredentials(access_token="A", refresh_token="A-refresh")
    store.save(original)

    def fail_save(credentials):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", fail_save)
    with httpx.Client(
        transport=httpx.MockTransport(lambda r: login_response())
    ) as http:
        api = FulcraAPI(http_client=http, credentials=original, credentials_store=store)
        with pytest.raises(OSError, match="disk full"):
            api.authorize_with_authorization_code("code", REDIRECT)
        assert api.fulcra_credentials is original
        assert store.load() == original


@pytest.mark.parametrize("kind", ["sync", "async"])
@pytest.mark.parametrize("overlap", ["refresh", "rotation", "401"])
def test_request_cannot_switch_sessions(kind, overlap):
    callbacks = []
    requests = []
    original = FulcraCredentials(access_token="A", refresh_token="A-refresh")
    if overlap == "401":
        original.access_token_expiration = datetime.datetime.now() + datetime.timedelta(
            hours=1
        )

    def wait_for_login(request):
        if overlap == "401":
            return request.headers.get("authorization") == "Bearer A"
        return b"grant_type=refresh_token" in request.content

    def late_response():
        if overlap == "401":
            return httpx.Response(401)
        body = {"access_token": "A2", "expires_in": 3600}
        if overlap == "rotation":
            body["refresh_token"] = "A2-refresh"
        return httpx.Response(200, json=body)

    def serve(request):
        if request.url.path == "/oauth/token":
            return login_response()
        requests.append(request.headers["authorization"])
        return httpx.Response(200, json={})

    # Finish login B while A waits for a token exchange or an API response.
    def run_sync():
        started, release = Event(), Event()

        def handle(request):
            if wait_for_login(request):
                started.set()
                assert release.wait(5)
                return late_response()
            return serve(request)

        with httpx.Client(transport=httpx.MockTransport(handle)) as http:
            api = FulcraAPI(
                http_client=http,
                credentials=original,
                refresh_callback=callbacks.append,
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(api.user.info)
                try:
                    assert started.wait(5)
                    api.authorize_with_authorization_code("code", REDIRECT)
                finally:
                    release.set()
                with pytest.raises(FulcraError, match="Session changed"):
                    pending.result()
            api.user.info()
            return api.fulcra_credentials

    async def run_async():
        started, release = asyncio.Event(), asyncio.Event()

        async def handle(request):
            if wait_for_login(request):
                started.set()
                await release.wait()
                return late_response()
            return serve(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            api = AsyncFulcraAPI(
                http_client=http,
                credentials=original,
                refresh_callback=callbacks.append,
            )
            pending = asyncio.create_task(api.user.info())
            await asyncio.wait_for(started.wait(), 5)
            await api.authorize_with_authorization_code("code", REDIRECT)
            release.set()
            with pytest.raises(FulcraError, match="Session changed"):
                await pending
            await api.user.info()
            return api.fulcra_credentials

    creds = run_sync() if kind == "sync" else asyncio.run(run_async())
    assert creds is not None
    assert (creds.access_token, creds.refresh_token) == ("B", "B-refresh")
    assert callbacks == []
    assert requests == ["Bearer B"]


@pytest.mark.parametrize("trigger", ["expiry", "401"])
def test_sync_requests_share_one_refresh(trigger, monkeypatch):
    both = Barrier(2, timeout=5)
    original = FulcraCredentials(access_token="A", refresh_token="R")
    if trigger == "expiry":
        # Both callers see the expired token before either can replace it.
        seen = local()

        def expired(*args):
            if not hasattr(seen, "checked"):
                seen.checked = True
                both.wait()
            return True

        monkeypatch.setattr(original, "is_expired", expired)
    else:
        original.access_token_expiration = datetime.datetime.now() + datetime.timedelta(
            hours=1
        )

    exchanges = []

    def handle(request):
        if request.url.path == "/oauth/token":
            exchanges.append(request.content)
            return httpx.Response(
                200,
                json={"access_token": "A2", "refresh_token": "R2", "expires_in": 3600},
            )
        if request.headers["authorization"] == "Bearer A":
            both.wait()
            return httpx.Response(401)
        return httpx.Response(200, json={"auth": request.headers["authorization"]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        api = FulcraAPI(http_client=http, credentials=original)
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(api.user.info) for _ in range(2)]
            assert [call.result() for call in calls] == [{"auth": "Bearer A2"}] * 2
    assert len(exchanges) == 1


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_failed_login_during_refresh_preserves_rotation(tmp_path, kind):
    store = CredentialsFile(tmp_path / "credentials.json")
    original = FulcraCredentials(access_token="A", refresh_token="R")
    store.save(original)

    def reject():
        return httpx.Response(403, json={"error": "invalid_grant"})

    def rotated():
        return httpx.Response(
            200, json={"access_token": "A2", "refresh_token": "R2", "expires_in": 3600}
        )

    # Reject a code exchange after the refresh starts but before it returns R2.
    def run_sync():
        def handle(request):
            if b"grant_type=authorization_code" in request.content:
                return reject()
            with pytest.raises(Exception, match="Failed to exchange"):
                api.authorize_with_authorization_code("bad", REDIRECT)
            return rotated()

        with httpx.Client(transport=httpx.MockTransport(handle)) as http:
            api = FulcraAPI(
                http_client=http, credentials=original, credentials_store=store
            )
            api.refresh_credentials()
            return api.fulcra_credentials

    async def run_async():
        async def handle(request):
            if b"grant_type=authorization_code" in request.content:
                return reject()
            with pytest.raises(Exception, match="Failed to exchange"):
                await api.authorize_with_authorization_code("bad", REDIRECT)
            return rotated()

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            api = AsyncFulcraAPI(
                http_client=http, credentials=original, credentials_store=store
            )
            await api.refresh_credentials()
            return api.fulcra_credentials

    creds = run_sync() if kind == "sync" else asyncio.run(run_async())
    saved = store.load()
    assert creds is not None and saved is not None
    assert creds.refresh_token == saved.refresh_token == "R2"
