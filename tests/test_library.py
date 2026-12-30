"""Tests against a local stand-in for the Xiaomi servers."""

import base64
import json

import pytest
from aiohttp import ClientConnectionError, ClientSession, web
from aiohttp.test_utils import TestServer
from yarl import URL

from xiaomi_cloud_qr import (
    Account,
    CannotConnect,
    QrExpired,
    QrLogin,
    QrRejected,
    QrUnavailable,
    SessionExpired,
    devices,
    get_devices,
    login,
)

SSECURITY = base64.b64encode(b"0123456789abcdef").decode()
ACCOUNT = Account("42", SSECURITY, "ticket/+=")


class Cloud:
    """Xiaomi servers; tests replace single answers."""

    def __init__(self):
        self.answers = {}
        self.regions = {}
        self.polls = 0

    def passport(self, name, default):
        answer = self.answers.get(name, default)
        if isinstance(answer, web.Response):
            return answer
        return web.Response(text="&&&START&&&" + json.dumps(answer))

    async def handle(self, request):
        base = f"http://{request.host}"
        path = request.path
        if path == "/pass/serviceLogin":
            assert request.cookies["deviceId"]
            location = "https://x/y?serviceParam=p"
            info = {"qs": "q", "callback": "c", "_sign": "s", "location": location}
            return self.passport("start", info)
        if path == "/longPolling/loginUrl":
            assert request.query["serviceParam"] == "p"
            code = {
                "code": 0,
                "qr": f"{base}/qr",
                "lp": f"{base}/lp",
                "loginUrl": f"{base}/login",
                "timeout": self.answers.get("timeout", 300),
            }
            return self.passport("code", code)
        if path == "/qr":
            return web.Response(body=b"PNG")
        if path == "/login":
            raise web.HTTPFound("/signin?_json=true&sid=x")
        if path == "/lp":
            self.polls += 1
            approved = {
                "code": 0,
                "location": f"{base}/sts",
                "userId": 42,
                "ssecurity": SSECURITY,
            }
            return self.passport("lp", approved)
        if path == "/sts":
            response = web.Response(text="ok")
            if self.answers.get("ticket", True):
                response.set_cookie("serviceToken", "ticket")
            return response
        return await self.api(request)

    async def api(self, request):
        region = request.query["region"]
        assert request.path == "/app/home/device_list"
        assert request.cookies["serviceToken"] == ACCOUNT.service_token
        form = await request.post()
        nonce = devices._signed_nonce(SSECURITY, form["_nonce"])
        key = base64.b64decode(nonce)
        plain = {
            name: devices._rc4(key, base64.b64decode(form[name])).decode()
            for name in ("data", "rc4_hash__")
        }
        path = "/home/device_list"
        data = {"data": plain["data"]}
        assert plain["rc4_hash__"] == devices._signature(path, nonce, data)
        sent = {name: form[name] for name in ("data", "rc4_hash__")}
        assert form["signature"] == devices._signature(path, nonce, sent)
        assert json.loads(plain["data"])["getHuamiDevices"] == 1
        answer = self.regions.get(region, [])
        if isinstance(answer, web.Response):
            return answer
        body = json.dumps({"code": 0, "result": {"list": answer}}).encode()
        return web.Response(text=base64.b64encode(devices._rc4(key, body)).decode())


@pytest.fixture
def cloud():
    return Cloud()


@pytest.fixture
async def session(cloud, monkeypatch):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", cloud.handle)
    async with TestServer(app) as server, ClientSession() as client:
        for name in ("SERVICE_LOGIN_URL", "QR_URL"):
            url = URL(getattr(login, name))
            monkeypatch.setattr(login, name, str(server.make_url(url.path_qs)))
        post = client.post

        def to_server(url, **kwargs):
            url = URL(url)
            region = url.host.removesuffix("api.io.mi.com").strip(".") or "cn"
            return post(server.make_url(url.path).with_query(region=region), **kwargs)

        monkeypatch.setattr(client, "post", to_server)
        yield client


async def test_login(session):
    qr = QrLogin(session)
    code = await qr.get_code()
    assert code.image == b"PNG"
    assert URL(code.content).path == "/login"
    assert URL(code.login_url).path_qs == "/signin?sid=x"
    assert code.expires_in == 300
    account = await qr.wait()
    assert account == Account("42", SSECURITY, "ticket")
    assert repr(account) == "Account()"
    assert "signin" not in repr(code)


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ({"start": {"code": 1}}, QrUnavailable),
        ({"start": web.Response(text="<html>")}, CannotConnect),
        ({"start": []}, CannotConnect),
        ({"code": {"code": 7}}, QrUnavailable),
        ({"code": web.Response(status=503)}, CannotConnect),
    ],
)
async def test_no_code(cloud, session, answers, error):
    cloud.answers = answers
    with pytest.raises(error):
        await QrLogin(session).get_code()


@pytest.mark.parametrize(
    ("answers", "error"),
    [
        ({"lp": {"code": 70016}}, QrRejected),
        ({"lp": {"code": 0}}, QrRejected),
        ({"lp": web.Response(status=500)}, CannotConnect),
        ({"ticket": False}, QrRejected),
        ({"timeout": 0}, QrExpired),
    ],
)
async def test_not_approved(cloud, session, answers, error):
    cloud.answers = answers
    qr = QrLogin(session)
    await qr.get_code()
    with pytest.raises(error):
        await qr.wait()


async def test_wait_needs_code(session):
    with pytest.raises(QrUnavailable):
        await QrLogin(session).wait()


async def test_poll_is_repeated_and_connection_lost(cloud, session, monkeypatch):
    qr = QrLogin(session)
    await qr.get_code()
    original = qr._get
    errors = [TimeoutError(), TimeoutError()]

    async def flaky(*args):
        if errors:
            raise errors.pop()
        return await original(*args)

    monkeypatch.setattr(qr, "_get", flaky)
    assert (await qr.wait()).user_id == "42"
    assert cloud.polls == 1
    errors.append(ClientConnectionError())
    with pytest.raises(CannotConnect):
        await qr.wait()


def listed(**changes):
    return {
        "did": "1",
        "name": "Vacuum",
        "model": "roborock.vacuum.s5",
        "localip": "192.0.2.5",
        "mac": "AA:BB:CC:DD:EE:FF",
        "token": "a" * 32,
        "isOnline": True,
    } | changes


async def test_devices(cloud, session):
    stale = listed(localip="192.0.2.99", isOnline=False)
    cloud.regions = {
        "cn": [stale],
        "de": [listed(), listed(did="2", token="", localip="", parent_id="1"), {}],
        "us": [stale],
        "ru": web.Response(status=500),
    }
    found = {device.did: device for device in await get_devices(session, ACCOUNT)}
    assert list(found) == ["1", "2"]
    assert found["1"].host == "192.0.2.5"
    assert found["1"].region == "de"
    assert "a" * 32 not in repr(found["1"])
    assert found["2"].token is None
    assert found["2"].host is None
    assert found["2"].parent_id == "1"


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (lambda: web.Response(status=500), CannotConnect),
        (lambda: web.Response(text="<html>"), CannotConnect),
        (lambda: web.Response(text='{"code": 8}'), CannotConnect),
        (lambda: web.Response(status=401), SessionExpired),
        (lambda: web.Response(text='{"code": 3, "message": "x"}'), SessionExpired),
    ],
)
async def test_devices_fail(cloud, session, answer, error):
    cloud.regions = {"de": answer()}
    with pytest.raises(error):
        await get_devices(session, ACCOUNT, ["de"])


async def test_no_devices(session):
    assert await get_devices(session, ACCOUNT) == []


def test_rc4():
    """The value matches the implementation of the micloud library."""
    encrypted = bytes.fromhex("beed7f2b")
    assert devices._rc4(b"Key", b"text") == encrypted
    assert devices._rc4(b"Key", encrypted) == b"text"
