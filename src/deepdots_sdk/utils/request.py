"""Re-export of :mod:`magicfeedback_sdk.utils.request` under the Deepdots name."""

from magicfeedback_sdk.utils.request import (
    DEFAULT_POOL_MAXSIZE,
    DEFAULT_TIMEOUT,
    HttpTransport,
    make_request,
)

__all__ = ["DEFAULT_POOL_MAXSIZE", "DEFAULT_TIMEOUT", "HttpTransport", "make_request"]
