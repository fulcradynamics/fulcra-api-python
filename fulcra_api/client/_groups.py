"""Data groups: ``client.groups``."""

import datetime
import json
from typing import List, Optional

from ._common import UNSET, _boundary_timestamp
from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


class Groups(Namespace[C]):
    """Data groups: those you own, and those you've joined."""

    @operation
    def list(self, subscribed_only: bool = False) -> Steps[List[dict]]:
        """
        Retrieves a list of data groups.

        By default, returns all public groups plus every group you own,
        public or not.  When `subscribed_only` is True, returns only the
        groups that you have joined; each of these also includes your
        `participant_id` and `joined_at` values.

        Args:
            subscribed_only: When True, return only groups you have joined
                (default: False)

        Returns:
            A list of groups; each is represented by a dict.

        Examples:
                >>> groups = fulcra_client.groups.list(subscribed_only=True)
                >>> groups[0]["title"]
                'My Research Study'
        """
        query = {}
        if subscribed_only:
            query["subscribed_only"] = "true"
        response = yield Request("/user/v1/group", query=query)
        return json.loads(response.content)

    @operation
    def get(self, group_id: str) -> Steps[dict]:
        """
        Retrieves the description of a single data group.

        Args:
            group_id: UUID of the group

        Returns:
            The group, represented by a dict.
        """
        response = yield Request(f"/user/v1/group/{group_id}")
        return json.loads(response.content)

    @operation
    def create(
        self,
        title: str,
        responsible_entity: str,
        description: str,
        *,
        fulcra_data_types: Optional[List[str]] = None,
        group_url: Optional[str] = None,
        time_start: Optional[str | datetime.datetime] = None,
        time_end: Optional[str | datetime.datetime] = None,
        detail_markdown: Optional[str] = None,
        agreement_markdown: Optional[str] = None,
        withdraw_markdown: Optional[str] = None,
        header_image_url: Optional[str] = None,
        preview_image_url: Optional[str] = None,
        friendly_id: Optional[str] = None,
    ) -> Steps[dict]:
        """
        Creates a new data group that other Fulcra users can join.

        When a participant joins the group, they share read-only access to
        their data (limited to `fulcra_data_types` and the given time range)
        with you until they leave the group.

        Most group parameters are immutable after creation; for example, the group
        owner can't later change the conditions of the data you agreed to share when
        you join.

        A group does not have to collect anything.  Omit `fulcra_data_types`
        and joining shares no data at all, which makes the group a pure
        audience: other users can share their own data with everyone in it by
        naming it in `allowed_group_ids` on `shares.create`.  Since the
        group's data types are immutable too, such a group can never start
        collecting data later.

        Args:
            title: Title of the group
            responsible_entity: The person or organization responsible for
                the group
            description: Description of the group
            fulcra_data_types: Optional list of Fulcra data types that
                participants will share.  When omitted, participants share
                nothing.
            group_url: Optional URL of the webapp associated with this group
            time_start: Optional start of the shared data time range, as an
                ISO 8601 string or `datetime`.  Must include a timezone offset.
            time_end: Optional end of the shared data time range, as an ISO
                8601 string or `datetime`.  Must include a timezone offset.
            detail_markdown: Optional markdown shown on the group's detail view
            agreement_markdown: Optional markdown shown when a user joins
            withdraw_markdown: Optional markdown shown when a user leaves
            header_image_url: Optional URL of the group's header image
            preview_image_url: Optional URL of the group's preview image
            friendly_id: Optional human-friendly identifier for the group

        Returns:
            The created group, represented by a dict.

        Examples:
                >>> group = fulcra_client.groups.create(
                ...     title="Step Challenge",
                ...     responsible_entity="Fulcra Dynamics",
                ...     description="A month-long step challenge.",
                ...     fulcra_data_types=["StepCount"],
                ...     group_url="https://example.com/challenge",
                ... )

            A group that collects nothing, to share data into later:

                >>> group = fulcra_client.groups.create(
                ...     title="Research Cohort",
                ...     responsible_entity="Fulcra Dynamics",
                ...     description="Members receive data shared with them.",
                ... )
                >>> group["fulcra_data_types"]
                []
        """
        time_start = _boundary_timestamp(time_start, "time_start")
        time_end = _boundary_timestamp(time_end, "time_end")

        group_body = {
            "title": title,
            "is_public": False,
            "responsible_entity": responsible_entity,
            "description": description,
            "time_start": time_start.isoformat() if time_start else None,
            "time_end": time_end.isoformat() if time_end else None,
            # The server requires the key to be present; an empty list is what
            # makes a group that collects nothing.
            "fulcra_data_types": fulcra_data_types or [],
            "group_url": group_url,
            "detail_markdown": detail_markdown,
            "agreement_markdown": agreement_markdown,
            "withdraw_markdown": withdraw_markdown,
            "header_image_url": header_image_url,
            "preview_image_url": preview_image_url,
            "friendly_id": friendly_id,
        }
        response = yield Request("/user/v1/group", method="POST", data=group_body)
        return json.loads(response.content)["group"]

    @operation
    def update(
        self,
        group_id: str,
        description: Optional[str] = UNSET,
        header_image_url: Optional[str] = UNSET,
        preview_image_url: Optional[str] = UNSET,
        view_description: Optional[dict] = UNSET,
    ) -> Steps[dict]:
        """
        Updates the editable fields of a group that you own.

        Only the fields listed here can be changed after creation; all other
        group parameters are immutable.  Fields that are not passed are not
        modified.  Passing None explicitly clears the field
        (`header_image_url`, `preview_image_url`, and `view_description`
        only; the server does not allow clearing `description`).

        Args:
            group_id: UUID of the group to update
            description: New description for the group
            header_image_url: New URL of the group's header image, or None
                to clear it
            preview_image_url: New URL of the group's preview image, or None
                to clear it
            view_description: New dict describing the group's view, or None
                to clear it

        Returns:
            The updated group, represented by a dict.

        Examples:
            To change a group's description (other fields are untouched):

            >>> group = fulcra_client.groups.update(
            ...     group_id="cf362f80-ef41-4c08-b5e3-b18bd3d1524b",
            ...     description="A month-long step challenge, now with prizes.",
            ... )

            To set a header image and clear the preview image in one call:

            >>> group = fulcra_client.groups.update(
            ...     group_id="cf362f80-ef41-4c08-b5e3-b18bd3d1524b",
            ...     header_image_url="https://example.com/header.png",
            ...     preview_image_url=None,
            ... )
            >>> group["preview_image_url"] is None
            True
        """
        group_body = {
            k: v
            for k, v in {
                "description": description,
                "header_image_url": header_image_url,
                "preview_image_url": preview_image_url,
                "view_description": view_description,
            }.items()
            if v is not UNSET
        }
        response = yield Request(
            f"/user/v1/group/{group_id}", method="PUT", data=group_body
        )
        return json.loads(response.content)

    @operation
    def delete(self, group_id: str) -> Steps[None]:
        """
        Deletes a group that you own.

        Args:
            group_id: UUID of the group to delete
        """
        yield Request(f"/user/v1/group/{group_id}", method="DELETE")

    @operation
    def join(self, group_id: str) -> Steps[dict]:
        """
        Joins a data group as a participant.

        Joining shares read-only access to your data (limited to the group's
        data types and time range) with the group's owner until you leave.
        The owner sees you only as the returned anonymized `participant_id`,
        never your Fulcra UserID.

        Args:
            group_id: UUID of the group to join

        Returns:
            A dict containing the `group_id`, your `participant_id`, and your
            `joined_at` time.
        """
        response = yield Request(f"/user/v1/group/{group_id}/membership", method="POST")
        return json.loads(response.content)

    @operation
    def leave(self, group_id: str) -> Steps[None]:
        """
        Leaves a data group, revoking the owner's access to your data.

        Args:
            group_id: UUID of the group to leave
        """
        yield Request(f"/user/v1/group/{group_id}/membership", method="DELETE")

    @operation
    def participants(self, group_id: str) -> Steps[List[str]]:
        """
        Retrieves the participant IDs of a group that you own.

        Participant IDs are anonymized UUIDs that are only meaningful within
        this group; they do not reveal participants' Fulcra UserIDs.

        Args:
            group_id: UUID of the group

        Returns:
            A list of participant ID strings.
        """
        response = yield Request(f"/user/v1/group/{group_id}/participants")
        return json.loads(response.content)

    @operation
    def get_metadata(self, group_id: str, participant_id: str) -> Steps[dict]:
        """
        Retrieves the metadata object for a participant in a group you own.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group

        Returns:
            The participant's metadata, represented by a dict.
        """
        response = yield Request(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata"
        )
        return json.loads(response.content)

    @operation
    def set_metadata(
        self, group_id: str, participant_id: str, metadata: dict
    ) -> Steps[None]:
        """
        Replaces the metadata object for a participant in a group you own.

        This overwrites the participant's entire metadata object; to modify
        individual values, use `update_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            metadata: The new metadata object
        """
        yield Request(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata",
            method="PUT",
            data=metadata,
        )

    @operation
    def update_metadata(
        self, group_id: str, participant_id: str, values: dict
    ) -> Steps[None]:
        """
        Updates some values on a participant's metadata in a group you own.

        The given values are merged into the participant's existing metadata
        object; other values are left unchanged.  To replace the entire
        object, use `set_metadata` instead.

        Args:
            group_id: UUID of the group
            participant_id: Participant ID within the group
            values: The metadata values to set
        """
        yield Request(
            f"/user/v1/group/{group_id}/participants/{participant_id}/metadata",
            method="PATCH",
            data=values,
        )

    @operation
    def jwks(self) -> Steps[dict]:
        """
        Retrieves the group public keys as a JWKS.

        Group webapps can use these keys to validate the participant JWTs
        that Context sends when authenticating requests.

        Requires a valid access token.  (The underlying route defines no
        authentication requirement, but the API gateway currently rejects
        unauthenticated requests.)

        Returns:
            The JWKS, represented by a dict.
        """
        response = yield Request("/user/v1/group/.well-known/jwks.json")
        return json.loads(response.content)
