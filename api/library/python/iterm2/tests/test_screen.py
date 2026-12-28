"""Tests for iterm2.screen."""

from __future__ import annotations

from iterm2 import api_pb2
from iterm2.screen import LineContents


def _make_line(
    text: str,
    runs: list[tuple[int, int]],
    hard_eol: bool = True,
) -> LineContents:
    proto = api_pb2.LineContents()
    proto.text = text
    for num_code_points, repeats in runs:
        cppc = proto.code_points_per_cell.add()
        cppc.num_code_points = num_code_points
        cppc.repeats = repeats
    proto.continuation = api_pb2.LineContents.Continuation.Value(
        "CONTINUATION_HARD_EOL" if hard_eol else "CONTINUATION_SOFT_EOL"
    )
    return LineContents(proto)


def test_line_contents_string_at_valid_cells_including_multicodepoint():
    """string_at returns exact single- and multi-codepoint cell slices, including the last cell."""
    # Cell 0: "a" (1 cp), Cell 1: "e\u0301" (2 cp), Cell 2: "" (0 cp), Cell 3: "z" (1 cp)
    line = _make_line("ae\u0301z", [(1, 1), (2, 1), (0, 1), (1, 1)])
    assert line.string_at(0) == "a"
    assert line.string_at(1) == "e\u0301"
    assert line.string_at(2) == ""
    assert line.string_at(3) == "z"


def test_line_contents_string_at_out_of_range_returns_empty():
    """Out-of-range positive indices return empty string instead of IndexError."""
    line = _make_line("ab", [(1, 2)])
    assert line.string_at(1) == "b"
    assert line.string_at(2) == ""
    assert line.string_at(100) == ""


def test_line_contents_string_at_empty_line_returns_empty():
    """An empty line with no cell metadata returns empty string for any index."""
    line = _make_line("", [])
    assert line.string_at(0) == ""
    assert line.string_at(1) == ""
    assert line.string_at(-1) == ""


def test_line_contents_string_at_negative_index_returns_empty():
    """Negative indices return empty string instead of wrapping or mixing cell offsets/lengths."""
    # Cell 0: "e\u0301" (2 cp), Cell 1: "x" (1 cp)
    # Without a x < 0 guard, x = -2 indexes __offset_of_cell[-2] (cell 1 offset = 2)
    # with __length_of_cell[-2] (cell 0 length = 2), returning "x" instead of "".
    line = _make_line("e\u0301x", [(2, 1), (1, 1)])
    assert line.string_at(-1) == ""
    assert line.string_at(-2) == ""
    assert line.string_at(-3) == ""
    assert line.string_at(-99) == ""
