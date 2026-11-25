"""Language choice, proven with track lists YouTube really returned (2026-11-26).

The fixtures hold only language fields: no text, titles, IDs or addresses.
"""

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from youtube_transcript_api import TranscriptList

from tests.conftest import ID, NOW, segments
from tubetext.core.engines import EngineA, EngineB
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.languages import choose_original
from tubetext.core.metadata import get_metadata
from tubetext.core.models import Segment, Status, Track, VideoMeta
from tubetext.core.pipeline import BatchOptions, Services, process_video
from tubetext.core.ytdlp import YtDlpClient

FIXTURES = Path(__file__).parent / "fixtures"

# fixture: (original audio, original track, is it auto-generated, number of auto tracks)
EXPECTED = {
    "hindi_with_english_dub": ("hi", "hi", True, 2),
    "english_with_20_dubs": ("en-US", "en", True, 21),
    "tamil_manual_only": ("ta", "ta", False, 0),
}
ENGINES = ("a", "b")


class FixtureClient(YtDlpClient):
    """A yt-dlp client that answers with a fixture."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.answer = ytdlp_info(name)
        self.read: list[str] = []

    def info(self, video_id: str) -> Any:
        return self.answer

    def read_subtitle(self, url: str) -> bytes:
        self.read.append(url)
        return b'{"events": [{"tStartMs": 0, "segs": [{"utf8": "text"}]}]}'


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def address(query: dict[str, str]) -> str:
    pairs = "&".join(f"{key}={value}" for key, value in query.items())
    return f"https://www.youtube.com/api/timedtext?v={ID}&{pairs}"


def ytdlp_info(name: str) -> dict[str, Any]:
    """Rebuild yt-dlp's answer from a fixture."""
    data = load(name)["ytdlp"]

    def tracks(key: str) -> dict[str, Any]:
        return {
            code: [{"ext": "json3", "name": entry["name"], "url": address(entry["query"])}]
            for code, entry in data[key].items()
        }

    return {
        "id": ID,
        "extractor_key": "Youtube",
        "title": "T",
        "language": data["language"],
        "formats": data["audio_formats"],
        "subtitles": tracks("subtitles"),
        "automatic_captions": tracks("automatic_captions"),
    }


def engine_a_tracks(name: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Track, ...]:
    """Run YouTube's raw track list through the real engine A and its library."""
    player = load(name)["players"][0]
    captions = {
        "captionTracks": [
            {
                "baseUrl": address(track["query"]),
                "name": {"runs": [{"text": track["name"]}]},
                "languageCode": track["languageCode"],
                "kind": track["kind"] or "",
                "isTranslatable": track["isTranslatable"],
            }
            for track in player["caption_tracks"]
        ],
        "translationLanguages": [
            {"languageCode": code, "languageName": {"runs": [{"text": code}]}}
            for code in player["translation_languages"]
        ],
    }
    engine = EngineA(requests.Session())
    transcripts = TranscriptList.build(requests.Session(), ID, captions)
    monkeypatch.setattr(engine._api, "list", lambda _video_id: transcripts)
    return engine.list_tracks(ID)


def engine_tracks(engine: str, name: str, monkeypatch: pytest.MonkeyPatch) -> tuple[Track, ...]:
    if engine == "a":
        return engine_a_tracks(name, monkeypatch)
    return EngineB(FixtureClient(name)).list_tracks(ID)


def metadata(name: str) -> VideoMeta:
    return get_metadata(ID, FixtureClient(name), requests.Session())


@pytest.mark.parametrize("name", EXPECTED)
def test_original_audio(name: str) -> None:
    assert metadata(name).original_audio == EXPECTED[name][0]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", EXPECTED)
def test_original_track(engine: str, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    audio, language, generated, auto_tracks = EXPECTED[name]
    tracks = engine_tracks(engine, name, monkeypatch)
    assert sum(track.is_generated for track in tracks) == auto_tracks
    original = choose_original(tracks, audio)
    assert (original.language, original.is_generated) == (language, generated)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", ["hindi_with_english_dub", "english_with_20_dubs"])
def test_first_track_is_a_dub(engine: str, name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The old rule (first auto track) picked a dub on both videos."""
    tracks = engine_tracks(engine, name, monkeypatch)
    if engine == "a":
        assert tracks[0].language != EXPECTED[name][1]
    with pytest.raises(FetchError) as error:
        choose_original(tracks, None)
    assert error.value.kind is ErrorKind.UNCLEAR_LANGUAGE


@pytest.mark.parametrize("name", ["hindi_with_english_dub", "english_with_20_dubs"])
def test_orig_suffix_does_not_mark_the_original(name: str) -> None:
    marked = [code for code in load(name)["ytdlp"]["automatic_captions"] if code.endswith("-orig")]
    assert len(marked) == EXPECTED[name][3]  # every auto track has it


@pytest.mark.parametrize("engine", ENGINES)
def test_hindi_can_be_translated(engine: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tracks = engine_tracks(engine, "hindi_with_english_dub", monkeypatch)
    assert choose_original(tracks, "hi").fetch_english is not None


def test_engine_b_asks_for_english_from_the_hindi_track() -> None:
    client = FixtureClient("hindi_with_english_dub")
    original = choose_original(EngineB(client).list_tracks(ID), "hi")
    assert original.fetch_english is not None
    original.fetch_english()
    query = parse_qs(urlsplit(client.read[0]).query)
    assert (query["lang"], query["kind"], query["tlang"]) == (["hi"], ["asr"], ["en"])


def test_hindi_video_gives_hindi_and_translated_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole pipeline, with only the caption download replaced."""
    name = "hindi_with_english_dub"

    def with_text(track: Track) -> Track:
        def fetch() -> tuple[Segment, ...]:
            return segments(f"text of {track.language}")

        def fetch_english() -> tuple[Segment, ...]:
            return segments(f"translated from {track.language}")

        return Track(track.language, track.language_name, track.is_generated, fetch, fetch_english)

    tracks = tuple(with_text(track) for track in engine_a_tracks(name, monkeypatch))

    class Engine:
        name = "fixture"

        def list_tracks(self, video_id: str) -> tuple[Track, ...]:
            return tracks

    services = Services(lambda _video_id: metadata(name), (Engine(),), lambda: NOW)
    result = process_video(ID, BatchOptions(tmp_path), services)
    assert result.status is Status.SAVED
    assert [path.name for path in result.files] == [f"T [{ID}].hi.md", f"T [{ID}].en.md"]
    assert "text of hi" in result.files[0].read_text("utf-8")
    assert "translated from hi" in result.files[1].read_text("utf-8")
