"""Devices of the account, read through the signed and encrypted cloud API."""

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .errors import CannotConnect, SessionExpired
from .login import Account, random_user_agent

_LOGGER = logging.getLogger(__name__)

REGIONS = ("cn", "de", "i2", "ru", "sg", "us")
REQUEST_TIMEOUT = ClientTimeout(total=20)
DEVICE_LIST_PATH = "/home/device_list"
DEVICE_LIST_QUERY = {
    "getVirtualModel": True,
    "getHuamiDevices": 1,
    "get_split_device": False,
    "support_smart_home": True,
}


@dataclass(frozen=True)
class Device:
    """A device of the account."""

    did: str
    name: str
    model: str
    host: str | None
    mac: str | None
    token: str | None = field(repr=False)
    """Token for local (miIO) control, if the device has one."""
    parent_id: str | None
    """ID of the gateway of a subdevice."""
    is_online: bool
    region: str


def _rc4(key: bytes, data: bytes) -> bytes:
    """RC4 as Xiaomi uses it: the first 1024 bytes of the key stream are dropped."""
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    i = j = 0
    result = bytearray()
    for position in range(1024 + len(data)):
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        if position >= 1024:
            result.append(data[position - 1024] ^ state[(state[i] + state[j]) % 256])
    return bytes(result)


def _signature(path: str, nonce: str, params: dict[str, str]) -> str:
    parts = ["POST", path, *(f"{key}={value}" for key, value in params.items()), nonce]
    return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


def _signed_nonce(ssecurity: str, nonce: str) -> str:
    digest = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce))
    return base64.b64encode(digest.digest()).decode()


def _encrypt(
    path: str, data: str, ssecurity: str, nonce: str, signed_nonce: str
) -> dict[str, str]:
    key = base64.b64decode(signed_nonce)
    params = {"data": data}
    params["rc4_hash__"] = _signature(path, signed_nonce, params)
    params = {
        name: base64.b64encode(_rc4(key, value.encode())).decode()
        for name, value in params.items()
    }
    return params | {
        "signature": _signature(path, signed_nonce, params),
        "ssecurity": ssecurity,
        "_nonce": nonce,
    }


async def _call(
    session: ClientSession, account: Account, region: str, path: str, query: Any
) -> Any:
    host = "api.io.mi.com" if region == "cn" else f"{region}.api.io.mi.com"
    minutes = int(time.time() / 60)
    nonce = base64.b64encode(os.urandom(8) + minutes.to_bytes(4, "big")).decode()
    signed_nonce = _signed_nonce(account.ssecurity, nonce)
    form = _encrypt(path, json.dumps(query), account.ssecurity, nonce, signed_nonce)
    try:
        async with session.post(
            f"https://{host}/app{path}",
            data=form,
            headers={
                "User-Agent": random_user_agent(),
                "Accept-Encoding": "identity",
                "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2",
                "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            },
            cookies={
                "userId": account.user_id,
                "serviceToken": account.service_token,
                "yetAnotherServiceToken": account.service_token,
                "locale": "en_GB",
                "channel": "MI_APP_STORE",
            },
            timeout=REQUEST_TIMEOUT,
        ) as response:
            _LOGGER.debug("Region %s: status %s", region, response.status)
            if response.status in (401, 403):
                raise SessionExpired("The session is not valid")
            if response.status != 200:
                raise CannotConnect(f"Status {response.status}")
            body = await response.text()
    except (ClientError, OSError) as err:
        raise CannotConnect("Xiaomi could not be reached") from err

    try:
        answer = json.loads(
            _rc4(base64.b64decode(signed_nonce), base64.b64decode(body, validate=True))
        )
    except (ValueError, binascii.Error):
        # Errors are not encrypted
        try:
            answer = json.loads(body)
        except ValueError as err:
            raise CannotConnect("Unexpected answer") from err
    if not isinstance(answer, dict):
        raise CannotConnect("Unexpected answer")
    if "auth err" in str(answer.get("message")) or answer.get("code") in (2, 3):
        raise SessionExpired("The session is not valid")
    if answer.get("code") != 0:
        raise CannotConnect(f"Error {answer.get('code')}")
    return answer.get("result")


async def _get_region(
    session: ClientSession, account: Account, region: str
) -> list[Device]:
    result = await _call(session, account, region, DEVICE_LIST_PATH, DEVICE_LIST_QUERY)
    devices = result.get("list") if isinstance(result, dict) else None
    if not isinstance(devices, list):
        raise CannotConnect("Unexpected answer")
    return [
        Device(
            did=str(device["did"]),
            name=device.get("name") or device.get("model") or str(device["did"]),
            model=device.get("model") or "",
            host=device.get("localip") or None,
            mac=device.get("mac") or None,
            token=device.get("token") or None,
            parent_id=device.get("parent_id") or None,
            is_online=bool(device.get("isOnline")),
            region=region,
        )
        for device in devices
        if isinstance(device, dict) and device.get("did")
    ]


async def get_devices(
    session: ClientSession, account: Account, regions: Iterable[str] = REGIONS
) -> list[Device]:
    """Return the devices of the given regions, each device once.

    A region that fails is skipped, unless all of them do. A device listed in
    several regions is taken from the one it is online in.
    """
    results = await asyncio.gather(
        *(_get_region(session, account, region) for region in regions),
        return_exceptions=True,
    )
    devices: dict[str, Device] = {}
    errors: list[BaseException] = []
    for result in results:
        if isinstance(result, BaseException):
            if not isinstance(result, (CannotConnect, SessionExpired)):
                raise result
            errors.append(result)
            continue
        for device in result:
            if device.did not in devices or (
                device.is_online and not devices[device.did].is_online
            ):
                devices[device.did] = device
    if errors and len(errors) == len(results):
        raise next((e for e in errors if isinstance(e, SessionExpired)), errors[0])
    return list(devices.values())
