"""
Shared fixtures and helpers for the fulcra-api tests.

`fulcra_client` lives here rather than in each test module so that a run
covering several modules performs one device login instead of one per module.

Tests that use `fulcra_client` talk to a real backend and need someone to
finish a device login in a browser, so they're marked `live` and skipped by
default. CI runs everything else. Run them locally with:

    uv run pytest --live
"""

import datetime
import json
import re

import httpx
import pytest

from fulcra_api.core import FulcraAPI
from fulcra_api.credentials import FulcraCredentials


def pytest_addoption(parser):
    parser.addoption(
        "--live",
        action="store_true",
        help="also run tests against a real Fulcra backend (needs a device login)",
    )
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite the characterization tests' golden files from current behavior",
    )


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "live: talks to a real Fulcra backend; run with --live"
    )


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "fulcra_client" in item.fixturenames:
            item.add_marker(pytest.mark.live)
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs a real Fulcra backend and a login; run with --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def fulcra_client() -> FulcraAPI:
    """An authorized client, for the tests that talk to a real backend."""
    fulcra = FulcraAPI()
    fulcra.authorize()
    return fulcra


def _refuse(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected network request: {request.method} {request.url}")


def offline_client(**kwargs) -> FulcraAPI:
    """A client holding a fake token, for tests that never reach the network.

    Any request it makes fails the test, unless the test gives it somewhere
    to go (`http_client=`, `capture_request` or `fake_backend`).
    """
    kwargs.setdefault(
        "http_client", httpx.Client(transport=httpx.MockTransport(_refuse))
    )
    return FulcraAPI(
        credentials=FulcraCredentials(
            access_token="fake-token",
            access_token_expiration=datetime.datetime.now()
            + datetime.timedelta(hours=1),
        ),
        **kwargs,
    )


def _decode_body(request: httpx.Request):
    if not request.content:
        return None
    text = request.content.decode()
    if request.headers.get("content-type") == "application/x-jsonl":
        return [json.loads(line) for line in text.splitlines() if line]
    return json.loads(text)


def _query(request: httpx.Request) -> dict:
    """The query parameters; a repeated parameter's values as a list."""
    query: dict = {}
    for key, value in request.url.params.multi_items():
        if key in query:
            query[key] = (
                [*query[key], value]
                if isinstance(query[key], list)
                else [query[key], value]
            )
        else:
            query[key] = value
    return query


def capture_request(client, response: bytes = b"{}") -> dict:
    """Point the client's HTTP at a dict instead of the network.

    The dict holds the last request's ``path``, ``method``, ``data`` (the
    decoded body) and ``query``. `response` is the raw body the fake answers
    with, for callers that parse it.
    """
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["method"] = request.method
        captured["data"] = _decode_body(request)
        captured["query"] = _query(request)
        return httpx.Response(200, content=response)

    _route_api_requests(client, handler)
    return captured


def _route_api_requests(client, handler) -> None:
    """Send `client`'s requests to the Fulcra API to `handler`, and any other
    (e.g. a file's upload to storage) where they went before. `client` can be
    a group participant, which makes its requests through its client."""
    client = getattr(client, "client", client)
    previous = client.http_client

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.host == client.fulcra_api_domain:
            return handler(request)
        return previous.send(request)

    client.http_client = httpx.Client(transport=httpx.MockTransport(route))


class FakeBackend:
    """A fake Fulcra API that answers what recording and reading records need,
    and remembers what was sent. Install it with `fake_backend(client)`.

    - ``schemas``: data type id -> the record schema to serve, or a status
      code to fail with. Types not listed get ``default_schema`` (which by
      default accepts anything).
    - ``sent``: the last record upload: ``data_type``, ``records``,
      ``api_version`` and ``delivery`` (None when not given); ``uploads``
      lists them all.
    - ``record_queries``: each PromQL query, as ``(query, fulcra_userid)``;
      ``records_response`` is the JSONL to answer with (bytes or an
      ``httpx.Response``, or a function of the query and user id giving one).
    - ``tags``: the user's tags; creating one adds it with id ``tag-<name>``.
    - ``data_type_request``: the last v1 data type create or update:
      ``base_type``, ``id`` (for an update) and ``body``. Answered with
      ``data_type_response``.
    - ``annotation_request``: the body of the last annotation created.
      Answered with ``annotation_response``.
    - ``routes``: ``(method, path) -> JSON`` for anything else. Any other
      request fails the test.
    """

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.schemas: dict = {}
        self.default_schema: dict | int = {}
        self.sent: dict = {}
        self.uploads: list[dict] = []
        self.record_queries: list[tuple] = []
        self.records_response = b""
        self.tags: list[dict] = []
        self.data_type_request: dict = {}
        self.data_type_response: dict = {"id": "x"}
        self.annotation_request: dict = {}
        self.annotation_response: dict = {"id": "x"}
        self.routes: dict = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if method == "GET" and (
            m := re.fullmatch(r"/data/v1/catalog/(.+)/(v[^/]+)/schema", path)
        ):
            schema = self.schemas.get(m.group(1), self.default_schema)
            if isinstance(schema, int):
                return httpx.Response(schema, json={"detail": "schema not found"})
            return httpx.Response(200, json=schema)
        if method == "POST" and (m := re.fullmatch(r"/ingest/v1/record/(.+)", path)):
            upload = {
                "data_type": m.group(1),
                "records": _decode_body(request),
                "api_version": request.url.params.get("api_version"),
                "delivery": request.url.params.get("delivery"),
            }
            self.uploads.append(upload)
            self.sent.clear()
            self.sent.update(upload)
            return httpx.Response(200, json={"upload_id": "upload-1"})
        if method == "GET" and path == "/data/v1/records":
            query, user = request.url.params["q"], request.url.params.get(
                "fulcra_userid"
            )
            self.record_queries.append((query, user))
            body = self.records_response
            if callable(body):
                body = body(query, user)
            if isinstance(body, httpx.Response):
                return body
            return httpx.Response(200, content=body)
        if path == "/user/v1alpha1/tag":
            if method == "GET":
                return httpx.Response(200, json=self.tags)
            name = json.loads(request.content)["name"]
            tag = {"id": f"tag-{name}", "name": name}
            self.tags.append(tag)
            return httpx.Response(200, json=tag)
        if m := re.fullmatch(r"/input/v1/data_type/([^/]+)(?:/([^/]+))?", path):
            self.data_type_request.clear()
            self.data_type_request["base_type"] = m.group(1)
            if m.group(2):
                self.data_type_request["id"] = m.group(2)
            self.data_type_request["body"] = _decode_body(request)
            return httpx.Response(200, json=self.data_type_response)
        if method == "POST" and path == "/user/v1alpha1/annotation":
            self.annotation_request.clear()
            self.annotation_request.update(_decode_body(request))
            return httpx.Response(200, json=self.annotation_response)
        if (method, path) in self.routes:
            return httpx.Response(200, json=self.routes[(method, path)])
        raise AssertionError(f"FakeBackend has no route for {method} {request.url}")


def fake_backend(client) -> FakeBackend:
    """Point the client's (or group participant's) API requests at a new
    `FakeBackend`, and return it."""
    backend = FakeBackend()
    _route_api_requests(client, backend)
    return backend
