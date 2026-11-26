"""Tests against the real YouTube. Every test here is marked network.

Run them only when asked, once, never in a loop:  pytest -m network -x
They use the links in test_links.local.txt (gitignored), and are skipped if
that file is missing. Each test makes only a few requests.
"""

import json
from pathlib import Path

import pytest

from tubetext.core.config import Settings
from tubetext.core.engines import EngineA
from tubetext.core.metadata import get_metadata
from tubetext.core.models import Status
from tubetext.core.network import YouTubeSession
from tubetext.core.pipeline import BatchOptions, default_services, process_video
from tubetext.core.urls import parse_video_id
from tubetext.core.ytdlp import YtDlpClient

pytestmark = pytest.mark.network
LINKS = Path(__file__).parent.parent / "test_links.local.txt"


def _link(label: str) -> str:
    """Return the video ID listed under ``# label`` in the links file."""
    if not LINKS.exists():
        pytest.skip("test_links.local.txt is missing")
    lines = LINKS.read_text("utf-8").splitlines()
    for number, line in enumerate(lines):
        if line.strip() == f"# {label}" and number + 1 < len(lines):
            return parse_video_id(lines[number + 1])
    pytest.skip(f"no {label} link in test_links.local.txt")


def test_engine_a_lists_the_hindi_tracks() -> None:
    session = YouTubeSession()
    tracks = EngineA(session).list_tracks(_link("hindi"))
    assert tracks
    assert any(track.language.split("-")[0] == "hi" for track in tracks)


def test_details_of_the_hindi_video() -> None:
    video_id = _link("hindi")
    meta = get_metadata(video_id, YtDlpClient(), YouTubeSession())
    assert meta.title and meta.title != video_id
    assert meta.channel
    assert meta.duration and meta.duration > 0


def test_whole_pipeline_on_the_short(tmp_path: Path) -> None:
    services = default_services(Settings())
    try:
        result = process_video(_link("short"), BatchOptions(tmp_path), services)
    finally:
        services.close()
    assert result.status in {Status.SAVED, Status.PARTIAL}, result.message
    text = result.files[0].read_text("utf-8")
    lines = text.split("\n")
    header = lines[1 : lines.index("---", 1)]
    values = {line.split(": ", 1)[0]: json.loads(line.split(": ", 1)[1]) for line in header}
    assert values["video_id"] == _link("short")
    assert values["video_url"] == f"https://www.youtube.com/watch?v={_link('short')}"
    assert "## Transcript" in text
    assert text.count("](https://www.youtube.com/watch?v=") >= 1
