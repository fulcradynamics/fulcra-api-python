import json

import click

from fulcra_api.core import FulcraAPI
from fulcra_api.exceptions import FulcraAPIError, FulcraHTTPError

from .utils import (
    clean_handle,
    error_message,
    is_uuid,
    pass_fulcra_api,
    reject_blank,
    requires_auth,
)


@click.group(help="User profile sub-commands: your handle, and other users'")
def profile():
    pass


@profile.command("show", short_help="Show your profile, or another user's")
@click.argument("user", required=False, callback=reject_blank)
@pass_fulcra_api
@requires_auth
def show(fulcra_api: FulcraAPI, user: str | None):
    """
    Show a user's ID and handle, which is null if they haven't set one.

    USER: Handle or Fulcra user ID of the user [Default: you]

    Examples:

    \b
    Your own profile:
    fulcra profile show

    \b
    The user ID behind a handle:
    fulcra profile show <HANDLE>

    \b
    The handle of a user ID:
    fulcra profile show <USER-UUID>
    """
    try:
        if user is None:
            info = fulcra_api.user.info()
            found = [{"fulcra_userid": info["userid"], "handle": info.get("handle")}]
        elif is_uuid(user):
            found = fulcra_api.user.lookup(fulcra_userids=[user])
        else:
            found = fulcra_api.user.lookup(handles=[clean_handle(user)])
    except FulcraHTTPError as exc:
        raise click.ClickException(
            f"Failed to get profile: {error_message(exc)}"
        ) from exc

    if not found:
        raise click.ClickException(f"No Fulcra user found for {user!r}")
    click.echo(json.dumps(found[0]))


@profile.command("update", short_help="Update your profile")
@click.option(
    "--handle",
    type=str,
    callback=reject_blank,
    help="Your new handle: 3 to 31 lowercase letters and digits, with single "
    "hyphens allowed between them.",
)
@click.option(
    "--no-handle", is_flag=True, default=False, help="Remove your current handle."
)
@pass_fulcra_api
@requires_auth
def update(fulcra_api: FulcraAPI, handle: str | None, no_handle: bool):
    """
    Update your profile, and print it as it now is.

    A handle is a unique name other Fulcra users can find you by, and use
    instead of your user ID.

    Examples:

    \b
    Set or change your handle:
    fulcra profile update --handle <HANDLE>

    \b
    Remove your handle:
    fulcra profile update --no-handle
    """
    if (handle is None) == (not no_handle):
        raise click.UsageError("Specify either --handle or --no-handle")

    try:
        result = fulcra_api.user.update_profile(handle=handle)
    except FulcraHTTPError as exc:
        if isinstance(exc, FulcraAPIError) and exc.status_code == 409:
            raise click.ClickException(
                f"The handle {handle!r} is already taken"
            ) from exc
        raise click.ClickException(
            f"Failed to update profile: {error_message(exc)}"
        ) from exc

    click.echo(json.dumps(result))
