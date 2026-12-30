"""Data shares, both ways: ``client.shares``."""

import datetime
import json
from typing import Dict, List, Optional

from ._common import UNSET, _boundary_timestamp
from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


class Shares(Namespace[C]):
    """The shares you've made (outgoing), and those made to you (incoming)."""

    @operation
    def create(
        self,
        datashare_name: str,
        fulcra_data_types: List[str],
        allowed_user_ids: Optional[List[str]] = None,
        share_all_data: bool = False,
        time_start: Optional[str | datetime.datetime] = None,
        time_end: Optional[str | datetime.datetime] = None,
        allowed_group_ids: Optional[List[str]] = None,
    ) -> Steps[dict]:
        """
        Creates a new datashare to share your data with other users.

        A datashare can name individual users (`allowed_user_ids`), whole data
        groups (`allowed_group_ids`), or both.  Sharing with a group grants
        access to everyone who is currently a participant in it: members who
        join later gain access, and members who leave lose it.  You do not
        have to own a group to share your data into it.

        Args:
            datashare_name: Name for this datashare
            fulcra_data_types: List of data type IDs to share
            allowed_user_ids: List of Fulcra user IDs to share with
            share_all_data: Whether to share all data types (default: False)
            time_start: Optional start of the shared range, as an ISO 8601
                string or `datetime`.  Must include a timezone offset.
            time_end: Optional end of the shared range, as an ISO 8601 string
                or `datetime`.  Must include a timezone offset.
            allowed_group_ids: List of group UUIDs to share with.  Every group
                must exist; if any does not, the server rejects the whole
                request and no datashare is created.

        Returns:
            A dict containing the created datashare information.

        Examples:
                >>> datashare = fulcra_client.shares.create(
                ...     datashare_name="My Research Share",
                ...     fulcra_data_types=["HeartRate", "StepCount"],
                ...     allowed_user_ids=["a24a9667-c2c6-4bbf-9a0f-4Bej0afcb521"]
                ... )

            To share with everyone in a group instead:

                >>> datashare = fulcra_client.shares.create(
                ...     datashare_name="Step Challenge Share",
                ...     fulcra_data_types=["StepCount"],
                ...     allowed_group_ids=["cf362f80-ef41-4c08-b5e3-b18bd3d1524b"],
                ... )
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        permissions = [
            {"allowed_fulcra_userid": user_id} for user_id in (allowed_user_ids or [])
        ]

        # Temporary until we can get the user name from the identity token,
        # or until we don't require it in the datashare body
        fulcra_user_name = self._client.get_fulcra_userid()

        datashare_body: dict = {
            "datashare_name": datashare_name,
            "fulcra_user_name": fulcra_user_name,
            "time_start": time_start.isoformat() if time_start else None,
            "time_end": time_end.isoformat() if time_end else None,
            "fulcra_data_types": fulcra_data_types,
            "share_all_data": share_all_data,
            "permissions": permissions,
        }
        if allowed_group_ids is not None:
            datashare_body["group_permissions"] = [
                {"allowed_group_id": group_id} for group_id in allowed_group_ids
            ]

        response = yield Request(
            "/user/v1/datashare", method="POST", data=datashare_body
        )
        return json.loads(response.content)

    @operation
    def update(
        self,
        datashare_id: str,
        datashare_name: Optional[str] = UNSET,
        fulcra_data_types: Optional[List[str]] = UNSET,
        allowed_user_ids: Optional[List[str]] = UNSET,
        share_all_data: Optional[bool] = UNSET,
        time_start: Optional[str | datetime.datetime] = UNSET,
        time_end: Optional[str | datetime.datetime] = UNSET,
        allowed_group_ids: Optional[List[str]] = UNSET,
    ) -> Steps[dict]:
        """
        Updates the editable fields of a datashare that you created.

        Only the fields you pass are changed; everything else is left alone.
        In particular, the individual recipients (`allowed_user_ids`) and the
        groups (`allowed_group_ids`) are independent lists: changing one never
        disturbs the other, and passing an empty list for either removes all of
        that kind of grant.

        `time_start` and `time_end` accept an explicit None, which makes that
        end of the share's range open.  Passing None for any other parameter is
        ignored by the server, since there is nothing sensible to clear it to.

        Args:
            datashare_id: UUID of the datashare to update
            datashare_name: New name for the datashare
            fulcra_data_types: Replacement list of data type IDs to share
            allowed_user_ids: Replacement list of Fulcra user IDs to share
                with; an empty list removes every individual recipient
            share_all_data: Whether to share all data types
            time_start: New start of the shared range, as an ISO 8601 string
                or `datetime`, or None to make it open-ended at the start.
                Must include a timezone offset.
            time_end: New end of the shared range, as an ISO 8601 string or
                `datetime`, or None to make it open-ended at the end.  Must
                include a timezone offset.
            allowed_group_ids: Replacement list of group UUIDs to share with;
                an empty list stops sharing with every group.  Every group must
                exist; if any does not, the server rejects the whole request
                and nothing about the share changes.

        Returns:
            A dict containing the updated datashare.

        Examples:
            Rename a share, touching nothing else:

            >>> updated = fulcra_client.shares.update(
            ...     datashare_id=share_id,
            ...     datashare_name="Updated Research Share",
            ... )

            Add a group without disturbing the individual recipients:

            >>> updated = fulcra_client.shares.update(
            ...     datashare_id=share_id,
            ...     allowed_group_ids=["cf362f80-ef41-4c08-b5e3-b18bd3d1524b"],
            ... )

            Make the share open-ended at both ends:

            >>> updated = fulcra_client.shares.update(
            ...     datashare_id=share_id, time_start=None, time_end=None
            ... )
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        datashare_body: dict = {}
        for key, value in (
            ("datashare_name", datashare_name),
            ("fulcra_data_types", fulcra_data_types),
            ("share_all_data", share_all_data),
        ):
            if value is not UNSET:
                datashare_body[key] = value
        for key, value in (("time_start", time_start), ("time_end", time_end)):
            if value is not UNSET:
                datashare_body[key] = value.isoformat() if value else None
        if allowed_user_ids is not UNSET:
            datashare_body["permissions"] = [
                {"allowed_fulcra_userid": user_id}
                for user_id in (allowed_user_ids or [])
            ]
        if allowed_group_ids is not UNSET:
            datashare_body["group_permissions"] = [
                {"allowed_group_id": group_id} for group_id in (allowed_group_ids or [])
            ]

        response = yield Request(
            f"/user/v1/datashare/{datashare_id}", method="PUT", data=datashare_body
        )
        return json.loads(response.content)

    @operation
    def list_outgoing(self) -> Steps[List[dict]]:
        """
        Retrieves all datashares created by the authenticated user.

        Returns a list of datashares that you have created to share your data
        with others.  Each one lists its individual recipients under
        `permissions` and the groups it is shared with under
        `group_permissions`.

        Returns:
            A list of datashare dicts.

        Examples:
                >>> datashares = fulcra_client.shares.list_outgoing()
                >>> datashares[0]
                {'datashare_id': '...', 'datashare_name': 'My Share', ...}
        """
        response = yield Request("/user/v1/datashare")
        return json.loads(response.content)

    @operation
    def get(self, datashare_id: str) -> Steps[dict]:
        """
        Retrieves a single datashare that you created.

        Args:
            datashare_id: UUID of the datashare

        Returns:
            The datashare, represented by a dict.

        Examples:
                >>> share = fulcra_client.shares.get(
                ...     "cf362f80-ef41-4c08-b5e3-b18bd3d1524b"
                ... )
                >>> share["group_permissions"]
                [{'allowed_group_id': '...'}]
        """
        response = yield Request(f"/user/v1/datashare/{datashare_id}")
        return json.loads(response.content)

    @operation
    def delete(self, datashare_id: str) -> Steps[None]:
        """
        Deletes a datashare that you created, revoking every grant it confers.

        Args:
            datashare_id: UUID of the datashare to delete

        Examples:
                >>> fulcra_client.shares.delete("cf362f80-ef41-4c08-b5e3-b18bd3d1524b")
        """
        yield Request(f"/user/v1/datashare/{datashare_id}", method="DELETE")

    @operation
    def list_incoming(self) -> Steps[List[Dict]]:
        """
        Retrieves the datasets that the authenticated user can read.

        There is one entry per grant, and `grant_type` says where each one
        comes from:

        - `self`: your own data.  Always the first entry, and the only one
          with a null `grant_id` and `datashare_id`.
        - `user`: a datashare somebody granted to you directly.
        - `group`: a datashare granted to a data group you participate in;
          `group_id` names the group.

        Because the two kinds of grant are independent, someone who holds both
        a direct grant and a group grant on the same datashare gets two
        entries: they carry the same `datashare_id` and differ in
        `grant_type`.  The sharer is identified by `sharing_fulcra_userid`.

        Pass an entry's `grant_id` to `leave` to give up
        that access; see that method for which grants you are allowed to
        remove.

        Examples:

                >>> datasets = fulcra_client.shares.list_incoming()
                >>> [d["grant_type"] for d in datasets]
                ['self', 'user', 'group']
                >>> datasets[2]["group_id"]
                'cf362f80-ef41-4c08-b5e3-b18bd3d1524b'
        """
        response = yield Request("/user/v1/dataset")
        return json.loads(response.content)

    @operation
    def leave(self, grant_id: str) -> Steps[None]:
        """
        Gives up your access to a dataset that was shared with you.

        Which grants you may remove depends on the grant's `grant_type`, as
        reported by `list_incoming`:

        - A `user` grant may be removed by the person it was granted to.
        - A `group` grant may only be removed by the person who created the
          datashare, since it confers access on everyone in the group.  If you
          reach a dataset through a group and want out, leave the group
          instead.

        Args:
            grant_id: The `grant_id` of the dataset grant to remove

        Examples:
                >>> fulcra_client.shares.leave("cf362f80-ef41-4c08-b5e3-b18bd3d1524b")
        """
        yield Request(f"/user/v1/dataset/{grant_id}", method="DELETE")

    @operation
    def shared_data_types(
        self,
        fulcra_userid: str,
        start_time: str | datetime.datetime,
        end_time: str | datetime.datetime,
    ) -> Steps[dict]:
        """
        Summarizes what another user has shared with you over a time range.

        Use this before querying someone else's data, rather than discovering
        the boundaries of your access by being denied.

        A share counts toward the answer only if it *fully covers* the
        requested window, and the end of the window is compared strictly
        (`end_time < time_end`) -- so asking for exactly a share's declared
        range reports nothing, and you should ask about a window strictly
        inside it.  Access granted through a data group counts the same as a
        direct grant, so the answer changes as you join and leave groups.

        Having nothing shared with you is a normal answer, not an error: you
        get `all_data_types` False and an empty list.  Asking about yourself
        always reports `all_data_types` True.

        Shared file paths are not reported here, and the legacy `input:custom`
        type is omitted.

        Args:
            fulcra_userid: The Fulcra UserID of the person sharing with you
            start_time: The start of the range (inclusive), as an ISO 8601
                string or `datetime` object
            end_time: The end of the range (exclusive), as an ISO 8601 string
                or `datetime` object

        Returns:
            A dict with two keys:

            - `all_data_types`: True if everything is shared with you, in
                which case `fulcra_data_types` is empty -- check this flag
                before reading the list
            - `fulcra_data_types`: the sorted data types you may read

        Examples:
            >>> allowed = fulcra_client.shares.shared_data_types(
            ...     "a24a9667-c2c6-4bbf-9a0f-4bef0afcb521",
            ...     start_time="2026-08-01T00:00:00Z",
            ...     end_time="2026-08-08T00:00:00Z",
            ... )
            >>> allowed
            {'all_data_types': False, 'fulcra_data_types': ['HeartRate', 'StepCount']}
        """
        params = {"start_time": start_time, "end_time": end_time}
        response = yield Request(
            f"/user/v1/shared/{fulcra_userid}/data_types", query=params
        )
        return json.loads(response.content)
