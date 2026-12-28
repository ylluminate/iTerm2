"""Tests for iterm2.window."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import iterm2
import iterm2.window


@pytest.mark.parametrize("collapsed", [False, True])
def test_tab_group_collapsed_state_comes_from_the_proto(collapsed):
    window = iterm2.api_pb2.ListSessionsResponse.Window()
    window.window_id = "w"
    tab = window.tabs.add()
    tab.tab_id = "1"
    tab.root.links.add().session.unique_identifier = "s"
    tab.tab_group_id = "group"
    tab.tab_group_collapsed = collapsed
    connection = SimpleNamespace(iterm2_protocol_version=(1, 21))

    group = iterm2.Window.create_from_proto(connection, window).tabs[0].tab_group

    assert group.collapsed is collapsed


def test_async_get_frame_returns_independent_frames_per_window(monkeypatch):
    frames_by_window = {
        "w1": {"origin": {"x": 10, "y": 20}, "size": {"width": 800, "height": 600}},
        "w2": {"origin": {"x": 500, "y": 60}, "size": {"width": 400, "height": 300}},
    }

    async def fake_get_property(_connection, name, window_id):
        assert name == "frame"
        resp = iterm2.api_pb2.ServerOriginatedMessage()
        resp.get_property_response.status = (
            iterm2.api_pb2.GetPropertyResponse.Status.Value("OK")
        )
        resp.get_property_response.json_value = json.dumps(frames_by_window[window_id])
        return resp

    monkeypatch.setattr(iterm2.window, "async_get_property", fake_get_property)
    conn = SimpleNamespace()
    w1 = iterm2.Window(conn, "w1", [], iterm2.api_pb2.Frame(), 0)
    w2 = iterm2.Window(conn, "w2", [], iterm2.api_pb2.Frame(), 1)

    async def run():
        first = await w1.async_get_frame()
        second = await w2.async_get_frame()
        return first, second

    first, second = asyncio.run(run())

    assert first.dict == frames_by_window["w1"]
    assert second.dict == frames_by_window["w2"]
    assert first.origin is not second.origin
    assert first.size is not second.size
