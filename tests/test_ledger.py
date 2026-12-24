"""Tests for the count of requests that limits programs."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tubetext.core.ledger import AFTER_BLOCK, FILE_NAME, Ledger

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def filled(folder: Path, count: int, since: datetime = NOW, step: timedelta = MINUTE) -> Ledger:
    ledger = Ledger(folder)
    for number in range(count):
        ledger.add_video(since + number * step)
    return ledger


def test_the_limit_of_an_hour_survives_a_restart(tmp_path: Path) -> None:
    filled(tmp_path, 50, step=timedelta(seconds=1))
    now = NOW + 10 * MINUTE
    ledger = Ledger(tmp_path)
    assert ledger.videos_left(now) == 0
    assert ledger.videos_at(1, now) == NOW + timedelta(hours=1)
    assert ledger.videos_at(10, now) == NOW + timedelta(hours=1, seconds=9)
    assert ledger.videos_at(500, now) == NOW + timedelta(hours=1, seconds=49)
    assert ledger.videos_left(NOW + timedelta(hours=1, seconds=9)) == 10


def test_the_limit_of_a_day(tmp_path: Path) -> None:
    ledger = filled(tmp_path, 150, step=5 * MINUTE)  # 12 in an hour
    now = NOW + 150 * 5 * MINUTE
    assert ledger.videos_left(now) == 0
    assert ledger.videos_at(1, now) == NOW + timedelta(days=1)
    assert ledger.videos_left(NOW + timedelta(days=1)) == 1


def test_enough_room(tmp_path: Path) -> None:
    ledger = filled(tmp_path, 3)
    assert ledger.videos_left(NOW + 5 * MINUTE) == 47
    assert ledger.videos_at(47, NOW + 5 * MINUTE) == NOW + 5 * MINUTE
    assert ledger.playlists_left(NOW) == 40
    ledger.add_playlist(NOW)
    assert Ledger(tmp_path).playlists_left(NOW) == 39
    assert ledger.playlists_at(40, NOW) == NOW + timedelta(hours=1)


def test_after_a_block(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path)
    assert ledger.blocked_until(NOW) is None
    ledger.add_video(NOW, blocked=True)
    assert Ledger(tmp_path).blocked_until(NOW + MINUTE) == NOW + AFTER_BLOCK
    assert ledger.blocked_until(NOW + AFTER_BLOCK) is None
    assert ledger.blocked_until(NOW - MINUTE) is None  # the clock was wrong
    ledger.add_playlist(NOW + 2 * AFTER_BLOCK, blocked=True)
    assert ledger.blocked_until(NOW + 2 * AFTER_BLOCK) == NOW + 3 * AFTER_BLOCK


def test_a_wrong_clock_does_not_lock_for_ever(tmp_path: Path) -> None:
    ledger = filled(tmp_path, 60, since=NOW + timedelta(days=4000))
    assert ledger.videos_left(NOW) == 50


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        '{"videos": 3, "playlists": []}',
        '{"videos": ["x"], "playlists": []}',
        "\0",
        "[" * 100_000,
    ],
)
def test_a_damaged_file(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE_NAME).write_text(text, "utf-8")
    damaged = NOW.timestamp() - 600
    os.utime(tmp_path / FILE_NAME, (damaged, damaged))
    ledger = Ledger(tmp_path)
    assert ledger.videos_left(NOW) == 0  # nobody knows how many there were
    ledger.add_video(NOW)
    again = Ledger(tmp_path)
    assert again.videos_left(NOW) == 0
    assert again.videos_left(NOW + 51 * MINUTE) == 49


def test_only_a_day_is_kept(tmp_path: Path) -> None:
    filled(tmp_path, 5)
    ledger = Ledger(tmp_path)
    ledger.add_video(NOW + timedelta(days=2))
    assert (tmp_path / FILE_NAME).read_text("utf-8").count("2026-") == 1


def test_a_file_that_is_held_is_not_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Ledger(tmp_path).add_video(NOW, blocked=True)

    def held(_path: Path) -> str:
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr("tubetext.core.ledger.read_patiently", held)
        ledger = Ledger(tmp_path)
        assert not ledger.is_known
        ledger.add_video(NOW)  # not written now
    ledger.add_video(NOW)
    again = Ledger(tmp_path)
    assert again.videos_left(NOW) == 50 - 3
    assert again.blocked_until(NOW) is not None


def test_a_shorter_pause_and_a_block_found_without_a_video(tmp_path: Path) -> None:
    Ledger(tmp_path).add_block(NOW)
    ledger = Ledger(tmp_path)
    half = timedelta(minutes=30)
    assert ledger.blocked_until(NOW + MINUTE, half) == NOW + half
    assert ledger.blocked_until(NOW + half, half) is None
    assert ledger.videos_left(NOW) == 50


def test_what_is_left_of_a_pause(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path)
    assert ledger.seconds_to_wait(3, NOW) == 0
    ledger.add_video(NOW)
    ledger.add_playlist(NOW + timedelta(milliseconds=1500))
    again = Ledger(tmp_path)
    assert again.seconds_to_wait(3, NOW + timedelta(seconds=2)) == pytest.approx(2.5)
    assert again.seconds_to_wait(3, NOW + timedelta(seconds=5)) == 0
    assert again.seconds_to_wait(3, NOW - MINUTE) == 0  # a wrong clock


def test_a_count_that_cannot_be_kept(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path)
    assert ledger.can_be_kept()
    (tmp_path / FILE_NAME).unlink()
    (tmp_path / FILE_NAME).mkdir()  # so that no file can take its place
    assert not ledger.can_be_kept()
