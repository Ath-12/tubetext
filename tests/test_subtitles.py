"""Tests for SRT, WebVTT and JSON: valid files that can be read back."""

import json
import re
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, make_meta
from tubetext.core.files import made_here, read_edge, write_files
from tubetext.core.formatters import Document, names_companion, playlist_of, render
from tubetext.core.models import Chapter, PlaylistPlace, Segment, Source, Transcript
from tubetext.core.reader import find_saved, find_videos, identify, read_saved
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
    assert shown[-1][2] == f"Source: {canonical_url(ID)}\nLanguage: Hindi (auto-generated captions)"
    assert shown[0] == (500, 2250, "नमस्ते दोस्तों")
    assert "<b" not in "".join(text for *_times, text in shown)
    assert all(len(text) <= MAX_CUE for *_times, text in shown[:-1])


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


@pytest.mark.parametrize("file_format", ["srt", "vtt", "json"])
def test_renamed_files_are_recognised(tmp_path: Path, file_format: str) -> None:
    path = tmp_path / f"lesson.{file_format}"
    path.write_bytes(render(document(), file_format))
    assert find_videos(tmp_path)[ID] == {"hi" if file_format == "json" else "und": path}
    other = tmp_path / f"other.{file_format}"
    texts = {"json": '{\n  "video_id": "abc"\n}', "vtt": "WEBVTT\n\nNOTE\nx"}
    texts["srt"] = "1\n00:00:00,000 --> 00:00:01,000\nSource: my own\n"
    other.write_text(texts[file_format])
    assert identify(other) is None
    assert read_saved(other) is None


@pytest.mark.parametrize("file_format", ["md", "txt", "srt", "vtt", "json"])
def test_what_later_runs_read_from_a_file(tmp_path: Path, file_format: str) -> None:
    place = PlaylistPlace(LIST, "Course", 2)
    path = tmp_path / f"x [{ID}].hi.{file_format}"
    path.write_bytes(render(document(playlist=place), file_format))
    alone = read_edge(path)
    assert made_here(path)
    assert playlist_of(alone) == LIST
    assert names_companion(alone) is False
    paired = replace(document(), companion="x.en.md")
    path.write_bytes(render(paired, file_format))
    assert names_companion(read_edge(path)) is True


@pytest.mark.parametrize("file_format", ["srt", "vtt", "json"])
def test_words_in_captions_are_not_read_as_a_header(tmp_path: Path, file_format: str) -> None:
    said = (Segment(0, "Companion file: x"), Segment(1, '"playlist_id": "PLx"'))
    base = document()
    doc = replace(base, transcript=replace(base.transcript, segments=said))
    path = tmp_path / f"x [{ID}].hi.{file_format}"
    path.write_bytes(render(doc, file_format))
    assert names_companion(read_edge(path)) is False
    assert playlist_of(read_edge(path)) is None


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


# ---- files of other programs


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (f"T [{ID}].en.srt", "1\n00:00:00,000 --> 00:00:01,000\nHello\n"),
        (
            f"T [{ID}].en.vtt",
            "WEBVTT\nKind: captions\nLanguage: en\n\n00:00.000 --> 00:01.000\nx\n",
        ),
        (f"T [{ID}].en.json", '{"events": []}'),
        (f"T [{ID}].info.json", json.dumps({"id": ID, "title": "T", "webpage_url": "x"})),
    ],
)
def test_subtitles_of_other_programs_are_not_ours(tmp_path: Path, name: str, content: str) -> None:
    path = tmp_path / name
    path.write_text(content, "utf-8")
    assert not made_here(path)
    assert find_saved(tmp_path, ID, path.suffix[1:]) == {}
    assert find_videos(tmp_path) == {}
    assert read_saved(path) is None


@pytest.mark.parametrize("indent", [None, 1, 4, "\t"])
def test_json_in_another_layout(tmp_path: Path, indent: int | str | None) -> None:
    place = PlaylistPlace(LIST, 'A "playlist_id": "PLzzzzzzzzzzzzzzzz"', 2)
    data = json.loads(render(document(playlist=place), "json"))
    path = tmp_path / f"x [{ID}].hi.json"
    path.write_text(json.dumps(data, indent=indent), "utf-8")
    assert made_here(path)
    assert names_companion(read_edge(path)) is False
    assert playlist_of(read_edge(path)) == LIST
    saved = read_saved(path)
    assert saved is not None
    assert len(saved.segments) == 5


def test_a_language_with_three_letters(tmp_path: Path) -> None:
    content = render(document(), "srt")
    (path,) = write_files(tmp_path, "Water", ID, ["fil"], "srt", lambda _names: [content])
    assert find_videos(tmp_path) == {ID: {"fil": path}}


# ---- cues


def test_two_speakers_at_the_same_time() -> None:
    lines = [Segment(3, "A"), Segment(3.1, "B"), Segment(3.25, "C", 4), Segment(3.4, "D")]
    shown = cues(lines)
    assert [cue.text for cue in shown] == ["A", "B", "C", "D"]
    assert all(a.end <= b.start for a, b in zip(shown, shown[1:], strict=False))


def test_numbers_are_not_cut() -> None:
    text = "\u6c34" * 40 + "2024\u5e74" + "\u6c34" * 40
    assert any("2024\u5e74" in part for part in split_text(text, 42))
    assert split_text("a" * 100, 42) == ["a" * 42, "a" * 42, "a" * 16]


def test_codes_for_players_do_not_work() -> None:
    doc = document()
    said = (Segment(0, r"{\an8}top {\alpha&HFF&}gone {fine}"),)
    doc = replace(doc, transcript=replace(doc.transcript, segments=said))
    shown = strict_srt(render(doc, "srt"))
    assert "{\\" not in shown[0][2]
    assert "{fine}" in shown[0][2]


@pytest.mark.parametrize("name", ["My notes.md", "My notes.txt", "notes.json", "notes.vtt"])
def test_a_note_that_names_a_video_is_not_a_transcript(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    note = f"Water\n\nSource: {canonical_url(ID)}\nLanguage: Hindi\n"
    path.write_text(note, "utf-8")
    assert find_videos(tmp_path) == {}
    assert read_saved(path) is None


def test_long_srt_files_are_known_wherever_their_end_begins(tmp_path: Path) -> None:
    for extra in range(0, 60, 7):
        said = tuple(Segment(n, "{{{" * 12 + "x" * extra) for n in range(400))
        base = document()
        content = render(replace(base, transcript=replace(base.transcript, segments=said)), "srt")
        path = tmp_path / f"lesson {extra}.srt"
        path.write_bytes(content)
        assert identify(path) is not None
        assert names_companion(read_edge(path)) is False


def test_json_with_sorted_keys(tmp_path: Path) -> None:
    data = json.loads(render(document(), "json"))
    path = tmp_path / "lesson.json"
    path.write_text(json.dumps(data, sort_keys=True), "utf-8")
    assert find_videos(tmp_path) == {ID: {"hi": path}}
    saved = read_saved(path)
    assert saved is not None
    assert len(saved.segments) == 5


def test_a_cue_added_after_ours(tmp_path: Path) -> None:
    path = tmp_path / "lesson.srt"
    added = "\n99\n02:00:00,000 --> 02:00:01,000\nadded by me\n"
    path.write_text(render(document(), "srt").decode("utf-8") + added, "utf-8")
    saved = read_saved(path)
    assert saved is not None
    assert saved.header["language_name"] == "Hindi"
    assert saved.segments[-1].text == "added by me"
    assert not any("Source: " in item.text for item in saved.segments)


def test_very_many_lines_at_the_same_time() -> None:
    started = time.monotonic()
    lines = [Segment(0, f"w{n} " * 9, 0.1) for n in range(40_000)]
    doc = document()
    doc = replace(doc, transcript=replace(doc.transcript, segments=(*lines, Segment(0.4, "x"))))
    shown = read_cues(render(doc, "vtt").decode("utf-8"))
    assert time.monotonic() - started < 20
    assert all(item.duration for item in shown)
    assert " ".join(item.text for item in shown).split()[-2:] == ["w39999", "x"]


def test_subtitles_of_others_that_credit_the_video(tmp_path: Path) -> None:
    path = tmp_path / f"T [{ID}].en.srt"
    credit = f"1\n00:00:00,000 --> 00:00:02,000\nSource: {canonical_url(ID)}\n"
    for more in ("", "by me\n", "\n2\n00:00:03,000 --> 00:00:04,000\nLanguage: is hard\n"):
        path.write_text(credit + more, "utf-8")
        assert find_videos(tmp_path) == {}


def test_json_is_only_ours_if_the_whole_file_is(tmp_path: Path) -> None:
    ours = json.loads(render(document(), "json"))
    for name in ("x.json", "x.md", "x.txt", "x.vtt", f"T [{ID}].hi.json"):
        path = tmp_path / name
        path.write_text(json.dumps({"items": [ours], "first": ours}), "utf-8")
        assert find_videos(tmp_path) == {}, name
        path.unlink()
    ours["chapters"] = [{"start": n, "title": "x" * 40} for n in range(900)]
    path = tmp_path / "lesson.json"
    path.write_text(json.dumps(ours, sort_keys=True, indent=2), "utf-8")
    assert find_videos(tmp_path) == {ID: {"hi": path}}
