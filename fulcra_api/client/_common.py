"""Constants and helpers shared by the client modules."""

import datetime
import json
import os
import os.path
import webbrowser
from typing import Any, Dict, List, Optional

import httpx
import jsonschema

from .. import record_validation
from ..exceptions import (
    FulcraAPIError,
)

try:
    from IPython.display import HTML, display

    is_notebook = True
except ImportError:  # ugly
    is_notebook = False
    # Only used when is_notebook; defined so they can be imported regardless.
    HTML = display = None


def show(text: str, html: Optional[str] = None) -> None:
    """Tell the user `text`: printed, or displayed (as `html`, if given) in a
    notebook."""
    if is_notebook:
        display(HTML(text if html is None else html))
    else:
        print(text)


def prompt_device_login(device_code: str, uri: str, code: str) -> None:
    """Send the user to log in: open `uri` in a browser tab, and say where to
    go if it doesn't open (the code is what the page will show)."""
    webbrowser.open_new_tab(uri)
    show(
        f"""
                Use your browser to log in to Fulcra.  If the tab does not open
                automatically, visit this URL to authenticate: {uri}
                """,
        html=f'<a href="{uri}" target="_blank">'
        + "Use your browser to log in to Fulcra.  If "
        + " the tab does not open automatically, click here to "
        + "log in to Fulcra.</a>  The code displayed will "
        + f"be: <b>{code}</b><p>After you have authorized, "
        + "close the browser tab.</p>",
    )


FULCRA_OIDC_DOMAIN = os.environ.get("FULCRA_OIDC_DOMAIN", "fulcra.us.auth0.com")
FULCRA_OIDC_CLIENT_ID = os.environ.get(
    "FULCRA_OIDC_CLIENT_ID", "48p3VbMnr5kMuJAUe9gJ9vjmdWLdnqZt"
)
FULCRA_OIDC_AUDIENCE = os.environ.get(
    "FULCRA_OIDC_AUDIENCE", "https://api.fulcradynamics.com/"
)
FULCRA_OIDC_SCOPE = os.environ.get(
    "FULCRA_OIDC_SCOPE", "openid profile name email offline_access"
)

# Seconds to wait for the login service before giving up on a request.
TOKEN_REQUEST_TIMEOUT = 30

# Attempts at a refresh that fails for a reason worth retrying, and the delay
# before the first retry (doubled each time).
REFRESH_ATTEMPTS = 3
REFRESH_RETRY_DELAY = 2.0

DEVICE_CODE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

# Refresh an access token this long before it expires
REFRESH_LEEWAY = datetime.timedelta(seconds=60)

# Default timeouts for API requests and file uploads (seconds).
DEFAULT_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=10.0)

# Sentinel distinguishing "parameter not passed" from an explicit None, for
# update calls where None means "clear this field on the server".
UNSET: Any = object()


def _import_pandas():
    """
    Import pandas for the methods that return DataFrames.

    pandas and pyarrow are an optional extra so that the base install (and
    the CLI) stays small.
    """
    try:
        import pandas as pd
    except ImportError:
        raise ImportError(
            "This method returns a pandas DataFrame, which needs the optional "
            "pandas dependencies: uv add 'fulcra-api[pandas]' "
            "(or pip install 'fulcra-api[pandas]')"
        ) from None
    return pd


def _from_httpx_status_error(exc: httpx.HTTPStatusError) -> FulcraAPIError:
    response = exc.response
    return FulcraAPIError(
        status_code=response.status_code,
        reason=response.reason_phrase,
        body=response.content,
        headers=dict(response.headers),
        url=str(exc.request.url),
        method=exc.request.method,
    )


def _parse_ndjson(resp: bytes) -> List[Dict[str, Any]]:
    """Parse a newline-delimited JSON response into a list of rows."""
    return [json.loads(line) for line in resp.splitlines() if line.strip()]


def _validation_message(error: jsonschema.ValidationError) -> str:
    """A readable message for one error from `FulcraAPI.validate_records`."""
    if record_validation.is_unknown_fields_error(error):
        return record_validation.unknown_fields_message(error)
    # For anyOf/oneOf (every nullable field in a Pydantic-made schema), explain
    # the branch that fits best rather than "not valid under any of the given
    # schemas".
    leaf = jsonschema.exceptions.best_match([error]) or error
    message = leaf.message
    if leaf.validator == "format" and leaf.cause is not None:
        message += f": {leaf.cause}"
    if leaf.absolute_path:
        message += f" (path: {'.'.join(str(p) for p in leaf.absolute_path)})"
    return message


def _boundary_timestamp(value: Any, name: str) -> Any:
    """
    Normalize an access boundary to a timezone-aware datetime.

    Accepts an ISO 8601 string or a `datetime`, as the rest of the API's time
    parameters do.  UNSET (the parameter was not passed) and None (the bound
    is being cleared) pass through untouched.

    A share or group's start and end times decide who may read what, so a
    naive timestamp is refused rather than guessed at: the server would
    resolve it against a timezone neither side agreed on.  Ordinary data
    queries take naive timestamps happily; only these boundaries do not.

    Raises:
        ValueError: if the value is not a valid ISO 8601 timestamp, or if it
            carries no timezone offset.
    """
    if value is UNSET or value is None:
        return value
    if isinstance(value, str):
        try:
            value = datetime.datetime.fromisoformat(value)
        except ValueError:
            raise ValueError(
                f"{name} must be a valid ISO 8601 timestamp, not {value!r}"
            ) from None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone offset")
    return value
