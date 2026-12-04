"""Files, with their version history: ``client.files``."""

import io
import json
from pathlib import PurePosixPath
from typing import List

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
    ) -> Steps[httpx.Response]:
        """Download a file (a version, by its id), returning the HTTP response."""
        params = {}
        if fulcra_userid:
            params["fulcra_userid"] = fulcra_userid
        response = yield Request(
            f"/input/v1/file_upload/{file_id}/download", query=params
        )
        return response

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
