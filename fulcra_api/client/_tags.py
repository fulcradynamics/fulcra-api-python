"""Tags, as `Steps` (see `_transport`): written once, run by either client."""

import json

from ._transport import Request, Steps


def list_tags(client) -> Steps[list[dict[str, str]]]:
    """The user's tags."""
    response = yield Request("/user/v1alpha1/tag")
    return json.loads(response.content)


def create_tag(client, tag_name: str) -> Steps[dict[str, str]]:
    """Create a tag."""
    response = yield Request(
        "/user/v1alpha1/tag", method="POST", data={"name": tag_name}
    )
    return json.loads(response.content)


def create_tags(client, tag_names: list[str]) -> Steps[list[dict[str, str]]]:
    """The tags named, creating those that don't exist yet."""
    existing_tags = yield from list_tags(client)
    result: list[dict[str, str]] = []
    for tag_name in tag_names:
        tag = next((t for t in existing_tags if t["name"] == tag_name), None)
        if tag is None:
            tag = yield from create_tag(client, tag_name)
        result.append(tag)
    return result
