"""The two patches the sync applies to the vendored library.

Why this exists: both patches restore behaviour this integration depends on
and the parent project does not have. A sync to a newer parent release that
silently dropped either would still import and run.

1. Only the password step of the TELUS sign-in is a verdict on the credentials.
   A refusal at a later step, after the password was accepted, is a failed
   connection (retried) and never "wrong password" (which Home Assistant does
   not retry, and which takes every entity down until someone signs in again).
2. A websocket that connects and is closed at once is retried with a growing
   wait. Unpatched, each successful handshake resets the wait to almost nothing.
"""

from __future__ import annotations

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
