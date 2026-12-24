"""Tests for formatters."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ID, NOW, make_meta, segments
from tubetext import __version__
from tubetext.core.formatters import (
    Document,
    escape_markdown,
    names_companion,
    render,
    render_markdown,
    render_text,
    safe_channel_url,
    timestamp,
)
from tubetext.core.models import Chapter, Segment, Source, Transcript, VideoMeta
from tubetext.core.text import clean_text, paragraphs, single_line

GOLDEN = Path(__file__).parent / "golden"

HINDI = Transcript(
    "hi",
    "Hindi",
    Source.AUTO,
    (
        Segment(0.0, "[संगीत]"),
        Segment(0.4, "नमस्ते  दोस्तों\n"),
        Segment(9.0, "आज हम &amp; ट्रांसफॉर्मर [laughs] सीखेंगे\x07"),
        Segment(30.5, "चलिए शुरू करते हैं"),
    ),
)
ENGLISH = Transcript(
    "en",
    "English",
    Source.YOUTUBE_TRANSLATED,
    (Segment(0.4, "Hello friends"), Segment(30.5, "Let&#39;s begin")),
    translated_from="hi",
    translated_from_name="Hindi",
)


def golden(name: str) -> bytes:
    """Return the expected file. The version is filled in, so a release doesn't break it."""
    return (GOLDEN / name).read_bytes().replace(b"{version}", __version__.encode())


def document(transcript: Transcript = HINDI, companion: str | None = "c.md") -> Document:
    return Document(make_meta(), transcript, companion, NOW)


def front_matter(text: str) -> dict[str, object]:
    """Read the front matter strictly: one JSON value per line."""
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    pairs = (line.split(": ", 1) for line in lines[1:end])
    return {key: json.loads(value) for key, value in pairs}


def test_golden_markdown() -> None:
    result = render(document(companion=f"How Transformers Work [{ID}].en.md"), "md")
    assert result == golden("original.md")


def test_golden_text_has_bom() -> None:
    result = render(document(companion=f"How Transformers Work [{ID}].en.md"), "txt")
    assert result.startswith(b"\xef\xbb\xbf")
    assert result == golden("original.txt")


def test_golden_translation_without_timestamps() -> None:
    doc = document(ENGLISH, f"How Transformers Work [{ID}].hi.md")
    assert render(replace(doc, timestamps=False), "md") == golden("english.md")


def test_unknown_format() -> None:
    with pytest.raises(ValueError, match="unknown format"):
        render(document(), "pdf")


def test_title_cannot_inject_front_matter() -> None:
    meta = replace(make_meta(), title='Hack"\n---\ntitle: x ---\x85# y', channel="a\r\n---\n")
    text = render_markdown(replace(document(), meta=meta))
    values = front_matter(text)
    assert values["title"] == 'Hack" --- title: x --- # y'
    assert values["channel"] == "a ---"
    assert len(values) == 16
    assert text.count("\n---\n") == 1
    assert [line for line in text.split("\n") if line.startswith("# ")] == [
        '# Hack" --- title: x --- # y'
    ]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# heading", "\\# heading"),
        ("> quote", "\\> quote"),
        ("--- rule", "\\--- rule"),
        ("``` fence", "\\``` fence"),
        ("~~~ fence", "\\~~~ fence"),
        ("* item", "\\* item"),
        ("1. item", "1\\. item"),
        ("12) item", "12\\) item"),
        ("[a]: http://x", "\\[a]: http://x"),
        ("<script>x</script>", "&lt;script>x&lt;/script>"),
        ("see ![x](http://t/p.png)", "see !\\[x]\\(http://t/p.png)"),
        ("see [x](http://t)", "see [x]\\(http://t)"),
        ("plain # words > here", "plain # words > here"),
    ],
)
def test_escape_markdown(line: str, expected: str) -> None:
    assert escape_markdown(line) == expected


def test_injected_transcript_stays_text() -> None:
    evil = Transcript("en", "English", Source.MANUAL, segments("# H\n## I", "&lt;b&gt;", "x"))
    body = render_markdown(replace(document(evil), timestamps=False)).split("## Transcript\n")[1]
    assert body == "\n\\# H ## I &lt;b> x\n"


def test_hostile_channel_and_companion() -> None:
    meta = replace(make_meta(), channel="x](http://evil) [`<b>", channel_url="http://evil.com/@x")
    text = render_markdown(replace(document(), meta=meta))
    assert "**Channel:** x]\\(http://evil) [`&lt;b>\n" in text
    linked = replace(meta, channel_url="https://www.youtube.com/@x")
    text = render_markdown(replace(document(), meta=linked))
    assert "[x\\](http://evil) \\[\\`&lt;b>](https://www.youtube.com/@x)" in text
    note = render_markdown(document(ENGLISH, "a `b` c.md"))
    assert "The original is in `` a `b` c.md ``." in note


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://www.youtube.com/@a", "https://www.youtube.com/@a"),
        ("https://youtube.com/channel/UC1", "https://www.youtube.com/channel/UC1"),
        ("https://www.youtube.com/@a)b(c", "https://www.youtube.com/@a%29b%28c"),
        ("https://evil.com/@a", None),
        ("javascript:alert(1)", None),
        ("https://[bad", None),
        ("https://www.youtube.com/", None),
        (None, None),
    ],
)
def test_safe_channel_url(url: str | None, expected: str | None) -> None:
    assert safe_channel_url(url) == expected


def test_unknown_details() -> None:
    doc = replace(document(companion=None), meta=VideoMeta(ID, ID))
    values = front_matter(render_markdown(doc))
    assert values["upload_date"] == values["duration"] == values["channel"] == "unknown"
    assert values["channel_url"] is None
    assert values["companion_file"] is None
    assert "Channel: unknown\n" in render_text(doc)
    assert "Companion" not in render_text(doc)


def test_title_of_only_control_characters_falls_back_to_the_id() -> None:
    doc = replace(document(), meta=replace(make_meta(), title="\x00\x07"))
    assert f"# {ID}\n" in render_markdown(doc)


def test_translated_text_names_the_original() -> None:
    text = render_text(document(ENGLISH, "original.txt"))
    assert "English translation of the Hindi captions. The original is in: original.txt." in text


def test_long_video_uses_hours() -> None:
    long = Transcript("en", "English", Source.MANUAL, (Segment(0, "a"), Segment(10800, "b")))
    doc = Document(replace(make_meta(), duration=10805), long, None, NOW)
    assert "[0:00:00]" in render_text(doc)
    assert "[3:00:00] b" in render_text(doc)
    assert "Length: 3:00:05" in render_text(doc)


def test_short_video() -> None:
    short = Transcript("en", "English", Source.MANUAL, (Segment(0, "hi"),))
    assert "[00:00] hi\n" in render_text(
        Document(replace(make_meta(), duration=5), short, None, NOW)
    )


@pytest.mark.parametrize(
    ("seconds", "hours", "expected"),
    [(0, False, "00:00"), (3599, False, "59:59"), (3600, True, "1:00:00"), (59, True, "0:00:59")],
)
def test_timestamp(seconds: int, hours: bool, expected: str) -> None:
    assert timestamp(seconds, hours) == expected


def test_paragraphs_break_at_the_first_segment_past_the_limit() -> None:
    result = paragraphs(segments("a", "b", "c", "d", "[Music]", "e"), 30)
    assert [(item.start, item.text) for item in result] == [(0.0, "a b c"), (30.0, "d e")]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[Music]", ""),
        ("[Applause] thanks", "[Applause] thanks"),
        ("  a \n b ", "a b"),
        ("Tom &amp; Jerry", "Tom & Jerry"),
        ("a\x1b[31mb", "a[31mb"),
        ("", ""),
    ],
)
def test_clean_text(text: str, expected: str) -> None:
    assert clean_text(text) == expected


def test_single_line_drops_direction_overrides_but_keeps_hindi_joiners() -> None:
    assert single_line("a‮b") == "ab"
    assert single_line("क्‍ष") == "क्‍ष"


@pytest.mark.parametrize("file_format", ["md", "txt"])
def test_golden_clean_style(file_format: str) -> None:
    meta = replace(make_meta(), chapters=(Chapter(0, "Start"), Chapter(30, "# Let's go")))
    doc = replace(document(companion=None), meta=meta, style="clean")
    assert render(doc, file_format) == golden(f"clean.{file_format}")


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ("translated_from: null\ncompanion_file:", False),
        ("companion_file: ~", False),
        ('companion_file: ""', False),
        ("companion_file:   null  ", False),
        ("translated_from: null", False),  # a notes program removed the empty field
        ("translated_from:", False),
        ('translated_from: "hi"', True),
        ('companion_file: "x.md"', True),
        ("title: x", None),
    ],
)
def test_companions_after_a_notes_program_changed_the_header(
    lines: str, expected: bool | None
) -> None:
    content = f'---\ntitle: "T"\nvideo_id: "{ID}"\n{lines}\n---\n\n# T\n'
    assert names_companion(content) is expected
