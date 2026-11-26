"""Tests for languages."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track, segments
from tubetext.core.errors import ErrorKind, FetchError
from tubetext.core.languages import (
    choose_original,
    english_dub,
    is_english,
)
from tubetext.core.models import Result, Segment, Status, Track
from tubetext.core.pipeline import BatchOptions, Services, process_video

HINDI_AUTO = make_track("hi", "Hindi", generated=True, english="Hello friends")
HINDI_MANUAL = make_track("hi", "Hindi")
HINDI_ONLY_AUTO = make_track("hi", "Hindi", generated=True)
ENGLISH_MANUAL = make_track("en", "English", text="Human English")
SPANISH_MANUAL = make_track("es", "Spanish", english="Hello from Spain")


def run(tmp_path: Path, *engines: FakeEngine, **changes: Any) -> Result:
    services = Services(metadata=make_meta, engines=engines, now=lambda: NOW)
    options = BatchOptions(tmp_path)
    if "save_english" in changes:
        options = replace(options, save_english=changes.pop("save_english"))
    return process_video(ID, options, replace(services, **changes))


def languages(result: Result) -> list[str]:
    return [path.name.split("].")[1] for path in result.files]


@pytest.mark.parametrize(
    ("code", "expected"),
    [("en", True), ("en-US", True), ("EN-gb", True), ("eng", False), ("hi", False)],
)
def test_is_english(code: str, expected: bool) -> None:
    assert is_english(code) is expected


AUTO = {code: make_track(code, code, generated=True) for code in ("hi", "en", "pt")}
MANUAL = {code: make_track(code, code) for code in ("hi", "en", "en-GB", "pt-BR", "es", "fr")}


@pytest.mark.parametrize(
    ("tracks", "hint", "expected"),
    [
        ([MANUAL["en"], MANUAL["hi"], AUTO["hi"]], None, MANUAL["hi"]),
        ([MANUAL["en"], AUTO["hi"]], None, AUTO["hi"]),
        ([MANUAL["fr"], MANUAL["pt-BR"], AUTO["pt"]], None, MANUAL["pt-BR"]),
        ([MANUAL["en-GB"], MANUAL["en"], AUTO["en"]], None, MANUAL["en"]),
        ([MANUAL["es"], MANUAL["en"]], None, MANUAL["es"]),
        ([MANUAL["en"], MANUAL["es"]], "es", MANUAL["es"]),
        ([MANUAL["en"], MANUAL["es"]], "ja", MANUAL["en"]),
        ([MANUAL["es"], AUTO["hi"]], "es", MANUAL["es"]),
        ([AUTO["en"], AUTO["hi"]], "hi", AUTO["hi"]),
        ([AUTO["en"], AUTO["hi"], MANUAL["hi"]], "hi", MANUAL["hi"]),
        ([AUTO["hi"], AUTO["en"]], "en-US", AUTO["en"]),
        ([AUTO["hi"], MANUAL["en"]], "ja", AUTO["hi"]),
    ],
)
def test_choose_original(tracks: list[Track], hint: str | None, expected: Track) -> None:
    assert choose_original(tracks, hint) is expected


@pytest.mark.parametrize("hint", [None, "ja"])
def test_several_auto_tracks_are_never_guessed(tmp_path: Path, hint: str | None) -> None:
    tracks = [AUTO["en"], AUTO["hi"]]
    with pytest.raises(FetchError) as error:
        choose_original(tracks, hint)
    assert error.value.kind is ErrorKind.UNCLEAR_LANGUAGE
    second = FakeEngine(tracks)
    result = run(tmp_path, FakeEngine(tracks), second)
    assert result.status is Status.FAILED
    assert "didn't say which language" in result.message
    assert second.calls == []
    assert list(tmp_path.iterdir()) == []


def test_english_only(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([ENGLISH_MANUAL]))
    assert result.status is Status.SAVED
    assert languages(result) == ["en.md"]
    assert "companion_file: null" in result.files[0].read_text("utf-8")


def test_hindi_auto_with_youtube_translation(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([HINDI_AUTO]))
    assert result.status is Status.SAVED
    assert languages(result) == ["hi.md", "en.md"]
    original, english = (path.read_text("utf-8") for path in result.files)
    assert f'companion_file: "{result.files[1].name}"' in original
    assert "translated_from: null" in original
    assert 'transcript_source: "auto-generated"' in original
    assert "> Note" not in original
    assert f'companion_file: "{result.files[0].name}"' in english
    assert 'translated_from: "hi"' in english
    assert 'transcript_source: "youtube-translated"' in english
    assert (
        f"English translation of the Hindi captions. The original is in `{result.files[0].name}`"
        in english
    )
    assert "Hello friends" in english


def test_hindi_manual_with_english_manual(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([ENGLISH_MANUAL, HINDI_MANUAL, HINDI_AUTO]))
    assert languages(result) == ["hi.md", "en.md"]
    original, english = (path.read_text("utf-8") for path in result.files)
    assert 'transcript_source: "manual"' in original
    assert 'transcript_source: "manual"' in english
    assert "Human English" in english
    assert "> Note" not in english


def test_translation_unavailable_keeps_the_original(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([HINDI_MANUAL]))
    assert result.status is Status.PARTIAL
    assert languages(result) == ["hi.md"]
    assert result.message == "English translation not available for this video."
    assert not result.blocked
    assert "companion_file: null" in result.files[0].read_text("utf-8")


def test_spanish_manual_without_auto_track(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([SPANISH_MANUAL]))
    assert languages(result) == ["es.md", "en.md"]
    assert "Hello from Spain" in result.files[1].read_text("utf-8")


def test_english_switched_off(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([HINDI_AUTO]), save_english=False)
    assert result.status is Status.SAVED
    assert languages(result) == ["hi.md"]


def test_refused_translation_is_reported(tmp_path: Path) -> None:
    track = make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED)
    result = run(tmp_path, FakeEngine([track]))
    assert result.status is Status.PARTIAL
    assert result.english_refused
    assert not result.blocked
    assert "refusing translations" in result.message
    assert languages(result) == ["hi.md"]


def test_refused_translation_then_google(tmp_path: Path) -> None:
    track = make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED)
    result = run(tmp_path, FakeEngine([track]), translator=lambda _text, _language: segments("G"))
    assert result.status is Status.SAVED
    assert result.english_refused
    assert 'transcript_source: "machine-translated"' in result.files[1].read_text("utf-8")


DUB = make_track("en-US", "English (United States)", generated=True, text="dubbed words")


def test_english_dub_after_a_refused_translation(tmp_path: Path) -> None:
    hindi = make_track("hi", "Hindi", generated=True, english=ErrorKind.BLOCKED)
    services_meta = replace(make_meta(), original_audio="hi")
    result = run(
        tmp_path,
        FakeEngine([DUB, hindi]),
        metadata=lambda _video_id: services_meta,
        translator=lambda _text, _language: segments("Google should not be needed"),
    )
    assert result.status is Status.SAVED
    assert result.english_refused
    assert languages(result) == ["hi.md", "en.md"]
    english = result.files[1].read_text("utf-8")
    assert 'transcript_source: "auto-dubbed"' in english
    assert 'translated_from: "hi"' in english
    assert 'language: "en"\nlanguage_code: "en-US"' in english
    assert "dubbed words" in english
    assert "English auto-dub of the Hindi video" in english
    assert "captions of YouTube's auto-dub, translated from Hindi" in english


def test_translation_comes_before_the_dub(tmp_path: Path) -> None:
    hindi = make_track("hi", "Hindi", generated=True, english="translated words")
    meta = replace(make_meta(), original_audio="hi")
    result = run(tmp_path, FakeEngine([DUB, hindi]), metadata=lambda _video_id: meta)
    assert "translated words" in result.files[1].read_text("utf-8")
    assert not result.english_refused


def test_no_translation_offered_uses_the_dub(tmp_path: Path) -> None:
    meta = replace(make_meta(), original_audio="hi")
    result = run(tmp_path, FakeEngine([DUB, HINDI_ONLY_AUTO]), metadata=lambda _video_id: meta)
    assert result.status is Status.SAVED
    assert not result.english_refused
    assert "auto-dubbed" in result.files[1].read_text("utf-8")


def test_human_english_comes_before_the_dub(tmp_path: Path) -> None:
    meta = replace(make_meta(), original_audio="hi")
    engine = FakeEngine([DUB, HINDI_ONLY_AUTO, ENGLISH_MANUAL])
    result = run(tmp_path, engine, metadata=lambda _video_id: meta)
    assert "Human English" in result.files[1].read_text("utf-8")


def test_blocked_dub_counts_as_an_ip_block(tmp_path: Path) -> None:
    dub = make_track("en", "English", generated=True, error=ErrorKind.BLOCKED)
    meta = replace(make_meta(), original_audio="hi")
    result = run(tmp_path, FakeEngine([dub, HINDI_ONLY_AUTO]), metadata=lambda _video_id: meta)
    assert result.status is Status.PARTIAL
    assert result.blocked


def test_english_original_has_no_dub() -> None:
    assert english_dub([DUB, make_track("en", "English", generated=True)], DUB) is None


def test_second_engine_supplies_the_translation(tmp_path: Path) -> None:
    track = make_track("hi", "Hindi", generated=True, english=ErrorKind.UNKNOWN)
    result = run(tmp_path, FakeEngine([track]), FakeEngine([HINDI_AUTO]))
    assert languages(result) == ["hi.md", "en.md"]


def test_second_engine_must_translate_the_same_track(tmp_path: Path) -> None:
    other = make_track("hi", "Hindi", generated=False, english="from another track")
    result = run(
        tmp_path, FakeEngine([make_track("hi", "Hindi", generated=True)]), FakeEngine([other])
    )
    assert result.status is Status.PARTIAL


def test_broken_manual_english_falls_back_to_translation(tmp_path: Path) -> None:
    broken = make_track("en", "English", error=ErrorKind.EMPTY)
    result = run(tmp_path, FakeEngine([broken, HINDI_AUTO]))
    assert "Hello friends" in result.files[1].read_text("utf-8")


def test_second_engine_failing_is_not_fatal(tmp_path: Path) -> None:
    result = run(tmp_path, FakeEngine([HINDI_MANUAL]), FakeEngine(error=ErrorKind.NO_CAPTIONS))
    assert result.status is Status.PARTIAL


def test_google_is_the_last_choice(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        FakeEngine([HINDI_MANUAL]),
        translator=lambda _text, _language: segments("Google English"),
    )
    english = result.files[1].read_text("utf-8")
    assert 'transcript_source: "machine-translated"' in english
    assert "Google English" in english


def test_google_gets_the_original_language(tmp_path: Path) -> None:
    seen: list[str] = []

    def translate(text: tuple[Segment, ...], language: str) -> tuple[Segment, ...]:
        seen.append(language)
        return segments("English")

    result = run(tmp_path, FakeEngine([HINDI_MANUAL]), translator=translate)
    english = result.files[1].read_text("utf-8")
    assert seen == ["hi"]
    assert 'translated_by: "google"' in english
    assert "translated by Google Translate from Hindi" in english


def test_google_refusal_is_reported_and_not_an_ip_block(tmp_path: Path) -> None:
    def refuse(_text: tuple[Segment, ...], _language: str) -> tuple[Segment, ...]:
        raise FetchError(ErrorKind.TRANSLATOR, "HTTP 429")

    result = run(tmp_path, FakeEngine([HINDI_MANUAL]), translator=refuse)
    assert result.status is Status.PARTIAL
    assert result.google_refused
    assert not result.blocked
    assert "Google Translate isn't answering" in result.message
    assert languages(result) == ["hi.md"]


def test_google_switched_off_is_not_asked(tmp_path: Path) -> None:
    def never(_text: tuple[Segment, ...], _language: str) -> tuple[Segment, ...]:
        raise AssertionError("Google was asked")

    result = run(tmp_path, FakeEngine([HINDI_MANUAL]))
    assert result.message == "English translation not available for this video."
    services = Services(make_meta, (FakeEngine([HINDI_MANUAL]),), lambda: NOW, translator=never)
    options = replace(BatchOptions(tmp_path / "off"), use_google_translation=False)
    assert process_video(ID, options, services).status is Status.PARTIAL


def test_blocked_original_download_for_google_is_a_real_block(tmp_path: Path) -> None:
    """Rerun with the original saved: its text comes from YouTube just for Google."""
    run(tmp_path, FakeEngine([HINDI_MANUAL]), save_english=False)
    blocked = make_track("hi", "Hindi", error=ErrorKind.BLOCKED)
    result = run(tmp_path, FakeEngine([blocked]), translator=lambda _t, _l: segments("never"))
    assert result.blocked
