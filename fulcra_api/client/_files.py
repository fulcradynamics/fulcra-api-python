"""Files, with their version history: ``client.files``."""

import io
import json
from pathlib import PurePosixPath
from typing import Any, AsyncIterator, Callable, Iterator, List, Optional

import httpx

from ._namespace import C, Namespace, operation
from ._transport import Request, Steps, Upload


class Files(Namespace[C]):
    """The user's files (and those shared with them), and their versions.

    Remote paths are always ``/``-rooted.
    """

    @operation
    def list(
        self,
        path: str = "/",
        state: str = "uploaded",
        fulcra_userid: str | None = None,
        base_name: str | None = None,
    ) -> Steps[dict]:
        """
        The files in a directory.

        Params:
            path: The directory, e.g. ``"/notes"``.
            state: The versions to list, comma-separated: ``uploaded`` (the
                current ones), ``archived`` (older ones) and ``deleted``.
            fulcra_userid: List another user's files (requires that they
                share them with you).
            base_name: Only files with this name.

        Returns:
            A dict whose ``files`` lists the file versions.
        """
        params = {"path": path, "state": state}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        if base_name:
            params["name"] = base_name
        response = yield Request("/input/v1/file_upload", query=params)
        return json.loads(response.content)

    @operation
    def get_version(
        self, version_id: str, fulcra_userid: str | None = None
    ) -> Steps[dict]:
        """One version of a file, by its id."""
        params = {}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request(f"/input/v1/file_upload/{version_id}", query=params)
        return json.loads(response.content)

    @operation
    def resolve(
        self,
        filepath: str,
        all_versions: bool = False,
        fulcra_userid: str | None = None,
        include_deleted: bool = False,
    ) -> Steps[List[dict]]:
        """
        Take a fully qualified file path and resolve it to the resource definition.

        Params:
            filepath: The file's path, e.g. ``"/notes/today.md"``.
            all_versions: All its versions, newest first, rather than only
                the current one.
            fulcra_userid: Another user's file (requires that they share it
                with you).
            include_deleted: Include deleted versions.

        Raises:
            Exception: The file doesn't exist (or, with `all_versions`, has no
                current version, unless `include_deleted`).
        """
        p = PurePosixPath(filepath)

        path = p.parent
        name = p.name

        if all_versions:
            state = "uploaded,archived"
        else:
            state = "uploaded"

        if include_deleted:
            state += ",deleted"

        params = {"path": str(path), "name": str(name), "state": state}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid

        response = yield Request("/input/v1/file_upload", query=params)
        rbody = json.loads(response.content)

        if all_versions:
            files = sorted(rbody["files"], key=lambda d: d["uploaded_at"], reverse=True)

            # If there's no files or current versions, it doesn't exist
            if (
                len(files) == 0 or files[0]["state"] != "uploaded"
            ) and not include_deleted:
                raise Exception(f"File not found in Fulcra: {filepath}")
        else:
            files = rbody["files"]

            if len(files) == 0:
                raise Exception(f"File not found in Fulcra: {filepath}")

        return files

    @operation
    def upload(
        self, data: io.BufferedReader, file_type: str, file_size: int, filepath: str
    ) -> Steps[dict]:
        """
        Upload a file, as a new version if it exists.

        Params:
            data: The file's contents (a binary file object, or bytes).
            file_type: Its content type, e.g. ``"text/markdown"``.
            file_size: Its size in bytes.
            filepath: Where to put it, e.g. ``"/notes/today.md"``.

        Returns:
            The created upload.
        """
        path = PurePosixPath(filepath)

        file_info = {
            "content_length": file_size,
            "content_type": file_type,
            "name": str(path.name),
            "path": str(path.parent),
        }

        # make request to create upload
        response = yield Request("/input/v1/file_upload", method="POST", data=file_info)
        r = json.loads(response.content)

        # get our url back and upload data to it
        yield Upload(r["url"], data, file_type, file_size)

        return r

    @operation
    def download(
        self, file_id: str, fulcra_userid: str | None = None
    ) -> Steps["FileDownload"]:
        """
        Download a file (a version, by its id), as a binary file object read
        as the file arrives, so it never has to fit in memory.

        Close it when done (or read it to its end), to release the
        connection; ``with`` does::

            with fulcra.files.download(file_id) as f:
                shutil.copyfileobj(f, out)

        On `AsyncFulcraAPI`, use its async methods instead::

            async with await fulcra.files.download(file_id) as f:
                async for chunk in f.aiter_bytes():
                    ...

        Raises:
            FulcraAPIError: The download was refused (e.g. no such file).
        """
        params = {}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request(
            f"/input/v1/file_upload/{file_id}/download", query=params, stream=True
        )
        return FileDownload(response)

    @operation
    def delete(self, file_id: str) -> Steps[None]:
        """Delete a file (it can be restored)."""
        yield Request(f"/input/v1/file_upload/{file_id}", method="DELETE")

    @operation
    def restore(self, file_id: str) -> Steps[dict]:
        """Restore a deleted file."""
        response = yield Request(
            f"/input/v1/file_upload/{file_id}/restore", method="POST"
        )
        return json.loads(response.content)


class FileDownload(io.RawIOBase):
    """
    A file being downloaded (see `Files.download`): a binary file object over
    the HTTP response, which reads the file as it arrives. Its connection is
    released when the file is read to its end, or closed.

    From `FulcraAPI` it's an ordinary file object: ``read``, ``readinto``,
    ``readline``, iteration over lines, `shutil.copyfileobj`, ``with``, and
    `iter_bytes` for the file in chunks as they arrive.

    From `AsyncFulcraAPI`, read it with the async methods instead: `aread`,
    `aiter_bytes`, `aclose`, and ``async with``. (The blocking ones raise
    `RuntimeError` there.)

    `response` is the `httpx.Response`, for its status and headers.
    """

    def __init__(self, response: httpx.Response):
        super().__init__()
        self.response = response
        # Received but not yet read, and the body's chunks still to come.
        self._buffer = bytearray()
        self._chunks: Optional[Iterator[bytes]] = None
        self._achunks: Optional[AsyncIterator[bytes]] = None
        self._eof = False

    @property
    def headers(self) -> httpx.Headers:
        return self.response.headers

    @property
    def content_type(self) -> Optional[str]:
        return self.response.headers.get("content-type")

    @property
    def size(self) -> Optional[int]:
        """The file's size in bytes, if the server said."""
        length = self.response.headers.get("content-length")
        return int(length) if length is not None else None

    # --- blocking

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        view = memoryview(buffer).cast("B")
        data = self._take(len(view), self._fill)
        view[: len(data)] = data
        return len(data)

    def readall(self) -> bytes:
        return self._take(-1, self._fill)

    def iter_bytes(self) -> Iterator[bytes]:
        """The rest of the file, in chunks as they arrive."""
        self._check_open()
        if self._buffer:
            yield self._take(len(self._buffer), self._fill)
        while (chunk := self._next_chunk()) is not None:
            yield chunk

    def close(self) -> None:
        if not self.closed and isinstance(self.response.stream, httpx.SyncByteStream):
            self.response.close()
        # An async response is released by `aclose` (or by reading it to its
        # end); it can't be from here.
        super().close()

    def _fill(self, size: int) -> None:
        while size < 0 or len(self._buffer) < size:
            chunk = self._next_chunk()
            if chunk is None:
                return
            self._buffer += chunk

    def _next_chunk(self) -> Optional[bytes]:
        if self._eof:
            return None
        if self._chunks is None:
            self._chunks = self.response.iter_bytes()
        chunk = next(self._chunks, None)
        if chunk is None:
            self._eof = True
        return chunk

    # --- async

    async def aread(self, size: int = -1) -> bytes:
        """Up to `size` bytes (all the rest, if negative); empty at the end."""
        self._check_open()
        await self._afill(size)
        return self._take(size, None)

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        """The rest of the file, in chunks as they arrive."""
        self._check_open()
        if self._buffer:
            yield self._take(len(self._buffer), None)
        while (chunk := await self._anext_chunk()) is not None:
            yield chunk

    async def aclose(self) -> None:
        if not self.closed:
            await self.response.aclose()
        super().close()

    async def __aenter__(self) -> "FileDownload":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def _afill(self, size: int) -> None:
        while size < 0 or len(self._buffer) < size:
            chunk = await self._anext_chunk()
            if chunk is None:
                return
            self._buffer += chunk

    async def _anext_chunk(self) -> Optional[bytes]:
        if self._eof:
            return None
        if self._achunks is None:
            self._achunks = self.response.aiter_bytes()
        chunk = await anext(self._achunks, None)
        if chunk is None:
            self._eof = True
        return chunk

    # --- both

    def _check_open(self) -> None:
        if self.closed:
            raise ValueError("I/O operation on closed file.")

    def _take(self, size: int, fill: Optional[Callable[[int], None]]) -> bytes:
        """Up to `size` bytes of what's been received (all of it, if
        negative), receiving more first with `fill`, if given."""
        self._check_open()
        if fill is not None:
            fill(size)
        if size < 0:
            size = len(self._buffer)
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data
