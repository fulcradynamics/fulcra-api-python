from importlib import metadata

from .exceptions import (
    FulcraAPIError,
    FulcraAuthError,
    FulcraAuthUnavailable,
    FulcraError,
    FulcraHTTPError,
    FulcraReauthRequired,
    FulcraRequestError,
    FulcraTimeoutError,
)

try:
    __version__ = metadata.version(__name__)
except metadata.PackageNotFoundError:
    __version__ = "unknown"

__all__ = [
    "__version__",
    "FulcraAPIError",
    "FulcraAuthError",
    "FulcraAuthUnavailable",
    "FulcraError",
    "FulcraHTTPError",
    "FulcraReauthRequired",
    "FulcraRequestError",
    "FulcraTimeoutError",
]
