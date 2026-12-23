"""Tests for pipeline."""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track
from tubetext.core.config import Settings
from tubetext.core.errors import ErrorKind
from tubetext.core.models import (
    Event,
    Segment,
    Status,
    Track,
    VideoFinished,
    VideoJob,
    VideoStarted,
)
from tubetext.core.pipeline import (
    BatchOptions,
    Services,
    default_services,
    process_batch,
    process_video,
)

ENGLISH_TRACK = make_track("en", "English")


def services(*engines: FakeEngine) -> Services:
    return Services(metadata=make_meta, engines=engines, now=lambda: NOW)


def names(paths: Sequence[Path]) -> list[str]:
    return [path.name for path in paths]


def test_one_english_video(tmp_path: Path) -> None:
    events: list[Event] = []
    batch = process_batch(
        [ID], BatchOptions(tmp_path), services(FakeEngine([ENGLISH_TRACK])), events.append
    )
    (result,) = batch.results
    assert result.status is Status.SAVED
    assert names(result.files) == [f"How Transformers Work [{ID}].en.md"]
    assert "en text" in result.files[0].read_text("utf-8")
    assert events == [VideoStarted(1, 1, ID), VideoFinished(1, 1, result)]


def test_text_format(tmp_path: Path) -> None:
    options = BatchOptions(tmp_path, "txt", timestamps=False)
    result = process_video(ID, options, services(FakeEngine([ENGLISH_TRACK])))
    assert names(result.files) == [f"How Transformers Work [{ID}].en.txt"]
    assert "[00:00]" not in result.files[0].read_text("utf-8-sig")


def test_live_video_is_not_fetched(tmp_path: Path) -> None:
    engine = FakeEngine([ENGLISH_TRACK])
    live = replace(
        services(engine), metadata=lambda video_id: replace(make_meta(video_id), is_live=True)
    )
    result = process_video(ID, BatchOptions(tmp_path), live)
    assert result.status is Status.FAILED
    assert "live" in result.message
    assert engine.calls == []


@pytest.mark.parametrize("kind", list(ErrorKind))
def test_every_error_becomes_a_result(tmp_path: Path, kind: ErrorKind) -> None:
    result = process_video(ID, BatchOptions(tmp_path), services(FakeEngine(error=kind)))
    assert result.status is Status.FAILED
    assert result.blocked is (kind is ErrorKind.BLOCKED)
    assert result.message
    assert list(tmp_path.iterdir()) == []


def test_unusable_folder(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    result = process_video(ID, BatchOptions(blocker), services(FakeEngine([ENGLISH_TRACK])))
    assert result.status is Status.FAILED
    assert "folder can't be used" in result.message


def test_crash_becomes_a_plain_message(tmp_path: Path) -> None:
    def broken(_video_id: str) -> None:
        raise RuntimeError("secret detail")

    broken_services = replace(services(), metadata=broken)  # type: ignore[arg-type]
    result = process_video(ID, BatchOptions(tmp_path), broken_services)
    assert result.status is Status.FAILED
    assert "secret" not in result.message


def test_default_services_can_be_built_and_closed() -> None:
    real = default_services(Settings())
    assert real.translator is not None  # Google is on by default (D54)
    assert default_services(Settings(use_google_translate=False)).translator is None
    assert real.engines[0].name == "youtube-transcript-api"
    assert real.now().tzinfo is not None
    real.close()


def test_each_job_can_have_its_own_folder(tmp_path: Path) -> None:
    other = tmp_path / "playlist"
    jobs = ["video000001", VideoJob("video000002", other), VideoJob("video000003")]
    batch = process_batch(
        jobs,
        BatchOptions(tmp_path, delay_seconds=(0, 0)),
        services(FakeEngine([ENGLISH_TRACK])),
        lambda _event: None,
    )
    assert [result.files[0].parent for result in batch.results] == [tmp_path, other, tmp_path]
    assert [result.video_id for result in batch.results] == [
        "video000001",
        "video000002",
        "video000003",
    ]


def test_clean_style_translates_every_line_once(tmp_path: Path) -> None:
    """Rolling captions would otherwise be sent to Google, and saved, twice."""
    words = [f"w{n}" for n in range(24)]
    lines = tuple(Segment(n, " ".join(words[n * 2 : n * 2 + 4])) for n in range(11))
    track = Track("hi", "Hindi", True, lambda: lines)
    sent: list[str] = []

    def google(segments: Sequence[Segment], _language: str) -> tuple[Segment, ...]:
        sent.extend(segment.text for segment in segments)
        return (Segment(0, "English"),)

    fakes = replace(services(FakeEngine([track])), translator=google)
    result = process_video(ID, BatchOptions(tmp_path, style="clean"), fakes)
    assert result.status is Status.SAVED
    assert " ".join(sent).split() == words
