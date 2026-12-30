"""Sign in to the Xiaomi cloud with a QR code and list the account's devices."""

from .devices import REGIONS, Device, get_devices
from .errors import (
    CannotConnect,
    QrExpired,
    QrRejected,
    QrUnavailable,
    SessionExpired,
    XiaomiCloudError,
)
from .login import Account, QrCode, QrLogin

__all__ = [
    "REGIONS",
    "Account",
    "CannotConnect",
    "Device",
    "QrCode",
    "QrExpired",
    "QrLogin",
    "QrRejected",
    "QrUnavailable",
    "SessionExpired",
    "XiaomiCloudError",
    "get_devices",
]
