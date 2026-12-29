"""Per-viewer video on/off (`set_video` on the data channel) in ``GstMediaServer``.

A viewer that doesn't show the camera asks for no video; the frames going into
its encoder are then dropped, so the robot spends no CPU on that stream. The
GStreamer edges are mocked, as in ``test_media_server_pose``.
"""

from __future__ import annotations

import logging
from threading import Lock
from typing import Any, cast
from unittest.mock import MagicMock

from reachy_mini.media import media_server as ms
from reachy_mini.media.media_server import GstMediaServer


def _make_server() -> GstMediaServer:
    server = cast(GstMediaServer, object.__new__(GstMediaServer))
    server._logger = logging.getLogger("test_video")
    server._video_encoders = {}
    server._video_probes = {}
    server._video_off = set()
    server._video_lock = Lock()
    server._on_data_message = MagicMock()
    server._loop = MagicMock()
    server._bus_sender = MagicMock()
    return server


def test_video_request_is_only_the_set_video_command() -> None:
    assert ms.video_request('{"type": "set_video", "enabled": false}') is False
    assert ms.video_request('{"type": "set_video", "enabled": true}') is True
    assert ms.video_request('{"type": "set_video", "enabled": "no"}') is None
    assert ms.video_request('{"type": "play_sound", "file": "set_video.wav"}') is None
    assert ms.video_request("not json set_video") is None


def test_video_encoders_are_recognised() -> None:
    assert ms.is_video_encoder("v4l2h264enc") and ms.is_video_encoder("x264enc")
    assert ms.is_video_encoder("vp8enc") and not ms.is_video_encoder("opusenc")


def test_set_video_message_is_handled_here_not_passed_on(monkeypatch: Any) -> None:
    server = _make_server()
    applied: list[tuple[str, bool]] = []
    monkeypatch.setattr(server, "_apply_video", lambda peer, on: applied.append((peer, on)))
    server._on_data_channel_message(MagicMock(), '{"type": "set_video", "enabled": false}', "peer1")
    assert applied == [("peer1", False)] and "peer1" in server._video_off
    server._on_data_message.assert_not_called()
    server._on_data_channel_message(MagicMock(), '{"type": "get_version"}', "peer1")
    server._on_data_message.assert_called_once()
    server._on_data_channel_message(MagicMock(), '{"type": "set_video", "enabled": true}', "peer1")
    assert "peer1" not in server._video_off


def test_turning_video_off_drops_frames_and_on_again_removes_that(monkeypatch: Any) -> None:
    server = _make_server()
    pad = MagicMock()
    pad.add_probe.return_value = 7
    monkeypatch.setattr(ms, "_branch_entry_pad", lambda encoder: pad)
    encoder = MagicMock()
    server._video_encoders["peer1"] = encoder
    server._apply_video("peer1", False)
    assert server._video_probes["peer1"] == (pad, 7)
    pad.add_probe.assert_called_once()
    server._apply_video("peer1", True)
    pad.remove_probe.assert_called_once_with(7)
    assert "peer1" not in server._video_probes
    encoder.get_static_pad.return_value.send_event.assert_called_once()  # ask for a fresh picture
