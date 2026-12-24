"""Tests for the clean style: nothing that was said may change."""

import random
import time
from dataclasses import replace

import pytest

from tests.conftest import NOW, make_meta
from tubetext.core.clean import clean_lines, join, sections, without_rolling
from tubetext.core.formatters import Document, render_markdown, render_text
from tubetext.core.metadata import _chapters
from tubetext.core.models import Chapter, Section, Segment, Source, Transcript
from tubetext.core.text import clean_text

SPOKEN = {
    "english": "so today we look at how water moves through soil and why that matters",
    "sentences": "Dr. Rao said 3.5 litres. Is that a lot? Yes! It is, e.g. for one plant.",
    "hindi": "नमस्ते दोस्तों आज हम सीखेंगे कि पानी कैसे बचाएं। यह बहुत आसान है।",
    "marathi": "नमस्कार मित्रांनो आज आपण पावसाचे पाणी कसे साठवायचे ते पाहू",
    "tamil": "வணக்கம் நண்பர்களே இன்று நாம் மழைநீரை எப்படி சேமிப்பது என்று பார்ப்போம்",
    "arabic": "مرحبا بكم اليوم سنتعلم كيف نحفظ ماء المطر؟ هذا سهل جدا۔",
    "chinese": "今天我们来学习如何收集雨水。这很简单！你准备好了吗？我们开始吧",
    "japanese": "今日は雨水の集め方を学びます。とても簡単です。",
}


def spoken(text: str, repeat: int = 40, words: int = 6, seed: int = 1) -> list[Segment]:
    """Cut a long speech into caption lines of uneven length."""
    pieces = (f"{text} " * repeat).split()
    if len(pieces) < 3 * repeat:  # no spaces between words: cut anywhere
        whole = "".join(pieces)
        pieces = [whole[start : start + 3] for start in range(0, len(whole), 3)]
        joiner = ""
    else:
        joiner = " "
    chance = random.Random(seed)  # noqa: S311 - only test data
    lines, second = [], 0.0
    while pieces:
        count = chance.randint(1, words)
        lines.append(Segment(second, joiner.join(pieces[:count]), 3.0))
        pieces, second = pieces[count:], second + chance.uniform(1, 6)
    return lines


def letters(parts: list[Section]) -> str:
    return "".join("".join(p.text for part in parts for p in part.paragraphs).split())


@pytest.mark.parametrize("language", SPOKEN)
@pytest.mark.parametrize("chapters", [(), (Chapter(0, "One"), Chapter(100, "Two"))])
def test_every_word_stays_in_its_order(language: str, chapters: tuple[Chapter, ...]) -> None:
    lines = spoken(SPOKEN[language])
    parts = sections(clean_lines(lines), chapters)
    assert letters(parts) == "".join("".join(line.text for line in lines).split())
    if language not in {"chinese", "japanese"}:
        result = " ".join(p.text for part in parts for p in part.paragraphs)
        assert result.split() == " ".join(line.text for line in lines).split()


@pytest.mark.parametrize("language", SPOKEN)
def test_paragraphs_have_a_readable_length_and_rising_times(language: str) -> None:
    (part,) = sections(clean_lines(spoken(SPOKEN[language])))
    sizes = [len(paragraph.text) for paragraph in part.paragraphs]
    assert len(sizes) > 1
    assert max(sizes) <= 1100
    assert min(sizes[:-1]) >= 150  # Chinese and Japanese need fewer characters
    starts = [paragraph.start for paragraph in part.paragraphs]
    assert starts == sorted(set(starts))


def test_paragraphs_end_with_a_sentence_where_there_are_any() -> None:
    (part,) = sections(spoken("We dig a hole near the wall. Then we wait for rain.", repeat=60))
    assert all(p.text.endswith(".") for p in part.paragraphs)


def test_an_abbreviation_is_not_the_end_of_a_sentence() -> None:
    texts = ["and we met Dr.", "Rao, e.g. at 3.", "It rained."]
    lines = [Segment(n, texts[n % 3]) for n in range(200)]
    (part,) = sections(lines)
    assert all(p.text.endswith("rained.") for p in part.paragraphs[:-1])


def test_without_punctuation_a_pause_ends_a_paragraph() -> None:
    lines = [Segment(n * 3.0, "we keep talking without any full stop here", 3.0) for n in range(40)]
    lines[14] = Segment(42.0, "until we stop", 1.0)
    (part,) = sections(lines)
    assert part.paragraphs[0].text.endswith("until we stop")
    assert part.paragraphs[1].start == 45.0


# ---- chapters


def test_chapters_become_sections() -> None:
    lines = [Segment(0, "hello"), Segment(8, "first"), Segment(20, "second"), Segment(31, "last")]
    chapters = (Chapter(20, "Two"), Chapter(5, "One"), Chapter(25, "Silent"), Chapter(30, "End"))
    parts = sections(lines, chapters)
    names = [part.chapter.title if part.chapter else None for part in parts]
    assert names == [None, "One", "Two", "Silent", "End"]
    assert [[p.text for p in part.paragraphs] for part in parts] == [
        ["hello"],
        ["first"],
        ["second"],
        [],
        ["last"],
    ]


def test_a_line_across_the_border_goes_where_most_of_it_is() -> None:
    lines = [Segment(0, "start", 4), Segment(4, "mostly new", 5), Segment(9, "new", 3)]
    parts = sections(lines, (Chapter(0, "One"), Chapter(5, "Two")))
    assert [[p.text for p in part.paragraphs] for part in parts] == [["start"], ["mostly new new"]]


def test_chapters_from_yt_dlp_are_checked() -> None:
    items = [
        {"start_time": 60, "title": "  Second\n# part "},
        {"start_time": 0, "title": "<Untitled Chapter 1>"},
        {"start_time": -5, "title": "before"},
        {"start_time": "x", "title": "bad"},
        {"start_time": float("nan"), "title": "bad"},
        {"start_time": 30.5, "title": "First"},
        {"title": "no time"},
        "rubbish",
    ]
    assert _chapters(items) == (Chapter(30.5, "First"), Chapter(60.0, "Second # part"))
    assert _chapters(None) == ()


def test_hostile_chapter_titles_cannot_add_structure() -> None:
    chapters = _chapters([{"start_time": 0, "title": "# x\n---\n<img src=x> ![a](b)"}])
    meta = replace(make_meta(), chapters=chapters)
    transcript = Transcript("en", "English", Source.AUTO, (Segment(1, "hi"),))
    document = Document(meta, transcript, None, NOW, style="clean")
    line = next(x for x in render_markdown(document).splitlines() if x.startswith("### "))
    assert "<img" not in line
    assert "![a](b)" not in line
    assert "=== # x --- <img src=x> ![a](b) ===" in render_text(document)


# ---- rolling captions


def rolling(words: list[str], shown: int = 8, step: int = 4) -> list[Segment]:
    return [
        Segment(start / 2, " ".join(words[start : start + shown]))
        for start in range(0, len(words) - step, step)
    ]


@pytest.mark.parametrize("language", ["english", "hindi", "marathi", "tamil", "arabic"])
def test_rolling_captions_are_shown_once(language: str) -> None:
    words = [f"{word}{n}" for n in range(6) for word in SPOKEN[language].split()]
    words = words[: len(words) // 4 * 4]
    lines = rolling(words)
    assert " ".join(line.text for line in clean_lines(lines)).split() == words


def test_rolling_captions_without_spaces() -> None:
    text = SPOKEN["chinese"] + SPOKEN["japanese"]
    lines = [Segment(n, text[n : n + 10]) for n in range(0, len(text) - 4, 5)]
    assert "".join(line.text for line in without_rolling(lines)) == text


def test_rolling_lines_that_grow_and_flash() -> None:
    """The pattern of downloaded tracks: two lines, one line for an instant, two lines."""
    words = [f"w{n}" for n in range(60)]
    lines = []
    for n in range(0, 57, 3):
        lines += [
            Segment(n, " ".join(words[max(n - 3, 0) : n + 3]), 2.9),
            Segment(n + 2.9, " ".join(words[n : n + 3]), 0.01),
            Segment(n + 2.95, " ".join(words[n : n + 3]), 0.01),
        ]
    assert " ".join(line.text for line in without_rolling(lines)).split() == words[:57]


@pytest.mark.parametrize(
    "texts",
    [
        ["Raise your hands"] * 12
        + ["your hands to the sky", "to the sky tonight", "sky tonight we fly"],
        ["Raise your hands", "your hands to the sky", "to the sky tonight", "sky tonight we fly"],
        # a language lesson that builds up sentences
        [
            text
            for who in ("I am", "She is", "We are", "They are", "He is")
            for text in (who, f"{who} going", f"{who} going to", f"{who} going to school")
        ],
        ["yes it is"] * 30,
        ["one more", "more or", "or less", "less is", "is more", "more is", "is less"] * 5,
    ],
)
def test_speech_with_repeats_is_not_taken_for_rolling_captions(texts: list[str]) -> None:
    lines = [Segment(n * 2, text, 2.0) for n, text in enumerate(texts)]
    assert without_rolling(lines) == lines


def test_a_line_said_twice_in_rolling_captions_stays() -> None:
    lines = rolling([f"w{n}" for n in range(60)])
    lines.insert(5, replace(lines[4], start=lines[4].start + 1))
    assert len(without_rolling(lines)) == len(lines)


def test_what_was_really_said_twice_stays() -> None:
    song = [
        "la la la",
        "la la la",
        "hey you",
        "hey you",
        "you and me",
        "me and you",
        "la la la",
    ] * 5
    talk = [
        "very very",
        "very good",
        "good morning",
        "my friends",
        "and welcome",
        "to the show",
    ] * 5
    for texts in (song, talk):
        lines = [Segment(n, text) for n, text in enumerate(texts)]
        assert without_rolling(lines) == lines


# ---- small things


def test_join() -> None:
    assert join("one", "two") == "one two"
    assert join("雨水。", "今天") == "雨水。今天"
    assert join("use", "雨水") == "use 雨水"
    assert join("", "x") == "x"


def test_time_in_long_blocks_is_estimated_from_the_place_in_the_text() -> None:
    """Translated text comes in blocks of half a minute."""
    sentence = "This is one sentence of the text that was translated."
    blocks = [Segment(n * 30.0, " ".join([sentence] * 8)) for n in range(6)]
    (part,) = sections(blocks)
    starts = [paragraph.start for paragraph in part.paragraphs]
    assert starts[0] == 0
    assert all(35 < b - a < 45 for a, b in zip(starts, starts[1:], strict=False))
    (late,) = sections(blocks, (Chapter(45, "Middle"),))[1:]
    assert late.paragraphs[0].start == pytest.approx(45, abs=4)


def test_a_long_silence_does_not_push_the_time() -> None:
    lines = [Segment(0, "One sentence here. " * 6), Segment(600, "After the music.")]
    parts = sections(clean_lines(lines), (Chapter(100, "Music"),))
    assert "One sentence" not in "".join(p.text for p in parts[1].paragraphs)


def test_empty_and_noise_only() -> None:
    assert clean_lines([Segment(0, "[Music]"), Segment(1, " \n")]) == []
    assert sections([]) == []
    assert clean_text("&lt;b&gt;") == "<b>"


def test_a_very_long_line_does_not_take_forever() -> None:
    text = "word " * 200_000
    started = time.monotonic()
    (part,) = sections([Segment(0, text), Segment(9, text)])
    assert without_rolling([Segment(0, text), Segment(9, text)])
    assert time.monotonic() - started < 20  # a second or two; it was minutes before
    assert " ".join(p.text for p in part.paragraphs).split() == ["word"] * 400_000


def test_long_text_without_sentences_is_cut_between_words() -> None:
    words = [f"word{n}" for n in range(600)]
    blocks = [Segment(n * 600.0, " ".join(words)) for n in range(2)]
    (part,) = sections(blocks)
    assert all(len(paragraph.text) < 1550 for paragraph in part.paragraphs)
    assert " ".join(p.text for p in part.paragraphs).split() == words * 2
    starts = [paragraph.start for paragraph in part.paragraphs]
    assert starts == sorted(set(starts))


def test_quotes_and_other_scripts_in_chinese_text() -> None:
    text = '他说"你好。"然后走了。OK吗？对！…好。'  # noqa: RUF001
    (part,) = sections([Segment(0, text * 30), Segment(600, text * 30)])
    assert "".join(paragraph.text for paragraph in part.paragraphs) == text * 60
    assert all(paragraph.text[0] != '"' for paragraph in part.paragraphs)


def test_a_long_silence_ends_a_paragraph() -> None:
    said = (Segment(0, "Before the break.", 2), Segment(31.9, "Soon.", 2), Segment(64, "After.", 2))
    (section,) = sections(said)
    assert [(p.start, p.text) for p in section.paragraphs] == [
        (0, "Before the break. Soon."),
        (64, "After."),
    ]
    saved = (
        Segment(0, "A few words.", None),
        Segment(30, "More.", None),
        Segment(90, "End.", None),
    )
    (section,) = sections(saved)
    assert [p.start for p in section.paragraphs] == [0, 90]
