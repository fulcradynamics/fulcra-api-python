"""The Fulcra API client, as it was imported before ``fulcra_api.client``.

The implementation now lives in ``fulcra_api.client``. This module keeps every
name it used to define importable from here, so existing imports such as
``from fulcra_api.core import FulcraAPI`` keep working.
"""

from . import record_validation  # noqa: F401
from .client import (
    AsyncFulcraAPI,
    FulcraAPI,
    FulcraAPIBase,
    FulcraDataAccessMixin,
    FulcraGroupParticipant,
)
from .client._common import (  # noqa: F401
    DEFAULT_TIMEOUT,
    FULCRA_OIDC_AUDIENCE,
    FULCRA_OIDC_CLIENT_ID,
    FULCRA_OIDC_DOMAIN,
    FULCRA_OIDC_SCOPE,
    REFRESH_LEEWAY,
    UNSET,
    UPLOAD_TIMEOUT,
    _boundary_timestamp,
    _from_httpx_status_error,
    _import_pandas,
    _parse_ndjson,
    _validation_message,
    is_notebook,
)
from .credentials import FulcraCredentials  # noqa: F401
from .exceptions import (  # noqa: F401
    FulcraAPIError,
    FulcraAuthError,
    FulcraRequestError,
    FulcraTimeoutError,
)
from .oidc import FulcraOIDCProvider  # noqa: F401
from .user_agent import build_user_agent  # noqa: F401

__all__ = [
    "AsyncFulcraAPI",
    "FulcraAPI",
    "FulcraAPIBase",
    "FulcraDataAccessMixin",
    "FulcraGroupParticipant",
]
