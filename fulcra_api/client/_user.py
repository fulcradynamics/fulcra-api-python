"""The authenticated user: ``client.user``."""

import json
import uuid
from typing import Dict, List, Optional

from ._common import UNSET
from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


def is_uuid(value: str) -> bool:
    """Whether `value` is a UUID, which every Fulcra user id is and no handle is."""
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def clean_handle(value: str) -> str:
    """
    A handle to look up, from how someone might write it ("@Alice"). The server
    matches exactly, and no handle contains capitals or an "@".
    """
    return value.strip().removeprefix("@").lower()


class User(Namespace[C]):
    """The authenticated user's information and preferences."""

    @operation
    def info(self) -> Steps[Dict]:
        """
        Return information about the authenticated Fulcra User.

        Returns information about the authenticated Fulcra User, including their
        preferences such as time zone, calendar ids, etc.

        Returns:
            A dict containing user information.

        Examples:

                >>> user_info = fulcra_client.user.info()
                >>> user_info
                {'userid': 'a24a9667-c2c6-4bbf-9a0f-4Bej0afcb521', 'created': '2024-08-20T19:51:09.123456Z', 'preferences': {'timezone': 'America/Los_Angeles'}}
        """
        response = yield Request("/user/v1alpha1/info")
        return json.loads(response.content)

    @operation
    def update_preferences(self, prefs: Dict) -> Steps[Dict]:
        """Update the user's preferences (e.g. time zone) with those in `prefs`."""
        response = yield Request("user/v1alpha1/preferences", method="POST", data=prefs)
        return json.loads(response.content)

    @operation
    def update_profile(self, *, handle: Optional[str] = UNSET) -> Steps[dict]:
        """
        Update the authenticated user's profile, which other users can look up.

        Only the fields you pass are changed.

        Args:
            handle: A unique name for the user, or None to remove the current
                one. 3 to 31 lowercase letters and digits, with single hyphens
                allowed between them.

        Returns:
            A dict with the user's `fulcra_userid` and `handle` (None if they
            have none).

        Raises:
            FulcraAPIError: with `status_code` 409 if someone else has the
                handle, or 422 if it isn't a valid one.

        Examples:

                >>> fulcra_client.user.update_profile(handle="alice")
                {'fulcra_userid': 'a24a9667-c2c6-4bbf-9a0f-4bef0afcb521', 'handle': 'alice'}
        """
        profile = {}
        if handle is not UNSET:
            profile["handle"] = handle
        response = yield Request("/user/v1/profile", method="POST", data=profile)
        return json.loads(response.content)

    @operation
    def lookup(
        self,
        *,
        fulcra_userids: Optional[List[str]] = None,
        handles: Optional[List[str]] = None,
    ) -> Steps[List[dict]]:
        """
        Look up users by user ID, by handle, or both.

        Any user can be looked up, whether or not they share data with you.

        Args:
            fulcra_userids: The user IDs to look up (at most 100)
            handles: The handles to look up (at most 100). Capitals and a
                leading "@" are ignored, so "@Alice" finds "alice".

        Returns:
            One dict for each user found, with their `fulcra_userid` and
            `handle` (None if they have none). They aren't in the order you
            asked for, and users who weren't found are left out.

        Examples:

                >>> fulcra_client.user.lookup(handles=["alice"])
                [{'fulcra_userid': 'a24a9667-c2c6-4bbf-9a0f-4bef0afcb521', 'handle': 'alice'}]
        """
        body = {
            "fulcra_userids": fulcra_userids or [],
            "handles": [clean_handle(handle) for handle in handles or []],
        }
        response = yield Request("/user/v1/lookup", method="POST", data=body)
        return json.loads(response.content)

    @operation
    def resolve_ids(self, users: List[str]) -> Steps[List[str]]:
        """
        Turn a mix of user IDs and handles into user IDs, which are what the
        other methods take.

        User IDs are kept without checking that they exist. Handles are looked
        up together, in one request; with none, there is no request.

        Args:
            users: User IDs and handles (at most 100 handles), written as for
                `lookup`.

        Returns:
            The user IDs, in the order given, with each user only once.

        Raises:
            ValueError: if a handle is empty or nobody has it. The message
                names every handle that wasn't found.

        Examples:

                >>> fulcra_client.user.resolve_ids(["@alice"])
                ['a24a9667-c2c6-4bbf-9a0f-4bef0afcb521']
        """
        handles = {user: clean_handle(user) for user in users if not is_uuid(user)}
        if not all(handles.values()):
            raise ValueError("a handle can't be empty")

        user_ids: Dict[str, str] = {}
        wanted = list(dict.fromkeys(handles.values()))
        if wanted:
            found = yield from User.lookup.steps(self, handles=wanted)
            user_ids = {user["handle"]: user["fulcra_userid"] for user in found}

        unknown = [repr(handle) for handle in wanted if handle not in user_ids]
        if unknown:
            which = "the handle" if len(unknown) == 1 else "these handles:"
            raise ValueError(f"no Fulcra user has {which} {', '.join(unknown)}")
        return list(
            dict.fromkeys(
                user_ids[handles[user]] if user in handles else user for user in users
            )
        )
