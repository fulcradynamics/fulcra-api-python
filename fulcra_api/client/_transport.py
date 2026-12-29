"""
Requests as data, for a client that keeps its logic apart from its IO.

An API method describes the HTTP it needs as `Steps`: a generator that yields
a `Request` (or an `Upload`, or a login's `FormPost`) for each call it makes,
receives the `httpx.Response` back, and returns the method's result; and a
`Sleep` where it waits (a login, polling for the user's approval). A successful
login yields a `Login` to install and persist its credentials. The method never
touches the network, so the same steps run on a blocking client or an async
one: each client's `_run` performs them in its own way.

When a request fails, the client throws the error (a `FulcraError`) into the
generator at the `yield`, so a method can handle it like any exception, e.g.
turning a 404 into a "not found" `ValueError`.

Nothing in this module does IO.
"""

import dataclasses
import json
from typing import Any, Callable, Generator, Optional, TypeVar, Union

import httpx

from ..credentials import FulcraCredentials
from ..exceptions import FulcraError, FulcraRequestError, FulcraTimeoutError
from ._common import _from_httpx_status_error

_T = TypeVar("_T")


@dataclasses.dataclass(frozen=True)
class Request:
    """A call to the Fulcra API.

    Params:
        path: The URL path, e.g. `/data/v1/catalog`; a missing leading `/`
            is added.
        method: The HTTP method.
        query: Query parameters; an empty dict sends none.
        data: A body to serialize as `content_type` (JSON, or JSON lines for
            `application/x-jsonl`); None sends no body.
        content_type: The body's content type.
        authenticated: Send the access token, refreshing it first if it's
            about to expire. False only for public endpoints.
        stream: Hand back a successful response with its body unread, for
            reading in pieces. The steps then own an open connection, and
            must pass it on to their caller to close (as `files.download`
            does, in a `FileDownload`). An unsuccessful response is read and
            closed before its error is raised.
    """

    path: str
    method: str = "GET"
    query: Optional[dict] = None
    data: Any = None
    content_type: str = "application/json"
    authenticated: bool = True
    stream: bool = False


@dataclasses.dataclass(frozen=True)
class Upload:
    """A file's contents, sent to the presigned storage URL the API gave out.

    Sent without the access token.
    """

    url: str
    content: Any
    content_type: str
    size: int


@dataclasses.dataclass(frozen=True)
class FormPost:
    """A form POSTed to the login service, without the access token."""

    url: str
    form: dict


@dataclasses.dataclass(frozen=True)
class Sleep:
    """Wait before the next step."""

    seconds: float


@dataclasses.dataclass(frozen=True)
class Login:
    """Commit a new session, saving it under the credentials file lock if set."""

    credentials: FulcraCredentials = dataclasses.field(repr=False)


# The steps of an API method: yields what to send, is sent each response, and
# returns the method's result.
Steps = Generator[Union[Request, Upload, FormPost, Sleep, Login], httpx.Response, _T]


def single(
    request: Union[Request, Upload],
    parse: Callable[[httpx.Response], _T] = lambda response: response.content,
) -> Steps[_T]:
    """The steps of a method that makes one request and parses its response."""
    response = yield request
    return parse(response)


@dataclasses.dataclass
class PreparedRequest:
    """The arguments of one `httpx` request, ready for a client to send."""

    method: str
    url: str
    headers: dict
    params: Optional[dict] = None
    content: Any = None
    timeout: Any = httpx.USE_CLIENT_DEFAULT
    follow_redirects: Any = httpx.USE_CLIENT_DEFAULT

    def send_kwargs(self) -> dict:
        """Keyword arguments for `httpx.Client.request` (or the async one)."""
        # Not dataclasses.asdict: that deep-copies, and content can be a file.
        return {f.name: getattr(self, f.name) for f in dataclasses.fields(self)}

    def build_kwargs(self) -> dict:
        """Keyword arguments for `httpx.Client.build_request` (or the async
        one): `send_kwargs` without `follow_redirects`, which goes to `send`."""
        kwargs = self.send_kwargs()
        del kwargs["follow_redirects"]
        return kwargs


def encode_body(data: Any, content_type: str) -> Optional[bytes]:
    """Serialize a request body, or None for no body."""
    if data is None:
        return None
    if content_type == "application/x-jsonl":
        # Convert to JSONL (newline-delimited JSON)
        if isinstance(data, list):
            ds = "\n".join(json.dumps(record) for record in data).encode("UTF-8")
        else:
            # Single dict as JSONL
            ds = json.dumps(data).encode("UTF-8")
        # Add trailing newline for JSONL
        return ds + b"\n"
    # Standard JSON
    return json.dumps(data).encode("UTF-8")


def check_response(response: httpx.Response) -> None:
    """Raise a `FulcraAPIError` for an unsuccessful response."""
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise _from_httpx_status_error(exc) from exc


def transport_error(exc: httpx.RequestError, url: str, method: str) -> FulcraError:
    """The `FulcraError` for a request that got no response."""
    if isinstance(exc, httpx.TimeoutException):
        return FulcraTimeoutError(str(exc), url=url, method=method)
    return FulcraRequestError(str(exc), url=url, method=method)
