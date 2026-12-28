"""Tests for iterm2.connection."""

import asyncio
import os
from contextlib import asynccontextmanager

import pytest
import websockets.exceptions
from websockets.datastructures import Headers
from websockets.legacy.exceptions import InvalidStatusCode

import iterm2.connection
from iterm2.connection import Connection


def test_create_reauthenticates_after_a_401(monkeypatch):
    """A stale cookie gets a 401 from the legacy client, which forces a fresh one."""
    attempts = []
    authentications = []

    async def connect():
        attempts.append(len(attempts))
        if len(attempts) == 1:
            raise InvalidStatusCode(401, Headers())
        return "websocket"

    async def dispatch_forever(self, connection, loop):
        pass

    monkeypatch.setattr(Connection, "_get_connect_coro", lambda self: connect())
    monkeypatch.setattr(Connection, "_async_dispatch_forever", dispatch_forever)
    monkeypatch.setattr(Connection, "_remove_auth", lambda self: None)

    def authenticate(self, force):
        authentications.append(force)
        return force

    monkeypatch.setattr(Connection, "authenticate", authenticate)

    connection = asyncio.run(Connection.async_create())

    assert connection.websocket == "websocket"
    assert len(attempts) == 2
    assert authentications == [False, True]


def _make_connect_cm(outcomes, seen_auth):
    @asynccontextmanager
    async def connect_cm():
        seen_auth.append(
            (os.environ.get("ITERM2_COOKIE"), os.environ.get("ITERM2_KEY"))
        )
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        yield outcome

    return connect_cm


def test_connect_reauthenticates_once_after_401_without_discarding_fresh_cookie(
    monkeypatch,
):
    """A 401 on a stale cookie must fetch one fresh cookie and actually send it."""
    monkeypatch.setenv("ITERM2_COOKIE", "stale-cookie")
    monkeypatch.setenv("ITERM2_KEY", "stale-key")

    auth_calls = []
    fresh_counter = 0

    def fake_auth_authenticate():
        nonlocal fresh_counter
        if os.environ.get("ITERM2_COOKIE"):
            return False
        fresh_counter += 1
        os.environ["ITERM2_COOKIE"] = f"fresh-cookie-{fresh_counter}"
        os.environ["ITERM2_KEY"] = f"fresh-key-{fresh_counter}"
        return True

    orig_authenticate = Connection.authenticate

    def spy_authenticate(self, force):
        auth_calls.append(force)
        return orig_authenticate(self, force)

    seen_auth = []
    outcomes = [InvalidStatusCode(401, Headers()), "ws-ok"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(Connection, "authenticate", spy_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        assert conn.websocket == "ws-ok"
        return "done"

    result = asyncio.run(Connection().async_connect(coro, retry=False))

    assert result == "done"
    assert auth_calls == [False, True]
    assert fresh_counter == 1
    assert seen_auth == [
        ("stale-cookie", "stale-key"),
        ("fresh-cookie-1", "fresh-key-1"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_raises_after_401_on_fresh_cookie_without_extra_reauth(monkeypatch):
    """With retry=False, a 401 after the single forced refresh must give up."""
    monkeypatch.setenv("ITERM2_COOKIE", "stale-cookie")
    monkeypatch.setenv("ITERM2_KEY", "stale-key")

    auth_calls = []
    fresh_counter = 0

    def fake_auth_authenticate():
        nonlocal fresh_counter
        if os.environ.get("ITERM2_COOKIE"):
            return False
        fresh_counter += 1
        os.environ["ITERM2_COOKIE"] = f"fresh-cookie-{fresh_counter}"
        os.environ["ITERM2_KEY"] = f"fresh-key-{fresh_counter}"
        return True

    orig_authenticate = Connection.authenticate

    def spy_authenticate(self, force):
        auth_calls.append(force)
        return orig_authenticate(self, force)

    seen_auth = []
    outcomes = [
        InvalidStatusCode(401, Headers()),
        InvalidStatusCode(401, Headers()),
        "ws-should-not-be-reached",
    ]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(Connection, "authenticate", spy_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "unreachable"

    with pytest.raises(InvalidStatusCode) as exc_info:
        asyncio.run(Connection().async_connect(coro, retry=False))

    assert exc_info.value.status_code == 401
    assert auth_calls == [False, True]
    assert fresh_counter == 1
    assert seen_auth == [
        ("stale-cookie", "stale-key"),
        ("fresh-cookie-1", "fresh-key-1"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_retry_on_401_with_stale_cookie_uses_fresh_cookie_once(monkeypatch):
    """With retry=True, a fresh cookie fetched after 401 must not be discarded before retry."""
    monkeypatch.setenv("ITERM2_COOKIE", "stale-cookie")
    monkeypatch.setenv("ITERM2_KEY", "stale-key")

    auth_calls = []
    sleeps = []
    fresh_counter = 0

    def fake_auth_authenticate():
        nonlocal fresh_counter
        if os.environ.get("ITERM2_COOKIE"):
            return False
        fresh_counter += 1
        os.environ["ITERM2_COOKIE"] = f"fresh-cookie-{fresh_counter}"
        os.environ["ITERM2_KEY"] = f"fresh-key-{fresh_counter}"
        return True

    orig_authenticate = Connection.authenticate

    def spy_authenticate(self, force):
        auth_calls.append(force)
        return orig_authenticate(self, force)

    async def fake_sleep(delay):
        sleeps.append(delay)

    seen_auth = []
    outcomes = [InvalidStatusCode(401, Headers()), "ws-ok"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(iterm2.connection, "sleep", fake_sleep)
    monkeypatch.setattr(Connection, "authenticate", spy_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "ok"

    assert asyncio.run(Connection().async_connect(coro, retry=True)) == "ok"
    assert sleeps == [0.5]
    assert auth_calls == [False, True]
    assert fresh_counter == 1
    assert seen_auth == [
        ("stale-cookie", "stale-key"),
        ("fresh-cookie-1", "fresh-key-1"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_retry_on_401_after_fresh_cookie_sleeps_and_reauthenticates(
    monkeypatch,
):
    """With retry=True, a 401 on an already-fresh cookie must still sleep and refresh."""
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.delenv("ITERM2_KEY", raising=False)

    auth_calls = []
    sleeps = []
    fresh_counter = 0

    def fake_auth_authenticate():
        nonlocal fresh_counter
        if os.environ.get("ITERM2_COOKIE"):
            return False
        fresh_counter += 1
        os.environ["ITERM2_COOKIE"] = f"fresh-cookie-{fresh_counter}"
        os.environ["ITERM2_KEY"] = f"fresh-key-{fresh_counter}"
        return True

    orig_authenticate = Connection.authenticate

    def spy_authenticate(self, force):
        auth_calls.append(force)
        return orig_authenticate(self, force)

    async def fake_sleep(delay):
        sleeps.append(delay)

    seen_auth = []
    outcomes = [InvalidStatusCode(401, Headers()), "ws-ok"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(iterm2.connection, "sleep", fake_sleep)
    monkeypatch.setattr(Connection, "authenticate", spy_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "ok"

    assert asyncio.run(Connection().async_connect(coro, retry=True)) == "ok"
    assert sleeps == [0.5]
    assert auth_calls == [False, True]
    assert fresh_counter == 2
    assert seen_auth == [
        ("fresh-cookie-1", "fresh-key-1"),
        ("fresh-cookie-2", "fresh-key-2"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_retry_on_connection_refused_authenticates_after_startup(monkeypatch):
    """With retry=True, recovering from ConnectionRefusedError acquires auth when missing."""
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.delenv("ITERM2_KEY", raising=False)

    auth_attempts = 0
    sleeps = []

    def fake_auth_authenticate():
        nonlocal auth_attempts
        auth_attempts += 1
        if auth_attempts == 1:
            raise iterm2.connection.AuthenticationException("iTerm2 not running")
        os.environ["ITERM2_COOKIE"] = "startup-cookie"
        os.environ["ITERM2_KEY"] = "startup-key"
        return True

    async def fake_sleep(delay):
        sleeps.append(delay)

    seen_auth = []
    outcomes = [ConnectionRefusedError("not up yet"), "ws-ok"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(iterm2.connection, "sleep", fake_sleep)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "started"

    assert asyncio.run(Connection().async_connect(coro, retry=True)) == "started"
    assert sleeps == [0.5]
    assert seen_auth == [
        (None, None),
        ("startup-cookie", "startup-key"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_raises_immediately_on_401_with_initial_fresh_cookie(monkeypatch):
    """With retry=False, a 401 on an initially fresh cookie gives up without retrying."""
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.delenv("ITERM2_KEY", raising=False)

    auth_calls = []

    def fake_auth_authenticate():
        os.environ["ITERM2_COOKIE"] = "fresh-cookie-1"
        os.environ["ITERM2_KEY"] = "fresh-key-1"
        return True

    orig_authenticate = Connection.authenticate

    def spy_authenticate(self, force):
        auth_calls.append(force)
        return orig_authenticate(self, force)

    seen_auth = []
    outcomes = [InvalidStatusCode(401, Headers()), "ws-should-not-be-reached"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(Connection, "authenticate", spy_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "unreachable"

    with pytest.raises(InvalidStatusCode) as exc_info:
        asyncio.run(Connection().async_connect(coro, retry=False))

    assert exc_info.value.status_code == 401
    assert auth_calls == [False]
    assert seen_auth == [("fresh-cookie-1", "fresh-key-1")]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_cleans_up_auth_on_connection_refused_without_retry(monkeypatch):
    """Failing with ConnectionRefusedError and retry=False still clears auth env vars."""
    monkeypatch.setenv("ITERM2_COOKIE", "stale-cookie")
    monkeypatch.setenv("ITERM2_KEY", "stale-key")

    seen_auth = []
    outcomes = [ConnectionRefusedError("refused")]
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        return "unreachable"

    with pytest.raises(ConnectionRefusedError):
        asyncio.run(Connection().async_connect(coro, retry=False))

    assert seen_auth == [("stale-cookie", "stale-key")]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ


def test_connect_reauthenticates_after_invalid_message(monkeypatch):
    """InvalidMessage may occur after iTerm2 consumed the single-use cookie; retry must refresh it."""
    monkeypatch.delenv("ITERM2_COOKIE", raising=False)
    monkeypatch.delenv("ITERM2_KEY", raising=False)

    fresh_counter = 0

    def fake_auth_authenticate():
        nonlocal fresh_counter
        if os.environ.get("ITERM2_COOKIE"):
            return False
        fresh_counter += 1
        os.environ["ITERM2_COOKIE"] = f"fresh-cookie-{fresh_counter}"
        os.environ["ITERM2_KEY"] = f"fresh-key-{fresh_counter}"
        return True

    seen_auth = []
    outcomes = [websockets.exceptions.InvalidMessage("truncated handshake"), "ws-ok"]
    monkeypatch.setattr(iterm2.connection, "_auth_authenticate", fake_auth_authenticate)
    monkeypatch.setattr(
        Connection,
        "_get_connect_coro",
        lambda self: _make_connect_cm(outcomes, seen_auth)(),
    )

    async def coro(conn):
        assert conn.websocket == "ws-ok"
        return "done"

    result = asyncio.run(Connection().async_connect(coro, retry=False))

    assert result == "done"
    assert fresh_counter == 2
    assert seen_auth == [
        ("fresh-cookie-1", "fresh-key-1"),
        ("fresh-cookie-2", "fresh-key-2"),
    ]
    assert "ITERM2_COOKIE" not in os.environ
    assert "ITERM2_KEY" not in os.environ
