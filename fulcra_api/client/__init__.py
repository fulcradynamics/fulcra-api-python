"""The Fulcra API clients.

- `FulcraAPI`: the client.
- `FulcraGroupParticipant`: the data a group participant shares with the
  group's owner (see `FulcraAPI.group_participant`).
"""

from ._access import FulcraDataAccessMixin
from ._group_participant import FulcraGroupParticipant
from ._sync import FulcraAPI

__all__ = ["FulcraAPI", "FulcraDataAccessMixin", "FulcraGroupParticipant"]
