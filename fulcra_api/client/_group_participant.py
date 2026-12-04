"""Access to the data a group participant shares with the group's owner."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List, Optional, Union

from ._access import FulcraDataFrameMixin
from ._records import RecordsReader

if TYPE_CHECKING:
    from ._sync import FulcraAPI


class FulcraGroupParticipant(FulcraDataFrameMixin):
    """
    Accessor for the data that a group participant shares with the group
    owner.

    Obtain an instance via `FulcraAPI.group_participant`.  The data-access
    methods (`metric_time_series`, `metric_samples`, `moment_annotations`,
    `sleep_agg`, ...) have the same parameters and return types as their
    `FulcraAPI` counterparts, but are scoped to the participant's shared
    data; requests outside the group's data types or time range are
    rejected by the server.  The `fulcra_userid` parameter of these methods
    cannot be used here.

    Requests are authenticated by the `FulcraAPI` client that created this
    accessor; only the group's owner can access participant data.
    """

    def __init__(self, client: FulcraAPI, group_id: str, participant_id: str):
        self.client = client
        self.group_id = group_id
        self.participant_id = participant_id
        self._records: Optional[RecordsReader[FulcraGroupParticipant]] = None

    def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: Optional[dict] = None,
        data: Optional[Union[dict, List[dict]]] = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
    ) -> Any:
        """
        Make an authenticated request to the Fulcra API, using the parent
        client's credentials.
        """
        return self.client.fulcra_api(
            url_path,
            method=method,
            query=query,
            data=data,
            return_http_response=return_http_response,
            content_type=content_type,
        )

    def _v0_data_path(self, operation: str, fulcra_userid: Optional[str] = None) -> str:
        """
        Build the request path for a v0 data operation on the participant's
        shared data.

        The data API still spells a group "pool" in its route; that is a
        wire-level name only, and does not appear anywhere in this library's
        interface.
        """
        if fulcra_userid is not None:
            raise ValueError(
                "fulcra_userid cannot be specified when accessing group "
                "participant data"
            )
        return (
            f"/data/v0/pool/{self.group_id}/participant"
            f"/{self.participant_id}/{operation}"
        )

    def _v1_group_params(self, params: Optional[dict]) -> dict:
        """
        Return v1 API query params scoped to the participant's shared data.

        As in `_v0_data_path`, the data API's query parameter for the group is
        still named `pool_id` on the wire.
        """
        params = dict(params) if params else {}
        if params.get("fulcra_userid") is not None:
            raise ValueError(
                "fulcra_userid cannot be specified when accessing group "
                "participant data"
            )
        params["pool_id"] = self.group_id
        params["participant_id"] = self.participant_id
        return params

    def fulcra_v1alpha1_api(
        self, data_class: str, data_type: str, params: Optional[dict] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API, scoped to the participant's shared data.
        """
        return self.client.fulcra_v1alpha1_api(
            data_class, data_type, self._v1_group_params(params)
        )

    def fulcra_v1alpha1_api_path(
        self, path: str, params: Optional[dict[str, str]] = None
    ) -> bytes:
        """
        Make a call to the v1alpha1 API using a full path, scoped to the
        participant's shared data.
        """
        return self.client.fulcra_v1alpha1_api_path(path, self._v1_group_params(params))

    # --- how the shared steps (see `_transport`) read through a participant

    # The group endpoints don't serve v1 records.
    _supports_v1_records = False

    def _run(self, steps):
        return self.client._run(steps)

    def _owner_scope(self, data_type: dict) -> None:
        # Already scoped to the participant: never send a fulcra_userid.
        return None

    def _v1alpha1_query(self, params: Optional[dict]) -> dict:
        return self._v1_group_params(params)

    @property
    def records(self) -> RecordsReader[FulcraGroupParticipant]:
        """The participant's shared records (read only)."""
        if self._records is None:
            self._records = RecordsReader(self)
        return self._records

    def get_metadata(self) -> dict:
        """
        Retrieves this participant's metadata object.

        Returns:
            The participant's metadata, represented by a dict.
        """
        return self.client.groups.get_metadata(self.group_id, self.participant_id)

    def set_metadata(self, metadata: dict):
        """
        Replaces this participant's entire metadata object.

        To modify individual values instead, use `update_metadata`.

        Args:
            metadata: The new metadata object
        """
        self.client.groups.set_metadata(self.group_id, self.participant_id, metadata)

    def update_metadata(self, values: dict):
        """
        Updates some values on this participant's metadata.

        The given values are merged into the existing metadata object; other
        values are left unchanged.  To replace the entire object, use
        `set_metadata`.

        Args:
            values: The metadata values to set
        """
        self.client.groups.update_metadata(self.group_id, self.participant_id, values)
