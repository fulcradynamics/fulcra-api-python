"""Tags: ``client.tags``."""

import json
from typing import Dict, List

from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


class Tags(Namespace[C]):
    """The user's tags. Calling it lists them: ``client.tags()``."""

    @operation
    def list(self) -> Steps[List[Dict[str, str]]]:
        """
        Retrieves user defined tags.

        Returns:
            A list of user tags; each is represented by a dict.
        """
        response = yield Request("/user/v1alpha1/tag")
        return json.loads(response.content)

    # `client.tags()`, as before it was a namespace.
    __call__ = list

    @operation
    def get_by_name(self, name: str) -> Steps[Dict[str, str]]:
        """
        Retrieves a user defined tag by name.

        Returns:
            A user-defined tag represented by a dict.
        """
        response = yield Request(f"/user/v1alpha1/tag/name/{name}")
        return json.loads(response.content)

    @operation
    def get_by_id(self, tag_id: str) -> Steps[Dict[str, str]]:
        """
        Retrieves a user defined tag by ID.

        Returns:
            A user-defined tag represented by a dict.
        """
        response = yield Request(f"/user/v1alpha1/tag/id/{tag_id}")
        return json.loads(response.content)

    @operation
    def create(self, tag_name: str) -> Steps[Dict[str, str]]:
        """
        Creates a user defined tag.

        Returns:
            The created tag; represented by a dict.
        """
        response = yield Request(
            "/user/v1alpha1/tag", method="POST", data={"name": tag_name}
        )
        return json.loads(response.content)

    @operation
    def create_many(self, tag_names: List[str]) -> Steps[List[Dict[str, str]]]:
        """
        Creates a batch of user defined tags.

        If a tag already exists, the existing tag is returned.

        Returns:
            The tags, in the order named; each is represented by a dict.
        """
        existing_tags = yield from Tags.list.steps(self)
        result: List[Dict[str, str]] = []
        for tag_name in tag_names:
            tag = next((t for t in existing_tags if t["name"] == tag_name), None)
            if tag is None:
                tag = yield from Tags.create.steps(self, tag_name)
            result.append(tag)
        return result

    @operation
    def delete(self, tag_id: str) -> Steps[None]:
        """Soft-deletes a user-defined tag by ID."""
        yield Request(f"user/v1alpha1/tag/id/{tag_id}", method="DELETE")
