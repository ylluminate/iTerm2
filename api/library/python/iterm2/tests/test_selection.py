"""Tests for iterm2.selection."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from iterm2 import api_pb2
from iterm2.connection import Connection
from iterm2.rpc import RPCException
from iterm2.selection import Selection, SelectionMode, SubSelection
from iterm2.util import CoordRange, Point, Range, WindowedCoordRange


class FakeConnection:
    """Minimal fake connection for Selection.async_get_string tests."""

    def __init__(self, responses: list[api_pb2.GetBufferResponse]) -> None:
        self._queue = list(responses)
        self._by_id: dict[int, api_pb2.ServerOriginatedMessage] = {}

    async def async_send_message(
        self, message: api_pb2.ClientOriginatedMessage
    ) -> None:
        response = api_pb2.ServerOriginatedMessage(id=message.id)
        response.get_buffer_response.CopyFrom(self._queue.pop(0))
        self._by_id[message.id] = response

    async def async_dispatch_until_id(
        self, reqid: int
    ) -> api_pb2.ServerOriginatedMessage:
        return self._by_id.pop(reqid)


def _buffer_response(
    status_name: str, lines: list[tuple[str, bool]]
) -> api_pb2.GetBufferResponse:
    resp = api_pb2.GetBufferResponse()
    resp.status = api_pb2.GetBufferResponse.Status.Value(status_name)
    for text, hard_eol in lines:
        line = resp.contents.add()
        line.text = text
        line.continuation = api_pb2.LineContents.Continuation.Value(
            "CONTINUATION_HARD_EOL" if hard_eol else "CONTINUATION_SOFT_EOL"
        )
    return resp


def test_windowed_lines_are_joined_but_end_with_a_newline():
    """Like iTerm2, each line of a windowed selection but the last is connected."""
    windowed = SubSelection(
        WindowedCoordRange(CoordRange(Point(12, 0), Point(15, 2)), Range(10, 10)),
        SelectionMode.CHARACTER,
        False,
    )
    later = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 5), Point(4, 5))),
        SelectionMode.CHARACTER,
        False,
    )
    eols = []

    async def callback(_coord_range, eol):
        eols.append(eol)
        return False

    asyncio.run(Selection([windowed, later]).async_enumerate_ranges(80, callback))

    assert eols == [False, False, True, False]


def test_connected_sub_selection_is_joined_to_the_next():
    """A connected sub-selection gets no newline after it."""
    first = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        True,
    )
    second = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 1), Point(5, 1))),
        SelectionMode.CHARACTER,
        False,
    )
    eols = []

    async def callback(_coord_range, eol):
        eols.append(eol)
        return False

    asyncio.run(Selection([first, second]).async_enumerate_ranges(80, callback))

    assert eols == [False, False]


@pytest.mark.parametrize("connected", [False, True])
def test_sub_selection_proto_preserves_connected(connected: bool):
    """SubSelection.proto serializes the connected flag onto the protobuf."""
    sub = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        connected,
    )
    proto = sub.proto
    assert proto.HasField("connected")
    assert proto.connected is connected


def test_multi_sub_selection_non_ok_with_plausible_contents_raises_rpc_exception():
    """Non-OK GetBufferResponse raises RPCException even when plausible contents are present."""
    first = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        False,
    )
    second = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 2), Point(5, 2))),
        SelectionMode.CHARACTER,
        False,
    )
    conn = FakeConnection(
        [
            _buffer_response("SESSION_NOT_FOUND", [("plausible text", True)]),
        ]
    )

    with pytest.raises(RPCException, match="SESSION_NOT_FOUND"):
        asyncio.run(
            Selection([first, second]).async_get_string(
                cast("Connection", conn), "sess-1", 80
            )
        )


def test_multi_sub_selection_ok_empty_is_distinct_from_error():
    """OK empty buffer responses return empty text instead of raising."""
    first = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        True,
    )
    second = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 2), Point(5, 2))),
        SelectionMode.CHARACTER,
        False,
    )
    conn = FakeConnection(
        [
            _buffer_response("OK", []),
            _buffer_response("OK", []),
        ]
    )

    text = asyncio.run(
        Selection([first, second]).async_get_string(
            cast("Connection", conn), "sess-1", 80
        )
    )
    assert text == ""


def test_multi_sub_selection_second_range_error_raises_rpc_exception():
    """A non-OK response on a later sub-selection range still raises RPCException."""
    first = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        False,
    )
    second = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 2), Point(5, 2))),
        SelectionMode.CHARACTER,
        False,
    )
    conn = FakeConnection(
        [
            _buffer_response("OK", [("hello", False)]),
            _buffer_response("INVALID_LINE_RANGE", [("stale", False)]),
        ]
    )

    with pytest.raises(RPCException, match="INVALID_LINE_RANGE"):
        asyncio.run(
            Selection([first, second]).async_get_string(
                cast("Connection", conn), "sess-1", 80
            )
        )


def test_multi_sub_selection_ok_joins_ranges_with_newline():
    """Positive control: disconnected OK ranges are joined with a newline."""
    first = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 0), Point(5, 0))),
        SelectionMode.CHARACTER,
        False,
    )
    second = SubSelection(
        WindowedCoordRange(CoordRange(Point(0, 2), Point(5, 2))),
        SelectionMode.CHARACTER,
        False,
    )
    conn = FakeConnection(
        [
            _buffer_response("OK", [("hello", False)]),
            _buffer_response("OK", [("world", False)]),
        ]
    )

    text = asyncio.run(
        Selection([first, second]).async_get_string(
            cast("Connection", conn), "sess-1", 80
        )
    )
    assert text == "hello\nworld"
