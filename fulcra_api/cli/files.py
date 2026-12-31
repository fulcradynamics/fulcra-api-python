import json
import os
import pathlib
import shutil
from datetime import datetime, timezone
from uuid import UUID

import click
import httpx
import puremagic

from fulcra_api.core import FulcraAPI
from fulcra_api.exceptions import FulcraAPIError, FulcraHTTPError

from .utils import (
    error_message,
    file_share_type,
    human_size,
    make_filepath,
    pass_fulcra_api,
    reject_blank,
    requires_auth,
    resolve_user_id,
)


@click.group(help="File management sub-commands")
def file():
    pass


@file.command("list", short_help="List files")
@click.argument("path", type=str, default="/")
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    help="Fulcra user ID or handle of the user whose files to fetch.",
)
@pass_fulcra_api
@requires_auth
def file_list(fulcra_api: FulcraAPI, path: str, user_id: str | None):
    """List uploaded files.

    PATH: Path to list files in [Default: /]
    """

    path = make_filepath(path)

    try:
        results = fulcra_api.files.list(path, fulcra_userid=user_id)
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to list files: {error_message(exc)}"
        ) from exc

    if results.get("folders") is not None:
        for d in results.get("folders", []):
            click.echo(f"{d}/")

    for f in results.get("files", []):
        size, unit = human_size(f.get("size"))
        try:
            dt = datetime.fromisoformat(f.get("uploaded_at"))
        except TypeError:
            dt = datetime(1970, 1, 1, tzinfo=timezone.utc)
        click.echo(
            f"{str(size) + unit:7} {dt.strftime('%Y-%m-%d %I:%M%p %Z')}  {f.get('name')}"
        )


@file.command("stat", short_help="Get information about a file")
@click.argument("path", type=str)
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    help="Fulcra user ID or handle of the user whose files to fetch.",
)
@pass_fulcra_api
@requires_auth
def file_stat(fulcra_api: FulcraAPI, path: str, user_id: str | None):
    """Returns information about an uploaded file, including size, date uploaded, and all previously uploaded versions of the file.

    PATH: Full path of the file.
    """

    path = make_filepath(path)

    # Only surface version history for the caller's own files; a recipient
    # listing a shared file shouldn't see its history.
    all_versions = user_id is None

    try:
        f = fulcra_api.files.resolve(
            path,
            all_versions=all_versions,
            fulcra_userid=user_id,
        )
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to stat file: {error_message(exc)}"
        ) from exc
    except Exception as exc:
        raise click.ClickException(error_message(exc))

    latest_version = f[0]

    click.echo(
        f"{make_filepath(latest_version['path'], latest_version['name'])} ({latest_version['size']} bytes)"
    )
    click.echo(f"Uploaded: {latest_version['uploaded_at']}")
    click.echo(f"Version: {latest_version['id']}")
    if all_versions:
        click.echo(f"Previous Versions: {len(f[1:])}")
        for file_version in f[1:]:
            click.echo(
                f"- {file_version['id']} {file_version['uploaded_at']} ({file_version['size']} bytes)"
            )


@file.command("download", short_help="Download a file")
@click.argument("remote_file", type=str)
@click.argument(
    "local_file", type=click.Path(allow_dash=True), required=False, default=None
)
@click.option(
    "--user",
    "--user-id",
    "user_id",
    type=str,
    callback=resolve_user_id,
    default=None,
    help="Fulcra user ID or handle of the user whose files to fetch.",
)
@pass_fulcra_api
@requires_auth
def file_download(
    fulcra_api: FulcraAPI,
    remote_file: str,
    local_file: str | None,
    user_id: str | None,
):
    """Download a file.

    REMOTE_FILE: Full path of file to download.

    LOCAL_FILE: File or directory to save the downloaded file to. If a directory is given, the remote file's name is used.
    Use `-` to print file contents to STDOUT. [Default: REMOTE_FILE name in the current directory]

    """

    remote_file = make_filepath(remote_file)

    try:
        f = fulcra_api.files.resolve(remote_file, fulcra_userid=user_id)
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to download file: {error_message(exc)}"
        ) from exc
    except Exception as exc:
        raise click.ClickException(error_message(exc))

    remote_name = pathlib.PurePosixPath(f[0].get("name")).name

    if local_file == "-":  # "-" → stdout
        dest = None
    elif local_file is None:
        dest = pathlib.Path(remote_name)
    else:
        dest = pathlib.Path(local_file)
        if dest.is_dir() or local_file.endswith(os.sep):
            dest = dest / remote_name

    # Copy the file to its destination as it arrives, rather than reading it
    # into memory. The destination is opened only once the download has
    # started, so a refused download leaves no empty file behind.
    try:
        with fulcra_api.files.download(
            f[0].get("id"), fulcra_userid=user_id
        ) as resp:
            if dest is None:
                out = click.open_file("-", mode="wb")
                shutil.copyfileobj(resp, out)
                out.flush()
                return
            try:
                out = dest.open("wb")
            except (FileNotFoundError, NotADirectoryError) as exc:
                raise click.ClickException(f"Cannot write to {dest}: {exc.strerror}")
            with out:
                try:
                    shutil.copyfileobj(resp, out)
                except httpx.HTTPError as exc:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise click.ClickException(
                        f"Failed to download file: {exc}"
                    ) from exc
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to download file: {error_message(exc)}"
        ) from exc
    except click.ClickException:
        raise
    except Exception as exc:
        raise click.ClickException(error_message(exc))

    click.echo(f"⬇️ fulcra:{remote_file} -> {dest}")


@file.command("share", short_help="Share a file with other users")
@click.argument("path", type=str)
@click.option(
    "--to",
    "user_ids",
    multiple=True,
    required=True,
    callback=resolve_user_id,
    help="Fulcra user ID or handle to share the file with. Can be specified multiple times.",
)
@click.option(
    "--name",
    type=str,
    default=None,
    help="Name for the share. [Default: the file's path]",
)
@pass_fulcra_api
@requires_auth
def file_share(
    fulcra_api: FulcraAPI,
    path: str,
    user_ids: list[str],
    name: str | None,
):
    """Share a file (or directory) with one or more users.

    Creates a new share containing only the latest version of the file at PATH,
    granting access to each user given via --to.

    PATH: Full path of the file or directory to share.
    """
    if name is None:
        name = "Full file access" if path == "/" else path

    try:
        result = fulcra_api.shares.create(
            datashare_name=name,
            fulcra_data_types=[file_share_type(prefix=path)],
            allowed_user_ids=sorted(user_ids),
            share_all_data=False,
        )
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to share file: {error_message(exc)}"
        ) from exc

    click.echo(json.dumps(result))


@file.command("upload", short_help="Upload a file")
@click.argument("local_file", type=click.File(mode="rb"))
@click.argument("remote_file", type=str, default="")
@pass_fulcra_api
@requires_auth
def file_upload(fulcra_api: FulcraAPI, local_file: click.File, remote_file: str):
    """Upload a file.

    LOCAL_FILE: File to upload.

    REMOTE_FILE: Full path to upload file to. [Default: LOCAL_FILE name]
    """
    if local_file.name == "<stdin>":
        raise click.ClickException("Cannot upload from stdin")

    if remote_file != "":
        path = make_filepath(remote_file)
    else:
        path = make_filepath(pathlib.PurePath(local_file.name).name)

    file_size = os.path.getsize(local_file.name)
    try:
        file_type = puremagic.from_file(local_file.name, mime=True)
    except puremagic.PureError:
        file_type = "application/octet-stream"

    try:
        new_file = fulcra_api.files.upload(local_file, file_type, file_size, path)
        full_path = make_filepath(new_file["file"]["path"], new_file["file"]["name"])
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to upload file: {error_message(exc)}"
        ) from exc

    click.echo(f"⬆️ {local_file.name} -> fulcra:{full_path}")


@file.command("delete", short_help="Delete a file")
@click.argument("path", type=str)
@pass_fulcra_api
@requires_auth
def file_delete(fulcra_api: FulcraAPI, path):
    """Delete a file.

    PATH: Path of the file to delete.
    """
    path = make_filepath(path)

    try:
        f = fulcra_api.files.resolve(path)
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to delete file: {error_message(exc)}"
        ) from exc
    except Exception as exc:
        raise click.ClickException(error_message(exc))

    fulcra_api.files.delete(f[0].get("id"))

    click.echo(f"❌ fulcra:{path}")


@file.command("restore", short_help="Restore a file")
@click.argument("version_id", type=UUID)
@pass_fulcra_api
@requires_auth
def file_restore(fulcra_api: FulcraAPI, version_id):
    """Restore a previous version of a file.

    VERSION_ID: UUID of the file version you want to restore. Versions are returned via the `file stat` command.
    """

    try:
        file_version = fulcra_api.files.get_version(version_id)
    except FulcraHTTPError as exc:
        if isinstance(exc, FulcraAPIError) and exc.status_code == 404:
            raise click.ClickException(f"File version {version_id} not found")
        raise click.ClickException(
            f"Failed to restore file: {error_message(exc)}"
        ) from exc

    full_file_name = make_filepath(file_version["path"], file_version["name"])

    new_file = fulcra_api.files.restore(file_version["id"])

    click.echo(
        f"fulcra:{full_file_name}  {file_version['id']} ({file_version['uploaded_at']}) ➡️ {new_file['id']} ({new_file['uploaded_at']})"
    )
