"""
Tests for the file-store path handling and console output of the CLI.

Remote Fulcra file paths are API paths, so they must be POSIX-style on every
platform.  An earlier release built them with the platform-flavored
`pathlib.PurePath`, which on Windows produced backslash-separated paths: the
server rejected uploads, and listings/stats silently came back empty.  Because
`PurePosixPath` behaves the same everywhere, these tests simulate Windows by
swapping the platform-flavored class for `PureWindowsPath` -- so they fail on
macOS/Linux too if `PurePath` ever creeps back in.
"""

import io
import pathlib
import shutil

import httpx
import pytest

import fulcra_api.cli.utils
import fulcra_api.core
from fulcra_api.cli.utils import make_filepath, tolerate_unencodable_output
from fulcra_api.client import FileDownload
from fulcra_api.exceptions import FulcraAPIError, FulcraTimeoutError

from .conftest import capture_request, offline_client


@pytest.fixture
def windows_paths(monkeypatch):
    """Make any platform-flavored PurePath behave as it would on Windows."""
    monkeypatch.setattr(pathlib, "PurePath", pathlib.PureWindowsPath)
    monkeypatch.setattr(
        fulcra_api.core, "PurePath", pathlib.PureWindowsPath, raising=False
    )
    monkeypatch.setattr(
        fulcra_api.cli.utils, "PurePath", pathlib.PureWindowsPath, raising=False
    )


@pytest.mark.usefixtures("windows_paths")
@pytest.mark.parametrize(
    ("path", "filename", "expected"),
    [
        ("/team/demo", "", "/team/demo"),
        ("team/demo", "", "/team/demo"),
        ("/team/demo", "role.md", "/team/demo/role.md"),
        ("team/demo/", "role.md", "/team/demo/role.md"),
        ("/", "", "/"),
        ("", "", "/"),
    ],
)
def test_make_filepath_is_posix(path, filename, expected):
    result = make_filepath(path, filename)
    assert result == expected
    assert "\\" not in result


@pytest.mark.usefixtures("windows_paths")
def test_resolve_filepath_sends_posix_path_and_name():
    client = offline_client()
    captured = capture_request(client, response=b'{"files": [{"id": "x"}]}')

    client.resolve_filepath("/team/demo/role.md")

    assert captured["path"] == "/input/v1/file_upload"
    assert captured["query"]["path"] == "/team/demo"
    assert captured["query"]["name"] == "role.md"
    for value in captured["query"].values():
        assert "\\" not in value


@pytest.mark.usefixtures("windows_paths")
def test_upload_file_posts_posix_path_and_name():
    upload_requests: list[tuple[httpx.Request, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        upload_requests.append((request, request.read()))
        return httpx.Response(200)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = offline_client(http_client=http_client)
    captured = capture_request(client, response=b'{"url": "https://upload.example/x"}')

    payload = b"hi\x00\nbinary"
    client.upload_file(io.BytesIO(payload), "text/markdown", len(payload), "/team/demo/role.md")

    assert captured["path"] == "/input/v1/file_upload"
    assert captured["method"] == "POST"
    assert captured["data"]["path"] == "/team/demo"
    assert captured["data"]["name"] == "role.md"
    for value in (captured["data"]["path"], captured["data"]["name"]):
        assert "\\" not in value

    assert len(upload_requests) == 1
    req, body = upload_requests[0]
    assert str(req.url) == "https://upload.example/x"
    assert body == payload
    assert req.headers["content-length"] == str(len(payload))
    assert req.headers["content-type"] == "text/markdown"
    assert "authorization" not in req.headers


def _chunked_download_server(seen: list, chunks: list[bytes], status: int = 200):
    """Answers a download with a redirect to storage, which sends `chunks`
    one at a time; `seen` records the requests, and each chunk as it's sent."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.fulcradynamics.com":
            return httpx.Response(
                302, headers={"Location": "https://storage.example/blob?sig=1"}
            )

        def body():
            for chunk in chunks:
                seen.append(chunk)
                yield chunk

        return httpx.Response(
            status, headers={"Content-Type": "text/markdown"}, content=body()
        )

    return handler


def _download_client(chunks: list[bytes], status: int = 200):
    seen: list = []
    client = offline_client(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                _chunked_download_server(seen, chunks, status)
            )
        )
    )
    return client, seen


def _sent(seen: list) -> list[bytes]:
    return [s for s in seen if isinstance(s, bytes)]


def test_download_file_is_read_as_it_arrives_and_strips_auth_on_redirect():
    client, seen = _download_client([b"one-", b"two-", b"three"])

    f = client.download_file("file-123")
    assert isinstance(f, FileDownload)
    assert _sent(seen) == []  # nothing read yet
    assert f.content_type == "text/markdown"

    assert f.read(3) == b"one"
    assert _sent(seen) == [b"one-"]
    assert f.read(4) == b"-two"
    assert f.read() == b"-three"
    assert f.read() == b""
    assert f.response.is_closed  # released at the end of the file
    f.close()

    requests = [s for s in seen if isinstance(s, httpx.Request)]
    assert requests[0].url.path == "/input/v1/file_upload/file-123/download"
    assert requests[0].headers["authorization"] == "Bearer fake-token"
    assert "authorization" not in requests[1].headers


def test_download_works_as_a_file_object():
    client, _ = _download_client([b"line one\nline ", b"two\n"])
    with client.files.download("file-123") as f:
        assert list(f) == [b"line one\n", b"line two\n"]

    client, _ = _download_client([b"abc", b"def"])
    out = io.BytesIO()
    with client.files.download("file-123") as f:
        shutil.copyfileobj(f, out)
    assert out.getvalue() == b"abcdef"

    client, _ = _download_client([b"abc", b"def"])
    with client.files.download("file-123") as f:
        assert f.read(1) == b"a"
        assert list(f.iter_bytes()) == [b"bc", b"def"]


def test_closing_a_download_early_releases_it():
    client, seen = _download_client([b"a", b"b", b"c"])
    with client.files.download("file-123") as f:
        assert f.read(1) == b"a"
    assert f.closed
    assert f.response.is_closed
    assert _sent(seen) == [b"a"]
    with pytest.raises(ValueError):
        f.read()


def test_a_refused_download_raises_with_its_body():
    client, _ = _download_client([b'{"detail": "gone"}'], status=404)
    with pytest.raises(FulcraAPIError) as exc_info:
        client.files.download("file-123")
    assert exc_info.value.status_code == 404
    assert exc_info.value.body == b'{"detail": "gone"}'


class _Body(httpx.SyncByteStream):
    """A response body that records being closed, and can time out partway."""

    def __init__(self, stalls: bool = False):
        self.stalls = stalls
        self.closed = False

    def __iter__(self):
        yield b"partial"
        if self.stalls:
            raise httpx.ReadTimeout("timed out")

    def close(self):
        self.closed = True


def _download_client_answering(status: int, body: _Body):
    return offline_client(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(status, stream=body)
            )
        )
    )


@pytest.mark.parametrize("status", [302, 304])
def test_a_download_answered_with_an_unfollowed_redirect_is_released(status):
    body = _Body()  # and no Location to follow
    with pytest.raises(FulcraAPIError) as exc_info:
        _download_client_answering(status, body).files.download("file-123")
    assert exc_info.value.status_code == status
    assert exc_info.value.body == b"partial"
    assert body.closed


def test_a_timeout_reading_a_refused_downloads_body_is_released():
    body = _Body(stalls=True)
    with pytest.raises(FulcraTimeoutError):
        _download_client_answering(500, body).files.download("file-123")
    assert body.closed


def _cli_download_client(chunks: list[bytes], status: int = 200):
    seen: list = []
    storage = _chunked_download_server(seen, chunks, status)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/input/v1/file_upload":
            return httpx.Response(
                200, json={"files": [{"id": "file-123", "name": "notes.md"}]}
            )
        return storage(request)

    return offline_client(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_cli_file_download_streams_to_the_destination(tmp_path):
    from click.testing import CliRunner

    from fulcra_api.cli.files import file_download

    client = _cli_download_client([b"# Notes\n", b"line two\n"])
    result = CliRunner().invoke(
        file_download, ["/notes/notes.md", str(tmp_path) + "/"], obj=client
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / "notes.md").read_bytes() == b"# Notes\nline two\n"


def test_cli_file_download_to_stdout():
    from click.testing import CliRunner

    from fulcra_api.cli.files import file_download

    client = _cli_download_client([b"abc", b"def"])
    result = CliRunner().invoke(file_download, ["/notes/notes.md", "-"], obj=client)
    assert result.exit_code == 0, result.output
    assert result.stdout_bytes == b"abcdef"


def test_cli_file_download_refused_leaves_no_file(tmp_path):
    from click.testing import CliRunner

    from fulcra_api.cli.files import file_download

    client = _cli_download_client([b"nope"], status=403)
    dest = tmp_path / "notes.md"
    result = CliRunner().invoke(file_download, ["/notes/notes.md", str(dest)], obj=client)
    assert result.exit_code != 0
    assert "Failed to download file" in result.output
    assert not dest.exists()


def test_tolerate_unencodable_output_replaces_on_legacy_code_page():
    """Emoji on a cp1252 stream must degrade to '?' rather than raise."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252")
    tolerate_unencodable_output(stream)

    stream.write("⬆️ role.md -> fulcra:/team/demo/role.md\n")
    stream.flush()

    assert buffer.getvalue() == b"?? role.md -> fulcra:/team/demo/role.md\n"


def test_tolerate_unencodable_output_leaves_utf8_alone():
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="utf-8")
    tolerate_unencodable_output(stream)

    stream.write("⬆️ ok\n")
    stream.flush()

    assert buffer.getvalue() == "⬆️ ok\n".encode()


def test_tolerate_unencodable_output_ignores_streams_without_reconfigure():
    # StringIO has no reconfigure(); the helper must simply skip it.
    tolerate_unencodable_output(io.StringIO(), None)
