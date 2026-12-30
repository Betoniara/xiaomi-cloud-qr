# xiaomi-cloud-qr

Async Python library that signs in to the Xiaomi cloud with a QR code and lists the account's devices with their local (miIO) tokens.

The code is approved in the Xiaomi Home app, so the password, captcha and two-factor code are never handled by the program.

## Usage

```python
import aiohttp
from xiaomi_cloud_qr import QrLogin, get_devices

async with aiohttp.ClientSession() as session:
    login = QrLogin(session)
    code = await login.get_code()
    # Show code.image (PNG) or draw code.content as a QR code,
    # or open code.login_url in a browser
    account = await login.wait()
    for device in await get_devices(session, account):
        print(device.name, device.model, device.host)
```

Use a session of its own for each login: the account cookies are kept in it.

`get_devices` asks every region (`REGIONS`) and lists each device once. Pass `regions=["de"]` to ask only some.

## Errors

All errors derive from `XiaomiCloudError`.

| Error | Meaning |
|---|---|
| `CannotConnect` | Xiaomi could not be reached or did not answer with its API |
| `QrUnavailable` | Xiaomi did not provide a QR code |
| `QrExpired` | the code was not approved in time |
| `QrRejected` | the login was declined or not completed |
| `SessionExpired` | the account session is no longer valid |

## Limitations

- The API is not documented by Xiaomi and can change.
- The account session is not renewed; sign in again when it expires.
- `account` and `device.token` are secrets. They are left out of `repr()`, and the library does not log them.

## Development

```
pip install -e .[test]
ruff check . && ruff format --check .
pytest
```

A tag `vX.Y.Z` publishes that version to PyPI from GitHub Actions.
