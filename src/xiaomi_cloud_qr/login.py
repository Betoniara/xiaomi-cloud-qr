"""QR code login, approved in the Xiaomi Home app."""

import json
import logging
import random
import string
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

from .errors import CannotConnect, QrExpired, QrRejected, QrUnavailable

_LOGGER = logging.getLogger(__name__)

SERVICE_LOGIN_URL = (
    "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true"
)
QR_URL = "https://account.xiaomi.com/longPolling/loginUrl"
JSON_PREFIX = "&&&START&&&"

REQUEST_TIMEOUT = ClientTimeout(total=15)
# Xiaomi holds each long poll open; it is asked again until the code expires
POLL_TIMEOUT = 60
CODE_LIFETIME = 300
CODE_LIFETIME_MAX = 900


@dataclass(frozen=True)
class QrCode:
    """A QR code to approve in the Xiaomi Home app."""

    content: str = field(repr=False)
    """Text of the code, to draw it yourself."""
    image: bytes = field(repr=False)
    """PNG image of the same code."""
    login_url: str = field(repr=False)
    """Page that signs in with a browser instead of scanning the code."""
    expires_in: float
    """Seconds until the code expires."""


@dataclass(frozen=True)
class Account:
    """An account session. The fields are secrets."""

    user_id: str = field(repr=False)
    ssecurity: str = field(repr=False)
    service_token: str = field(repr=False)


def _parse_json(body: bytes) -> dict[str, Any]:
    try:
        result = json.loads(body.decode().removeprefix(JSON_PREFIX))
    except ValueError as err:
        raise CannotConnect("Unexpected answer") from err
    if not isinstance(result, dict):
        raise CannotConnect("Unexpected answer")
    return result


def random_user_agent() -> str:
    """Return a user agent of the Xiaomi Home app."""
    prefix = "".join(random.choices(string.ascii_lowercase, k=18))
    agent_id = "".join(random.choices("ABCDE", k=13))
    return f"{prefix}-{agent_id} APP/com.xiaomi.mihome APPV/10.5.201"


class QrLogin:
    """Get a QR code, then wait until it is approved."""

    def __init__(self, session: ClientSession) -> None:
        """Initialize with a session used only for this login."""
        self._session = session
        self._session.cookie_jar.update_cookies(
            {
                "sdkVersion": "accountsdk-18.8.15",
                "deviceId": "".join(random.choices(string.ascii_lowercase, k=6)),
            }
        )
        self._headers = {
            "User-Agent": random_user_agent(),
            "Content-Type": "application/x-www-form-urlencoded",
        }
        self._poll_url: str | None = None
        self._deadline = 0.0

    async def _get(
        self, url: str | URL, step: str, timeout: ClientTimeout = REQUEST_TIMEOUT
    ) -> bytes:
        async with self._session.get(
            url, headers=self._headers, timeout=timeout
        ) as response:
            _LOGGER.debug("%s: status %s", step, response.status)
            if response.status != 200:
                raise CannotConnect(f"Status {response.status}")
            return await response.read()

    async def get_code(self) -> QrCode:
        """Request a QR code."""
        try:
            info = _parse_json(await self._get(SERVICE_LOGIN_URL, "Start"))
            query = {
                "_qrsize": "480",
                "qs": info["qs"],
                "bizDeviceType": "",
                "callback": info["callback"],
                "_json": "true",
                "theme": "",
                "sid": "xiaomiio",
                "needTheme": "false",
                "showActiveX": "false",
                "serviceParam": URL(info["location"]).query["serviceParam"],
                "_local": "zh_CN",
                "_sign": info["_sign"],
                "_dc": str(int(time.time() * 1000)),
            }
            code = _parse_json(await self._get(URL(QR_URL).with_query(query), "Code"))
            image = await self._get(code["qr"], "Image")
            login_url = await self._browser_url(code["loginUrl"])
            self._poll_url = code["lp"]
        except (ClientError, OSError) as err:
            raise CannotConnect("Xiaomi could not be reached") from err
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Incomplete answer (%s)", type(err).__name__)
            raise QrUnavailable("Xiaomi did not provide a QR code") from err

        try:
            lifetime = min(max(float(code["timeout"]), 0), CODE_LIFETIME_MAX)
        except (KeyError, TypeError, ValueError):
            lifetime = CODE_LIFETIME
        self._deadline = time.monotonic() + lifetime
        return QrCode(code["loginUrl"], image, login_url, lifetime)

    async def _browser_url(self, url: str) -> str:
        """Resolve the link to the sign-in page instead of its JSON version."""
        try:
            async with self._session.get(
                url,
                headers=self._headers,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as response:
                location = response.headers.get("Location")
            if not location:
                return url
            return str(URL(url).join(URL(location)).without_query_params("_json"))
        except (ClientError, OSError, ValueError):
            return url

    async def wait(self) -> Account:
        """Wait for the approval and return the account session."""
        if self._poll_url is None:
            raise QrUnavailable("Request a code first")
        try:
            answer = await self._poll(self._poll_url)
            if answer.get("code") != 0:
                _LOGGER.debug("Refused with code %s", answer.get("code"))
                raise QrRejected("The login was not approved")
            async with self._session.get(
                answer["location"], headers=self._headers, timeout=REQUEST_TIMEOUT
            ) as response:
                _LOGGER.debug("Finish: status %s", response.status)
                cookie = response.cookies.get("serviceToken")
            if cookie is None or not cookie.value:
                raise QrRejected("Xiaomi did not issue a session")
            return Account(str(answer["userId"]), answer["ssecurity"], cookie.value)
        except (ClientError, OSError) as err:
            raise CannotConnect("Xiaomi could not be reached") from err
        except KeyError as err:
            raise QrRejected("Incomplete answer") from err

    async def _poll(self, url: str) -> dict[str, Any]:
        while (remaining := self._deadline - time.monotonic()) > 0:
            timeout = ClientTimeout(total=min(remaining, POLL_TIMEOUT))
            try:
                return _parse_json(await self._get(url, "Poll", timeout))
            except TimeoutError:
                continue
        raise QrExpired("The code expired")
