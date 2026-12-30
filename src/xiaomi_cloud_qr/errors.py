"""Errors of the library."""


class XiaomiCloudError(Exception):
    """Base of all errors."""


class CannotConnect(XiaomiCloudError):
    """Xiaomi could not be reached or did not answer with its API."""


class QrUnavailable(XiaomiCloudError):
    """Xiaomi did not provide a QR code."""


class QrExpired(XiaomiCloudError):
    """The code was not approved in time."""


class QrRejected(XiaomiCloudError):
    """The login was declined or not completed."""


class SessionExpired(XiaomiCloudError):
    """The account session is no longer valid."""
