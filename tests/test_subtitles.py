"""Tests for SRT, WebVTT and JSON: valid files that can be read back."""

import json
import re
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, make_meta
from tubetext.core.files import write_files
from tubetext.core.formatters import Document, names_companion, playlist_of, render
from tubetext.core.models import Chapter, PlaylistPlace, Segment, Source, Transcript
from tubetext.core.reader import find_videos, identify, read_saved
from tubetext.core.subtitles import MAX_CUE, cues, read_cues, split_text
from tubetext.core.urls import canonical_url

LIST = "PLaaaaaaaaaaaaaaaa"
NASTY = "a --> b <b>bold</b> <script>x</script> & 00:00:01,000 --> 00:00:02,000 3 < 4"
LINES = (
    Segment(0.0, "[Music]", 2.0),
    Segment(0.5, "नमस्ते दोस्तों", 4.0),  # overlaps the next one, as YouTube's do
    Segment(2.25, NASTY, 3.0),
    Segment(9.0, "one\ntwo\n\nthree", None),
    Segment(9.0, "same time", 1.0),
    Segment(3700.0, "after an hour " * 20, 30.0),
)
Shown = tuple[int, int, str]


def document(**changes: object) -> Document:
    transcript = Transcript("hi", "Hindi", Source.AUTO, LINES)
    meta = replace(make_meta(), title="Water --> \n\nNOTE x", chapters=(Chapter(9, "Two"),))
    return Document(meta, transcript, None, NOW, **changes)  # type: ignore[arg-type]


def milliseconds(stamp: str, separator: str) -> int:
    match = re.fullmatch(rf"(\d{{2,}}):([0-5]\d):([0-5]\d){re.escape(separator)}(\d{{3}})", stamp)
    assert match is not None, stamp
    hour, minute, second, rest = map(int, match.groups())
    return ((hour * 60 + minute) * 60 + second) * 1000 + rest


def check_order(shown: list[Shown]) -> None:
    for (start, end, text), (following, _end, _text) in zip(shown, shown[1:], strict=False):
        assert start < end <= following or start == following
        assert text.strip() == text != ""


def strict_srt(content: bytes) -> list[Shown]:
    """Read SRT as strictly as its informal rules allow."""
    text = content.decode("utf-8")
    assert not text.startswith("\ufeff")
    assert text.endswith("\n")
    shown = []
    for number, block in enumerate(text.rstrip("\n").split("\n\n"), start=1):
        lines = block.split("\n")
        assert lines[0] == str(number)
        start, arrow, end = lines[1].split(" ")
        assert arrow == "-->"
        assert len(lines) == (4 if lines[2].startswith("Source: ") else 3)
        assert "-->" not in "".join(lines[2:])
        text = "\n".join(lines[2:])
        shown.append((milliseconds(start, ","), milliseconds(end, ","), text))
    return shown


def strict_vtt(content: bytes) -> tuple[str, list[Shown]]:
    """Read WebVTT by the rules of the W3C text. Returns the comment and the cues."""
    text = content.decode("utf-8")
    head, note, *blocks = text.rstrip("\n").split("\n\n")
    assert head == "WEBVTT\nKind: captions\nLanguage: hi"
    assert note.startswith("NOTE\n")
    assert "-->" not in note
    shown = []
    for block in blocks:
        times, *payload = block.split("\n")
        start, arrow, end = times.split(" ")
        assert arrow == "-->"
        (line,) = payload
        assert "-->" not in line
        assert "<" not in line
        assert not re.search(r"&(?!amp;|lt;|gt;)", line)
        shown.append((milliseconds(start, "."), milliseconds(end, "."), line))
    return note, shown


def test_srt_is_valid_and_names_its_source() -> None:
    shown = strict_srt(render(document(), "srt"))
    check_order(shown)
    assert shown[-1][2] == f"Source: {canonical_url(ID)}\nHindi (auto-generated captions)"
    assert shown[0] == (500, 2250, "नमस्ते दोस्तों")
    assert "<b" not in "".join(text for *_times, text in shown)
    assert all(len(text) <= MAX_CUE for *_times, text in shown)


def test_vtt_is_valid_and_names_its_source() -> None:
    note, shown = strict_vtt(render(document(), "vtt"))
    check_order(shown)
    assert f"Video: {canonical_url(ID)}" in note
    assert "Title: Water -> NOTE x" in note


def test_json_has_everything() -> None:
    place = PlaylistPlace(LIST, "Course", 2)
    data = json.loads(render(document(playlist=place), "json"))
    assert (data["kind"], data["version"], data["video_id"]) == ("tubetext-transcript", 1, ID)
    assert data["video_url"] == canonical_url(ID)
    assert data["chapters"] == [{"start": 9, "title": "Two"}]
    assert data["segments"][0] == {"start": 0.5, "duration": 4.0, "text": "नमस्ते दोस्तों"}
    assert data["segments"][1]["text"] == NASTY
    assert data["segments"][2] == {"start": 9.0, "duration": None, "text": "one two three"}
    assert len(data["segments"]) == 5


@pytest.mark.parametrize("file_format", ["srt", "vtt", "json"])
def test_no_word_is_lost_on_the_way_back(tmp_path: Path, file_format: str) -> None:
    content = render(document(), file_format)
    (path,) = write_files(tmp_path, "Water", ID, ["hi"], file_format, lambda _names: [content])
    saved = read_saved(path)
    assert saved is not None
    assert saved.header["video_id"] == ID
    assert saved.header["language"] == "hi"
    words = " ".join(item.text for item in saved.segments).split()
    expected = " ".join(item.text for item in LINES[1:])
    if file_format == "srt":  # SRT can't escape these two
        expected = re.sub(r"<(?=[/a-z])", "\u2039", expected.replace("-->", "->"))
    assert words == expected.split()
    assert identify(path) is not None


@pytest.mark.parametrize("file_format", ["vtt", "json"])
def test_renamed_files_are_recognised(tmp_path: Path, file_format: str) -> None:
    path = tmp_path / f"lesson.{file_format}"
    path.write_bytes(render(document(), file_format))
    assert find_videos(tmp_path)[ID] == {"hi" if file_format == "json" else "und": path}
    other = tmp_path / f"other.{file_format}"
    texts = {"json": '{\n  "video_id": "abc"\n}', "vtt": "WEBVTT\n\nNOTE\nx"}
    other.write_text(texts[file_format])
    assert identify(other) is None
    assert read_saved(other) is None


@pytest.mark.parametrize("file_format", ["md", "txt", "vtt", "json"])
def test_what_later_runs_read_from_the_start_of_a_file(file_format: str) -> None:
    place = PlaylistPlace(LIST, "Course", 2)
    alone = render(document(playlist=place), file_format).decode("utf-8-sig")[:4000]
    assert playlist_of(alone) == LIST
    assert names_companion(alone) is False
    paired = replace(document(), companion="x.en.md")
    assert names_companion(render(paired, file_format).decode("utf-8-sig")[:4000]) is True


def test_an_srt_file_alone_counts_as_complete() -> None:
    assert names_companion(render(document(), "srt").decode("utf-8")) is False


def test_words_in_captions_are_not_read_as_a_header() -> None:
    said = (Segment(0, "Companion file: x"), Segment(1, '"playlist_id": "PLx"'))
    base = document()
    doc = replace(base, transcript=replace(base.transcript, segments=said))
    for file_format in ("vtt", "json"):
        content = render(doc, file_format).decode("utf-8")
        assert names_companion(content) is False
        assert playlist_of(content) is None


def test_files_changed_by_other_programs() -> None:
    srt = "1\r\n00:00:01,500 --> 00:00:02,000 X1:0\r\ntwo\r\nlines\r\n\r\n\r\n9\r\nrubbish\r\n"
    assert read_cues(srt) == [Segment(1.5, "two lines", 0.5)]
    cue = "00:01.000 --> 00:02.000 align:start\n<v Ann>Fish &amp; <i>chips</i>\n"
    vtt = f"WEBVTT - hi\n\nintro\n{cue}"
    assert read_cues(vtt) == [Segment(1.0, "Fish & chips", 1.0)]


@pytest.mark.parametrize(
    "content", ["", "{", "[]", "{}", '{"kind": "tubetext-transcript"}', "[" * 100_000]
)
def test_broken_json(tmp_path: Path, content: str) -> None:
    path = tmp_path / f"x [{ID}].hi.json"
    path.write_text(content)
    saved = read_saved(path)
    assert saved is None or saved.segments == ()


def test_long_lines_are_split() -> None:
    (part,) = {len(cue.text) <= MAX_CUE for cue in cues([Segment(0, "word " * 200)])}
    assert part
    assert split_text("", 10) == []
    assert "".join(split_text("கொகொகொகொகொ", 3)) == "கொகொகொகொகொ"
    assert all(ord(piece[0]) != 0x0BCA for piece in split_text("கொகொகொகொகொ", 3))
    assert max(len(cue.text) for cue in cues([Segment(0, "雨水" * 100)])) == MAX_CUE // 2


def test_times_that_make_no_sense() -> None:
    shown = cues([Segment(float("nan"), "x"), Segment(-3, "a"), Segment(5, "c"), Segment(1, "b")])
    assert [cue.text for cue in shown] == ["a", "b", "c"]
    assert shown[0].start == 0


def test_a_very_long_line_does_not_take_forever() -> None:
    started = time.monotonic()
    shown = cues([Segment(0, "word " * 400_000, 5.0)])
    assert " ".join(cue.text for cue in shown).split() == ["word"] * 400_000
    assert time.monotonic() - started < 20
