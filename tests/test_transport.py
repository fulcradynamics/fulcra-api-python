"""
The sans-IO transport: API methods written as `Steps` (generators that yield
requests) and the client's `_run`, which performs them.
"""

import io
import json

import httpx
import pytest

from fulcra_api.client._transport import Request, Upload, encode_body, single
from fulcra_api.exceptions import FulcraAPIError, FulcraTimeoutError

from .conftest import offline_client


def client_for(handler):
    return offline_client(
        http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def test_steps_get_each_response_and_return_a_result():
    def handler(request):
        return httpx.Response(200, json={"n": int(request.url.params["n"])})

    def steps():
        first = yield Request("/count", query={"n": "1"})
        second = yield Request("/count", query={"n": str(first.json()["n"] + 1)})
        return [first.json()["n"], second.json()["n"]]

    assert client_for(handler)._run(steps()) == [1, 2]


def test_a_failed_request_is_thrown_into_the_steps():
    def handler(request):
        if request.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=b"fallback")

    def steps():
        try:
            yield Request("/missing")
        except FulcraAPIError as exc:
            assert exc.status_code == 404
            response = yield Request("/fallback")
            return response.content

    assert client_for(handler)._run(steps()) == b"fallback"


def test_an_unhandled_error_propagates_with_its_cause():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = client_for(handler)
    with pytest.raises(FulcraTimeoutError) as excinfo:
        client._run(single(Request("/slow")))
    assert isinstance(excinfo.value.__cause__, httpx.ReadTimeout)
    assert excinfo.value.url == client._api_url("/slow")


def test_steps_that_make_no_request():
    def steps():
        return "done"
        yield  # a generator

    assert client_for(lambda r: pytest.fail("no request"))._run(steps()) == "done"


def test_an_upload_streams_a_file_without_the_access_token():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200)

    client_for(handler)._run(
        single(Upload("https://storage.example/x", io.BytesIO(b"abc"), "text/plain", 3))
    )
    [request] = seen
    assert request.read() == b"abc"
    assert "authorization" not in request.headers
    assert request.headers["content-length"] == "3"


@pytest.mark.parametrize(
    "data, content_type, expected",
    [
        (None, "application/json", None),
        ({"a": 1}, "application/json", b'{"a": 1}'),
        ([{"a": 1}, {"b": 2}], "application/x-jsonl", b'{"a": 1}\n{"b": 2}\n'),
        ({"a": 1}, "application/x-jsonl", b'{"a": 1}\n'),
    ],
)
def test_encode_body(data, content_type, expected):
    assert encode_body(data, content_type) == expected
    if expected and content_type == "application/json":
        assert json.loads(expected) == data
