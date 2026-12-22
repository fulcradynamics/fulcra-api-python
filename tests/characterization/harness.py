"""
A fake Fulcra backend for characterization tests.

Each test makes one public API call against a client whose HTTP traffic goes
to a `FakeServer`, then compares what happened, every request sent and the
value returned or the exception raised, with a golden file under `golden/`.

The point is to pin down behavior at the HTTP boundary, not at internal
methods like `fulcra_api()`, so the goldens stay valid while the client is
restructured underneath (sans-IO core, sync and async clients, namespaces).
A diff in a golden file is a behavior change; regenerate the files with
`--update-golden` only when the change is intended, and review the diff.
"""

import base64
import dataclasses
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import httpx

from fulcra_api.client import FileDownload

GOLDEN_DIR = Path(__file__).parent / "golden"

USER_ID = "11111111-1111-4111-8111-111111111111"
OTHER_USER_ID = "22222222-2222-4222-8222-222222222222"
THIRD_USER_ID = "33333333-3333-4333-8333-333333333333"

# Recorded request headers. Everything else (host, accept, connection, the
# content-length httpx computes) is transport detail.
RECORDED_HEADERS = ("authorization", "content-type", "user-agent")


def make_jwt(claims: dict) -> str:
    """An unsigned JWT carrying `claims`."""

    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


# Expires in 2100, so it's never refreshed unless a test sets that up.
ACCESS_TOKEN = make_jwt({"exp": 4102444800, "fulcradynamics.com/userid": USER_ID})


Response = Any  # an httpx.Response, a status code, bytes, str, or JSON data


@dataclasses.dataclass
class Route:
    """Answer requests whose method and path (regex, full match) fit."""

    method: str
    path: str
    response: Response | Callable[[httpx.Request], Response]
    host: str | None = None


class FakeServer:
    """An httpx transport handler that records requests and answers by route.

    A request no route matches gets a 599, which shows up in the golden file
    as an error, so a missing route is never silent.
    """

    def __init__(self):
        self.routes: list[Route] = []
        self.requests: list[httpx.Request] = []
        self.answered: dict[int, int] = {}  # route index -> requests answered

    def route(self, method: str, path: str, response, host: str | None = None):
        self.routes.append(Route(method, path, response, host))
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        for index, route in enumerate(self.routes):
            if route.method != request.method:
                continue
            if route.host is not None and route.host != request.url.host:
                continue
            if not re.fullmatch(route.path, request.url.path):
                continue
            answered = self.answered.get(index, 0)
            self.answered[index] = answered + 1
            response = route.response
            if isinstance(response, Sequence):
                response = response.responses[
                    min(answered, len(response.responses) - 1)
                ]
            if callable(response):
                response = response(request)
            return _as_response(response)
        return httpx.Response(599, content=b"no route")


class Sequence:
    """A route response that gives each of `responses` in turn, then the last
    one again. Counted per server, so every run of a case starts over."""

    def __init__(self, *responses):
        self.responses = responses


def _as_response(value) -> httpx.Response:
    if isinstance(value, httpx.Response):
        # A copy: cases are module-level and run more than once (e.g. on both
        # clients), and a response object can only be sent once.
        return httpx.Response(
            value.status_code, headers=value.headers, content=value.content
        )
    if isinstance(value, int):
        return httpx.Response(value, content=b"")
    if isinstance(value, bytes):
        return httpx.Response(200, content=value)
    if isinstance(value, str):
        return httpx.Response(200, content=value.encode())
    return httpx.Response(200, content=json.dumps(value).encode())


def jsonl(records: list[dict]) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in records).encode()


# --- normalizing what happened into JSON ------------------------------------


def describe_request(request: httpx.Request, user_agent: str) -> dict:
    url = request.url
    described: dict[str, Any] = {
        "method": request.method,
        "url": f"{url.scheme}://{url.netloc.decode()}{url.path}",
    }
    query = urllib.parse.parse_qsl(url.query.decode(), keep_blank_values=True)
    if query:
        described["query"] = [f"{k}={v}" for k, v in query]
    headers = {}
    for name in RECORDED_HEADERS:
        if name in request.headers:
            value = request.headers[name]
            if name == "user-agent" and value == user_agent:
                value = "<client user agent>"
            if name == "authorization":
                value = value.replace(ACCESS_TOKEN, "<access token>")
            headers[name] = value
    described["headers"] = headers
    if request.content:
        described["body"] = _describe_body(request)
    return described


def _describe_body(request: httpx.Request):
    content_type = request.headers.get("content-type", "")
    text = request.content.decode("utf-8", errors="backslashreplace")
    if content_type == "application/json":
        return {"json": json.loads(text)}
    if content_type == "application/x-jsonl":
        return {
            "jsonl": [json.loads(line) for line in text.splitlines() if line],
            "ends_with_newline": text.endswith("\n"),
        }
    if content_type == "application/x-www-form-urlencoded":
        return {"form": sorted(urllib.parse.parse_qsl(text, keep_blank_values=True))}
    return {"raw": text}


def describe_value(value):
    """Normalize a returned value (or anything inside it) to JSON data."""
    if isinstance(value, dict):
        return {str(k): describe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [describe_value(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, httpx.Response):
        return {"http_response": {"status": value.status_code, "content": value.text}}
    if isinstance(value, FileDownload):
        # Described like the response it reads, which it used to be
        with value:
            content = value.read().decode()
        return {
            "http_response": {"status": value.response.status_code, "content": content}
        }
    if type(value).__name__ == "DataFrame":
        frame = value.reset_index() if value.index.name else value
        return {
            "dataframe": {
                "index": value.index.name,
                "columns": [str(c) for c in frame.columns],
                "rows": [
                    {str(k): str(v) for k, v in row.items()}
                    for row in frame.to_dict("records")
                ],
            }
        }
    if type(value).__name__ == "ValidationError":
        return {"validation_error": value.message}
    return {"repr": repr(value)}


def describe_exception(exc: BaseException) -> dict:
    described = {"type": type(exc).__name__, "message": str(exc)}
    status = getattr(exc, "status_code", None)
    if status is not None:
        described["status_code"] = status
    return described


# --- golden files ------------------------------------------------------------


class Golden:
    def __init__(self, update: bool):
        self.update = update

    def check(self, name: str, actual: dict):
        path = GOLDEN_DIR / f"{name}.json"
        text = json.dumps(actual, indent=2, sort_keys=True) + "\n"
        if self.update or not path.exists():
            path.write_text(text)
            if not self.update:
                raise AssertionError(
                    f"wrote new golden file {path.name}; review it and rerun"
                )
            return
        expected = json.loads(path.read_text())
        # Compare as stored, so tuples and lists (etc.) can't differ.
        assert json.loads(text) == expected, (
            f"behavior differs from {path.name}; if intended, rerun with "
            "--update-golden and review the diff"
        )
