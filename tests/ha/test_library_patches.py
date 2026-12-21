"""The three patches the sync applies to the vendored library.

Why this exists: the patches give behaviour this integration depends on and
the parent project does not have. A sync to a newer parent release that
silently dropped one would still import and run.

1. Only the password step of the TELUS sign-in is a verdict on the credentials.
   A refusal at a later step, after the password was accepted, is a failed
   connection (retried) and never "wrong password" (which Home Assistant does
   not retry, and which takes every entity down until someone signs in again).
2. A websocket that connects and is closed at once is retried with a growing
   wait. Unpatched, each successful handshake resets the wait to almost nothing.
3. The planned websocket replacement opens the new connection before closing
   the old one, and retries a hanging handshake with the token it already has.
   Unpatched, the old connection is closed first, and on an endpoint where
   handshakes often hang every such hang is time with no live updates.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from yarl import URL

import custom_components.telus_smarthome_alarmdotcom.upstream  # noqa: F401  makes the library importable
import _telus_pyalarmdotcomajax as pyadc
from _telus_pyalarmdotcomajax.controllers.auth import AuthenticationController as AuthController
from _telus_pyalarmdotcomajax.websocket import client as ws_client

AUTHORIZE = URL("https://example.invalid/authorize?acr_values=ci-loa2-smarthome")


def signer(statuses: list[int], final_url: str = "https://example.invalid/elsewhere"):
    """An object `_submit_telus_credentials` can run on, answering each request in turn."""
    remaining = list(statuses)
    requests: list[str] = []

    @asynccontextmanager
    async def create_request(method, url, *args, **kwargs):
        requests.append(url)
        yield SimpleNamespace(status=remaining.pop(0), content_type="text/html", url=URL(final_url), history=())

    fake = SimpleNamespace(
        _bridge=SimpleNamespace(create_request=create_request), _username="owner@example.com", _password="pw",
        _is_portal_dashboard=AuthController._is_portal_dashboard,
    )
    return fake, requests


@pytest.mark.parametrize("status", [400, 401, 403, 423])
async def test_a_refused_password_is_bad_credentials(status: int) -> None:
    fake, requests = signer([status])

    with pytest.raises(pyadc.AuthenticationFailed):
        await AuthController._submit_telus_credentials(fake, AUTHORIZE)

    assert len(requests) == 1


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_a_refusal_after_the_password_was_accepted_is_not_bad_credentials(status: int) -> None:
    fake, requests = signer([200, status])

    with pytest.raises(pyadc.UnexpectedResponse) as raised:
        await AuthController._submit_telus_credentials(fake, AUTHORIZE)

    assert not isinstance(raised.value, pyadc.AuthenticationException)
    assert len(requests) == 2


async def test_landing_somewhere_else_is_not_bad_credentials() -> None:
    fake, requests = signer([200, 200, 200])

    with pytest.raises(pyadc.UnexpectedResponse) as raised:
        await AuthController._submit_telus_credentials(fake, AUTHORIZE)

    assert not isinstance(raised.value, pyadc.AuthenticationException)
    assert len(requests) == 3


def test_ordinary_reconnects_keep_the_parent_schedule_above_a_floor() -> None:
    wait = ws_client.reconnect_wait_s
    assert wait(1, 0, 0.5) == 5
    assert wait(3, 0, 0.5) == 15
    assert wait(1000, 0, 0.99) == ws_client.MAX_RECONNECT_WAIT_S
    # Jitter near zero used to mean an immediate retry.
    assert wait(1, 0, 0.0) == 2
    assert wait(0, 0, 0.9) == 2


def test_connections_that_die_at_once_back_off_whatever_the_attempt_count() -> None:
    wait = ws_client.reconnect_wait_s
    # A successful handshake resets the attempt count, so it is always low here.
    waits = [wait(1, short_lived, 0.0) for short_lived in range(1, 8)]

    assert waits == [30, 60, 120, 240, 300, 300, 300]
    assert wait(1, 50, 0.0) == ws_client.MAX_RECONNECT_WAIT_S
    # Never shorter than the ordinary schedule would have been.
    assert wait(20, 1, 0.9) == 180


class FakeSocket:
    """A websocket: yields the text put on it until its context is left."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False
        self.close_code = None
        self._messages: asyncio.Queue = asyncio.Queue()

    def push(self, text: str) -> None:
        self._messages.put_nowait(SimpleNamespace(type=ws_client.aiohttp.WSMsgType.TEXT, data=text, extra=None))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self._messages.get()


class FakeAccount:
    """What the reader needs of the library's bridge. `handshakes` scripts each connect: "ok" or "hang"."""

    def __init__(self, handshakes: list[str]) -> None:
        self.handshakes = list(handshakes)
        self.sockets: list[FakeSocket] = []
        self.log: list[str] = []
        self.tokens = 0
        self.reconciles = 0
        self.states: list = []
        self.events = SimpleNamespace(publish=self._publish)
        self.connected = asyncio.Event()

    def _publish(self, event) -> None:
        if hasattr(event, "current_state"):
            self.states.append(event.current_state)

    async def get(self, **kwargs):
        self.tokens += 1
        return SimpleNamespace(metadata={"endpoint": "wss://example.invalid"}, value=f"token{self.tokens}")

    def request_reconcile(self, reason: str) -> None:
        self.reconciles += 1

    @asynccontextmanager
    async def ws_connect(self, url: str):
        token = url.rsplit("=", 1)[1]
        if self.handshakes.pop(0) == "hang":
            self.log.append(f"hang {token}")
            await asyncio.sleep(3600)
        socket = FakeSocket(f"socket{len(self.sockets) + 1}")
        self.sockets.append(socket)
        self.log.append(f"open {socket.name} {token}")
        self.connected.set()
        try:
            yield socket
        finally:
            socket.closed = True
            self.log.append(f"close {socket.name}")


async def run_reader(monkeypatch, handshakes: list[str], until, lifetime: float = 0.05):
    """Run the patched reader against a scripted account until `until(account)` holds."""
    monkeypatch.setattr(ws_client, "WS_TOKEN_LIFETIME_S", lifetime)
    monkeypatch.setattr(ws_client, "WS_REPLACE_HANDSHAKE_TIMEOUT_S", 0.02)
    monkeypatch.setattr(ws_client, "WS_CONNECT_TIMEOUT_S", 0.02)
    monkeypatch.setattr(ws_client, "reconnect_wait_s", lambda *args: 0)
    account = FakeAccount(handshakes)
    client = ws_client.WebSocketClient(account)
    reader = asyncio.create_task(client._event_reader())
    try:
        async with asyncio.timeout(5):
            while not until(account):
                assert not reader.done(), reader.exception()
                await asyncio.sleep(0.005)
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
    return account, client


async def test_the_replacement_is_open_before_the_old_connection_is_closed(monkeypatch) -> None:
    account, _ = await run_reader(monkeypatch, ["ok", "ok", "ok"], lambda a: "close socket1" in a.log)

    assert account.log.index("open socket2 token2") < account.log.index("close socket1")
    # Nothing was lost, so nothing is announced and no extra full refresh is asked for.
    assert ws_client.WebSocketState.DISCONNECTED not in account.states
    assert account.reconciles == 1


async def test_a_hanging_handshake_is_retried_with_the_same_token_while_the_old_one_is_read(monkeypatch) -> None:
    def late_message(account: FakeAccount) -> bool:
        # Sent on the old connection once the first replacement handshake is already hanging.
        if "hang token2" in account.log and not getattr(account, "pushed", False):
            account.pushed = True
            account.sockets[0].push("during-replacement")
        return "close socket1" in account.log

    account, client = await run_reader(monkeypatch, ["ok", "hang", "hang", "ok", "ok"], late_message)

    assert account.log[:5] == ["open socket1 token1", "hang token2", "hang token2", "open socket2 token2", "close socket1"]
    assert account.tokens == 2
    assert "during-replacement" in list(client._event_history)
    assert ws_client.WebSocketState.DISCONNECTED not in account.states


async def test_when_no_replacement_can_be_opened_the_reader_reconnects_the_ordinary_way(monkeypatch) -> None:
    hangs = ["hang"] * ws_client.WS_REPLACE_HANDSHAKES
    account, _ = await run_reader(
        monkeypatch, ["ok", *hangs, "ok", "ok", "ok"], lambda a: "open socket2 token3" in a.log
    )

    assert account.log[: len(hangs) + 3] == [
        "open socket1 token1", *["hang token2"] * len(hangs), "close socket1", "open socket2 token3",
    ]
    # A gap this time: the new connection asks for the full refresh that covers it.
    assert account.reconciles == 2
