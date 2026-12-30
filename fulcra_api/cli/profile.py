import json

import click

from fulcra_api.core import FulcraAPI
from fulcra_api.exceptions import FulcraHTTPError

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
    fulcra profile show alice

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
