"""The authenticated user: ``client.user``."""

import json
from typing import Dict

from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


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
