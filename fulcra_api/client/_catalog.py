"""The data type catalog, as `Steps` (see `_transport`)."""

import json
from typing import Optional

from ._transport import Request, Steps


def schema(
    client, data_type: str, api_version: str, fulcra_userid: Optional[str] = None
) -> Steps[dict]:
    """The JSON schema of a data type's records."""
    params = {}
    if fulcra_userid is not None:
        params["fulcra_userid"] = fulcra_userid
    response = yield Request(
        f"/data/v1/catalog/{data_type}/{api_version}/schema", query=params
    )
    return json.loads(response.content)
