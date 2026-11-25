"""Tests for the engine fallback and the IP-block stop."""

from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core.errors import ErrorKind
from tubetext.core.models import BatchStopped, Event, Status, Track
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
    engines = (FakeEngine(error=ErrorKind.PO_TOKEN), FakeEngine(error=ErrorKind.NO_CAPTIONS))
    result = process_video(ID, BatchOptions(tmp_path), services(*engines))
    assert result.message == "This video has no captions."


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


def test_blocked_translations_count_too(tmp_path: Path) -> None:
    track = make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED)
    engine = FakeEngine([track])
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert [result.status for result in batch.results] == [Status.PARTIAL] * 3
    assert len(batch.not_processed) == 3


def test_block_on_the_last_video_has_nothing_to_stop(tmp_path: Path) -> None:
    engine = ScriptedEngine({3, 4, 5})
    batch = process_batch(VIDEO_IDS, BatchOptions(tmp_path), services(engine), lambda _event: None)
    assert len(batch.results) == 6
