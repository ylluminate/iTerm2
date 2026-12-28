"""Tests for iterm2.transaction."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from iterm2 import api_pb2, rpc, transaction
from iterm2.connection import Connection
from iterm2.transaction import Transaction


class FakeConnection:
    """Minimal fake connection for Transaction and RPC calls."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.sent: list[api_pb2.ClientOriginatedMessage] = []
        self._responses: dict[int, api_pb2.ServerOriginatedMessage] = {}

    async def async_send_message(
        self, message: api_pb2.ClientOriginatedMessage
    ) -> None:
        self.sent.append(message)
        result = self._handler(message)
        if asyncio.iscoroutine(result):
            result = await result
        self._responses[message.id] = result

    async def async_dispatch_until_id(
        self, reqid: int
    ) -> api_pb2.ServerOriginatedMessage:
        return self._responses.pop(reqid)


def _ok_transaction_response(reqid: int) -> api_pb2.ServerOriginatedMessage:
    response = api_pb2.ServerOriginatedMessage(id=reqid)
    response.transaction_response.status = api_pb2.TransactionResponse.Status.Value(
        "OK"
    )
    return response


@pytest.fixture(autouse=True)
def _reset_current_transaction():
    previous = transaction.gCURRENT_TRANSACTION
    transaction.gCURRENT_TRANSACTION = None
    try:
        yield
    finally:
        transaction.gCURRENT_TRANSACTION = previous


def test_transaction_normal_lifecycle_and_inflight_current():
    """Transaction sets current before start RPC completes and clears on exit."""
    seen_current_during_start: list[Transaction | None] = []
    seen_current_during_end: list[Transaction | None] = []

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.transaction_request.begin:
            seen_current_during_start.append(Transaction.current())
        else:
            seen_current_during_end.append(Transaction.current())
        return _ok_transaction_response(msg.id)

    conn = FakeConnection(handler)
    txn = Transaction(cast("Connection", conn))

    async def run() -> None:
        assert Transaction.current() is None
        async with txn:
            assert Transaction.current() is txn
        assert Transaction.current() is None

    asyncio.run(run())
    assert seen_current_during_start == [txn]
    assert seen_current_during_end == [txn]
    assert [m.transaction_request.begin for m in conn.sent] == [True, False]


@pytest.mark.parametrize(
    "exc",
    [
        rpc.RPCException("start failed"),
        RuntimeError("Not connected"),
    ],
)
def test_start_failure_clears_current_transaction(exc: BaseException):
    """Failing async_start_transaction clears Transaction.current() without sending end."""

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.WhichOneof("submessage") == "transaction_request":
            raise exc
        response = api_pb2.ServerOriginatedMessage(id=msg.id)
        response.tmux_response.list_connections.SetInParent()
        return response

    conn = FakeConnection(handler)

    async def run() -> None:
        with pytest.raises(type(exc)):
            async with Transaction(cast("Connection", conn)):
                raise AssertionError("body should not run")
        assert Transaction.current() is None
        # Subsequent non-transaction RPC must pass _assert_not_in_transaction().
        await rpc.async_rpc_list_tmux_connections(cast("Connection", conn))

    asyncio.run(run())
    tx_begins = [
        m.transaction_request.begin
        for m in conn.sent
        if m.WhichOneof("submessage") == "transaction_request"
    ]
    assert tx_begins == [True]


@pytest.mark.parametrize(
    "exc",
    [
        rpc.RPCException("end failed"),
        RuntimeError("Not connected"),
    ],
)
def test_end_failure_clears_current_transaction(exc: BaseException):
    """Failing async_end_transaction must still clear Transaction.current()."""

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.WhichOneof("submessage") == "transaction_request":
            if msg.transaction_request.begin:
                return _ok_transaction_response(msg.id)
            raise exc
        response = api_pb2.ServerOriginatedMessage(id=msg.id)
        response.tmux_response.list_connections.SetInParent()
        return response

    conn = FakeConnection(handler)

    async def run() -> None:
        with pytest.raises(type(exc)):
            async with Transaction(cast("Connection", conn)):
                assert Transaction.current() is not None
        assert Transaction.current() is None
        # Subsequent non-transaction RPC must pass _assert_not_in_transaction().
        await rpc.async_rpc_list_tmux_connections(cast("Connection", conn))

    asyncio.run(run())


def test_nested_transaction_failure_preserves_outer_current():
    """A failed or cancelled inner Transaction must not clear or end an active outer transaction."""
    calls = 0

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise rpc.RPCException("inner start failed")
        if calls == 3:
            raise asyncio.CancelledError()
        if calls == 5:
            raise rpc.RPCException("inner end failed")
        return _ok_transaction_response(msg.id)

    conn = FakeConnection(handler)
    outer = Transaction(cast("Connection", conn))
    inner_end_fail = Transaction(cast("Connection", conn))

    async def run() -> None:
        async with outer:
            assert Transaction.current() is outer
            # Same-instance failed inner start must preserve outer.
            with pytest.raises(rpc.RPCException, match="inner start failed"):
                async with outer:
                    raise AssertionError("inner body should not run")
            assert Transaction.current() is outer

            # Cancelled nested inner start must neither end nor clear outer.
            with pytest.raises(asyncio.CancelledError):
                async with Transaction(cast("Connection", conn)):
                    raise AssertionError("inner body should not run")
            assert Transaction.current() is outer

            with pytest.raises(rpc.RPCException, match="inner end failed"):
                async with inner_end_fail:
                    assert Transaction.current() is outer
            assert Transaction.current() is outer
        assert Transaction.current() is None

    asyncio.run(run())
    # Calls: outer begin, inner1 begin(fail), inner2 begin(cancel, no end), inner3 begin, inner3 end(fail), outer end.
    assert [m.transaction_request.begin for m in conn.sent] == [
        True,
        True,
        True,
        True,
        False,
        False,
    ]


def test_body_and_end_failure_still_clears_current_transaction():
    """Body failure followed by async_end_transaction failure must clear Transaction.current()."""

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.transaction_request.begin:
            return _ok_transaction_response(msg.id)
        raise rpc.RPCException("end after body failure")

    conn = FakeConnection(handler)

    async def run() -> None:
        with pytest.raises(rpc.RPCException, match="end after body failure"):
            async with Transaction(cast("Connection", conn)):
                assert Transaction.current() is not None
                raise ValueError("body boom")
        assert Transaction.current() is None

    asyncio.run(run())


def test_deterministic_task_cancellation_while_start_rpc_suspended():
    """Cancelling a task suspended in async_start_transaction ends any server transaction before clearing state."""
    entered_start = asyncio.Event()
    allow_start = asyncio.Event()
    seen_current_during_cleanup_end: list[Transaction | None] = []

    async def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.WhichOneof("submessage") == "transaction_request":
            if msg.transaction_request.begin and not allow_start.is_set():
                entered_start.set()
                await allow_start.wait()
            elif not msg.transaction_request.begin and not allow_start.is_set():
                seen_current_during_cleanup_end.append(Transaction.current())
        if msg.WhichOneof("submessage") == "tmux_request":
            response = api_pb2.ServerOriginatedMessage(id=msg.id)
            response.tmux_response.list_connections.SetInParent()
            return response
        return _ok_transaction_response(msg.id)

    conn = FakeConnection(handler)
    first = Transaction(cast("Connection", conn))
    second = Transaction(cast("Connection", conn))

    async def enter_first() -> None:
        async with first:
            raise AssertionError("body should not run after cancellation")

    async def run() -> None:
        task = asyncio.create_task(enter_first())
        await entered_start.wait()
        # Current transaction is set before the first await completes.
        assert Transaction.current() is first

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Guard stayed armed while cleanup begin=False ran, then cleared before returning.
        assert seen_current_during_cleanup_end == [first]
        assert Transaction.current() is None
        await rpc.async_rpc_list_tmux_connections(cast("Connection", conn))

        # A subsequent Transaction entry works end-to-end.
        allow_start.set()
        async with second:
            assert Transaction.current() is second
        assert Transaction.current() is None

    asyncio.run(run())
    tx_begins = [
        m.transaction_request.begin
        for m in conn.sent
        if m.WhichOneof("submessage") == "transaction_request"
    ]
    assert tx_begins == [True, False, True, False]


def test_body_cancellation_ends_transaction_and_clears_current():
    """Cancelling a task inside the transaction body still runs __aexit__, ends the transaction, and clears state."""
    entered_body = asyncio.Event()

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.WhichOneof("submessage") == "tmux_request":
            response = api_pb2.ServerOriginatedMessage(id=msg.id)
            response.tmux_response.list_connections.SetInParent()
            return response
        return _ok_transaction_response(msg.id)

    conn = FakeConnection(handler)
    txn = Transaction(cast("Connection", conn))

    async def run_body() -> None:
        async with txn:
            entered_body.set()
            await asyncio.Event().wait()

    async def run() -> None:
        task = asyncio.create_task(run_body())
        await entered_body.wait()
        assert Transaction.current() is txn

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert Transaction.current() is None
        await rpc.async_rpc_list_tmux_connections(cast("Connection", conn))

    asyncio.run(run())
    tx_begins = [
        m.transaction_request.begin
        for m in conn.sent
        if m.WhichOneof("submessage") == "transaction_request"
    ]
    assert tx_begins == [True, False]


def test_start_cancellation_still_clears_when_cleanup_end_raises_transport_error():
    """If the connection drops during cancelled-start cleanup, Transaction.current() still clears."""

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        if msg.transaction_request.begin:
            raise asyncio.CancelledError()
        raise RuntimeError("Connection closed")

    conn = FakeConnection(handler)

    async def run() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with Transaction(cast("Connection", conn)):
                raise AssertionError("body should not run")
        assert Transaction.current() is None

    asyncio.run(run())
    assert [m.transaction_request.begin for m in conn.sent] == [True, False]


def test_start_and_end_cancellation_during_end_rpc_keeps_guard_armed():
    """If async_end_transaction itself is cancelled, server state is unknown so the guard stays armed."""

    def handler(
        msg: api_pb2.ClientOriginatedMessage,
    ) -> api_pb2.ServerOriginatedMessage:
        raise asyncio.CancelledError()

    conn = FakeConnection(handler)
    txn_start_double_cancel = Transaction(cast("Connection", conn))

    async def run_start_double_cancel() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with txn_start_double_cancel:
                raise AssertionError("body should not run")
        assert Transaction.current() is txn_start_double_cancel

    asyncio.run(run_start_double_cancel())
    assert [m.transaction_request.begin for m in conn.sent] == [True, False]

    # Reset and verify CancelledError during __aexit__'s async_end_transaction also keeps guard armed.
    transaction.gCURRENT_TRANSACTION = None
    conn2 = FakeConnection(
        lambda msg: (
            _ok_transaction_response(msg.id)
            if msg.transaction_request.begin
            else (_ for _ in ()).throw(asyncio.CancelledError())
        )
    )
    txn_end_cancel = Transaction(cast("Connection", conn2))

    async def run_end_cancel() -> None:
        with pytest.raises(asyncio.CancelledError):
            async with txn_end_cancel:
                assert Transaction.current() is txn_end_cancel
        assert Transaction.current() is txn_end_cancel

    asyncio.run(run_end_cancel())
    assert [m.transaction_request.begin for m in conn2.sent] == [True, False]
