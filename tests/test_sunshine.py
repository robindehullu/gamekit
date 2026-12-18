"""The Sunshine log reader (gamekit/collectors/sunshine.py): which session was open over a pass's seconds."""
from datetime import datetime
from pathlib import Path

import pytest

from gamekit.collectors import sunshine

FIX = Path(__file__).parent / "fixtures"
TEXT = (FIX / "sunshine.log").read_text()


def t(hms: str) -> float:
    return datetime.strptime(f"2026-12-17 {hms}", "%Y-%m-%d %H:%M:%S").timestamp()


def test_sessions_are_read_with_their_encoder_bitrate_and_end():
    first, second = sunshine.sessions(TEXT)
    assert first.started == pytest.approx(t("19:20:21") + 0.329)
    assert first.ended == pytest.approx(t("19:25:20") + 0.623)
    assert (first.encoder, first.bitrate_kbps) == ("hevc_nvenc", 26988)
    assert second.ended is None and second.encoder == "h264_nvenc" and second.bitrate_kbps == 14000


def test_the_encoder_test_at_startup_is_not_a_session():
    assert len(sunshine.sessions(TEXT)) == 2


def test_during_gives_the_session_open_over_the_whole_window_and_its_send_failures():
    s = sunshine.during(TEXT, t("19:21:00"), t("19:25:00"))
    assert s["encoder"] == "hevc_nvenc" and s["bitrate_kbps"] == 26988
    assert s["send_failures"] == 3
    assert s["seconds_open_before"] == pytest.approx(t("19:21:00") - t("19:20:21") - 0.329, abs=0.05)


def test_during_refuses_a_window_the_stream_did_not_cover():
    with pytest.raises(sunshine.NoSession, match="ended"):
        sunshine.during(TEXT, t("19:24:00"), t("19:26:00"))        # disconnected inside the window
    with pytest.raises(sunshine.NoSession, match="no Sunshine session"):
        sunshine.during(TEXT, t("19:27:00"), t("19:28:00"))        # between sessions
    with pytest.raises(sunshine.NoSession, match="no Sunshine session"):
        sunshine.during(TEXT, t("19:29:00"), t("19:31:00"))        # the session started inside the window


def test_an_open_session_covers_any_window_after_its_start():
    assert sunshine.during(TEXT, t("19:30:00"), t("21:00:00"))["encoder"] == "h264_nvenc"
