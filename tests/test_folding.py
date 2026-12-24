"""Tests for comparing words in all scripts."""

import random
import re
import time
import unicodedata

import pytest

from tubetext.core.folding import _letters, find_words, fold, pattern


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("हिन्दी", "हिंदी"),  # the same word, written with a letter or a dot
        ("सम्बन्ध", "संबंध"),
        ("पढ़ना", "पढना"),
        ("हूँ", "हूं"),
        ("क़लम", unicodedata.normalize("NFD", "क़लम")),
        ("Café", "CAFE"),
        ("Straße", "strasse"),
        ("ｆｕｌｌ", "full"),
        ("مُحَمَّد", "محمد"),
        ("کتـــاب", "کتاب"),
        ("कर\u200dना", "करना"),
        ("don't", "DON'T"),
    ],
)
def test_the_same_word(one: str, other: str) -> None:
    assert fold(one) == fold(other)


@pytest.mark.parametrize(
    ("one", "other"),
    [("पानी", "पाणी"), ("कम", "काम"), ("மரம்", "மறம்"), ("か", "が"), ("water", "waiter")],
)
def test_another_word(one: str, other: str) -> None:
    assert fold(one) != fold(other)


@pytest.mark.parametrize("word", ["हिंदी", "வணக்கம்", "వాక్యం", "বাংলা", "ਪੰਜਾਬੀ", "नमस्कार", "كتاب"])
def test_words_with_vowel_signs_stay_whole(word: str) -> None:
    assert " " not in fold(word)


def test_scripts_without_spaces() -> None:
    assert fold("雨水很简单") == "雨 水 很 简 单"
    text = "下雨水很多,雨水好"
    assert [text[a:b] for a, b in find_words(text, [fold("雨水")])] == ["雨水", "雨水"]
    thai = "ภาษาไทยง่าย"
    assert [thai[a:b] for a, b in find_words(thai, [fold("ไทย")])] == ["ไทย"]


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("我的iPhone很好用", "iphone"),
        ("在2024年发布", "2024"),
        ("私はPythonを使う", "python"),
        ("ใช้Googleค้นหา", "google"),
        ("第3章", "3章"),
        ("二〇二四年", "〇二"),
        ("เราดื่มน้ำทุกวัน", "น้ำ"),
        ("เขาทำงาน", "ทำ"),
        ("ຄຳລາວ", "ຄຳ"),
        ("２０２４年に発売", "2024"),
        ("最新のＡＩ技術", "AI"),
        ("בית־ספר", "ספר"),
        ("בית־ספר", "בית ספר"),
        ("나라를 사랑", "나라"),
        ("はじめまして", "はじ"),
    ],
)
def test_words_between_other_letters(text: str, word: str) -> None:
    assert f" {fold(word)}" in f" {fold(text)}"
    ((start, end),) = find_words(text, [fold(word)])
    assert fold(word) in fold(text[start:end])


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("はじめまして", "はし"),
        ("かぎ", "かき"),
        ("バズ", "バス"),
        ("한국", "하"),
        ("나란히", "나라"),
        ("สี่", "สี"),
        ("ไม่", "ไม"),
        ("３Ａの話", "A"),
    ],
)
def test_a_part_of_a_letter_is_not_a_letter(text: str, word: str) -> None:
    assert pattern(fold(word)) not in f" {fold(text)} "
    assert find_words(text, [fold(word)]) == []


def test_finding_phrases() -> None:
    text = "Water is wet. The water cycle, the Water\u00a0Cycles."
    found = [text[a:b] for a, b in find_words(text, ["water cycle"])]
    assert found == ["water cycle,", "Water\u00a0Cycles."]


def test_places_and_words_agree() -> None:
    chance = random.Random(7)  # noqa: S311
    letters = "ab 雨水ไทน้ำຳ２Ａ㍿はし\u3099ﾊﾞ한हिं9,\u200d\u05be"
    for _ in range(500):
        text = "".join(chance.choice(letters) for _ in range(25))
        words = fold(text).split()
        pieces = [
            fold(part)
            for match in re.finditer(r"\S+", text)
            for _first, _last, part in _letters(match.start(), match[0])
        ]
        assert " ".join(filter(None, pieces)) == " ".join(words)
        for word in words[:3]:
            assert find_words(text, [word]), (text, word)


def test_finding_words() -> None:
    text = "The Plants eat; a plant's light."
    assert [text[a:b] for a, b in find_words(text, ["plant"])] == ["Plants", "plant's"]
    assert find_words(text, ["ant"]) == []
    assert find_words(text, [""]) == []


def test_only_words_are_left() -> None:
    chance = random.Random(4)  # noqa: S311
    for _ in range(300):
        text = "".join(chr(chance.randrange(1, 0x1FFFF)) for _ in range(40)) + '"*^(){}:-\0'
        for char in fold(text).replace(" ", ""):
            assert unicodedata.category(char)[0] in "LNM"


def test_a_long_text_without_spaces_takes_no_time() -> None:
    started = time.monotonic()
    assert len(find_words("雨水很简单" * 300, [fold("雨水")])) == 300
    assert time.monotonic() - started < 5
