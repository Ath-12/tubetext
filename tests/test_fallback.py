"""Tests for the engine fallback and the IP-block stop."""

from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track, segments
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.models import BatchStopped, Event, Segment, Status, Track
from tubetext.core.pipeline import BatchOptions, Services, process_batch, process_video

ENGLISH_TRACK = make_track("en", "English")
VIDEO_IDS = [f"video{number:06}" for number in range(6)]


def services(*engines: FakeEngine) -> Services:
    return Services(metadata=make_meta, engines=engines, now=lambda: NOW, wait=lambda *_: None)


@pytest.mark.parametrize("kind", [ErrorKind.PO_TOKEN, ErrorKind.EMPTY, ErrorKind.UNKNOWN])
def test_second_engine_takes_over(tmp_path: Path, kind: ErrorKind) -> None:
    second = FakeEngine([ENGLISH_TRACK])
    result = process_video(ID, BatchOptions(tmp_path), services(FakeEngine(error=kind), second))
    assert result.status is Status.SAVED
    assert second.calls == [ID]


def test_second_engine_takes_over_after_a_failed_download(tmp_path: Path) -> None:
    broken = FakeEngine([make_track("en", "English", error=ErrorKind.PO_TOKEN)])
    second = FakeEngine([ENGLISH_TRACK])
    result = process_video(ID, BatchOptions(tmp_path), services(broken, second))
    assert result.status is Status.SAVED


@pytest.mark.parametrize(
    "kind",
    [
        ErrorKind.UNAVAILABLE,
        ErrorKind.PRIVATE,
        ErrorKind.AGE_RESTRICTED,
        ErrorKind.MEMBERS_ONLY,
        ErrorKind.NO_CAPTIONS,
        ErrorKind.LIVE,
        ErrorKind.BLOCKED,
        ErrorKind.NETWORK,
    ],
)
def test_final_errors_do_not_reach_the_second_engine(tmp_path: Path, kind: ErrorKind) -> None:
    second = FakeEngine([ENGLISH_TRACK])
    result = process_video(ID, BatchOptions(tmp_path), services(FakeEngine(error=kind), second))
    assert result.status is Status.FAILED
    assert second.calls == []


def test_both_engines_fail(tmp_path: Path) -> None:
    engines = (FakeEngine(error=ErrorKind.OUTDATED), FakeEngine(error=ErrorKind.NO_CAPTIONS))
    result = process_video(ID, BatchOptions(tmp_path), services(*engines))
    assert result.message == "This video has no captions."


@pytest.mark.parametrize("kind", [ErrorKind.PO_TOKEN, ErrorKind.EMPTY, ErrorKind.UNKNOWN])
def test_a_refusal_is_not_turned_into_no_captions(tmp_path: Path, kind: ErrorKind) -> None:
    """The first engine saw captions, or a refusal that TubeText can't sort."""
    for second in (ErrorKind.NO_CAPTIONS, ErrorKind.UNKNOWN):
        engines = (FakeEngine(error=kind), FakeEngine(error=second))
        assert process_video(ID, BatchOptions(tmp_path), services(*engines)).error is kind
    engines = (FakeEngine(error=kind), FakeEngine(error=ErrorKind.BLOCKED))
    assert process_video(ID, BatchOptions(tmp_path), services(*engines)).error is ErrorKind.BLOCKED


class ScriptedEngine(FakeEngine):
    """An engine that blocks the videos whose position is listed."""

    def __init__(self, blocked: set[int]) -> None:
        super().__init__([ENGLISH_TRACK])
        self.blocked = {VIDEO_IDS[position] for position in blocked}

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        self.error = ErrorKind.BLOCKED if video_id in self.blocked else None
        return super().list_tracks(video_id)


def test_three_blocks_in_a_row_stop_the_batch(tmp_path: Path) -> None:
    engine = ScriptedEngine({1, 2, 3})
    events: list[Event] = []
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), events.append)
    assert engine.calls == VIDEO_IDS[:4]
    assert batch.not_processed == tuple(VIDEO_IDS[4:])
    assert isinstance(events[-1], BatchStopped)
    assert "temporarily blocking" in events[-1].message


def test_blocks_that_are_not_in_a_row_do_not_stop_the_batch(tmp_path: Path) -> None:
    engine = ScriptedEngine({0, 1, 3, 4})
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert len(batch.results) == 6
    assert batch.not_processed == ()


def counting_track(asked: list[str], error: ErrorKind | None) -> Track:
    """A Hindi track that notes every request for a translation."""

    def fetch_english() -> tuple[Segment, ...]:
        asked.append("translation")
        if error is not None:
            raise FetchError(error)
        return segments("Hello")

    return Track("hi", "Hindi", True, lambda: segments("hi"), fetch_english)


def test_refused_translation_is_not_asked_for_again(tmp_path: Path) -> None:
    asked: list[str] = []
    engine = FakeEngine([counting_track(asked, ErrorKind.BLOCKED)])
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert asked == ["translation"]
    assert [result.status for result in batch.results] == [Status.PARTIAL] * 6
    assert batch.not_processed == ()
    assert [result.english_refused for result in batch.results] == [True] + [False] * 5
    assert not any(result.blocked for result in batch.results)
    assert all("refusing translations" in result.message for result in batch.results)
    assert len(list(tmp_path.iterdir())) == 6


def test_next_batch_asks_again(tmp_path: Path) -> None:
    asked: list[str] = []
    engine = FakeEngine([counting_track(asked, ErrorKind.BLOCKED)])
    options = BatchOptions(tmp_path)
    for _ in range(2):
        process_batch(VIDEO_IDS[:2], options, services(engine), lambda _event: None)
    assert len(asked) == 2


def test_human_made_english_is_still_saved_after_a_refusal(tmp_path: Path) -> None:
    class Mixed(FakeEngine):
        def list_tracks(self, video_id: str) -> tuple[Track, ...]:
            hindi = make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED)
            return (hindi,) if video_id == VIDEO_IDS[0] else (hindi, ENGLISH_TRACK)

    batch = process_batch(
        VIDEO_IDS[:2], BatchOptions(tmp_path), services(Mixed()), lambda _event: None
    )
    assert [result.status for result in batch.results] == [Status.PARTIAL, Status.SAVED]
    assert len(batch.results[1].files) == 2


def test_blocked_human_made_english_counts_as_an_ip_block(tmp_path: Path) -> None:
    blocked = make_track("en", "English", error=ErrorKind.BLOCKED)
    engine = FakeEngine([make_track("hi", "Hindi", generated=True), blocked])
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert len(batch.results) == 3
    assert all(result.blocked for result in batch.results)
    assert len(batch.not_processed) == 3


def test_blocked_listing_by_the_second_engine_is_only_a_refusal(tmp_path: Path) -> None:
    engines = (
        FakeEngine([make_track("hi", "Hindi", generated=True)]),
        FakeEngine(error=ErrorKind.BLOCKED),
    )
    result = process_video(ID, BatchOptions(tmp_path), services(*engines))
    assert result.status is Status.PARTIAL
    assert result.english_refused
    assert not result.blocked


def test_block_on_the_last_video_has_nothing_to_stop(tmp_path: Path) -> None:
    engine = ScriptedEngine({3, 4, 5})
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert len(batch.results) == 6


def test_google_refusal_pauses_google_for_the_batch(tmp_path: Path) -> None:
    asked: list[str] = []

    def refuse(_text: tuple[Segment, ...], _language: str) -> tuple[Segment, ...]:
        asked.append("google")
        raise FetchError(ErrorKind.TRANSLATOR, "HTTP 429")

    engine = FakeEngine([make_track("hi", "Hindi", generated=True)])
    services_ = Services(make_meta, (engine,), lambda: NOW, translator=refuse, wait=lambda *_: None)
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services_, lambda _event: None)
    assert asked == ["google"]
    assert [result.status for result in batch.results] == [Status.PARTIAL] * 6
    assert batch.not_processed == ()
    assert all("Google Translate isn't answering" in result.message for result in batch.results)
