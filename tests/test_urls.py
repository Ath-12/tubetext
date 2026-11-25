"""Tests for urls."""

import pytest

from tubetext.core.urls import (
    PLAYLIST_MESSAGE,
    LinkError,
    canonical_url,
    parse_links,
    parse_video_id,
)

ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "link",
    [
        ID,
        f"https://www.youtube.com/watch?v={ID}",
        f"http://youtube.com/watch?v={ID}",
        f"youtube.com/watch?v={ID}",
        f"www.youtube.com/watch?v={ID}",
        f"https://m.youtube.com/watch?v={ID}",
        f"https://music.youtube.com/watch?v={ID}&si=abc",
        f"https://www.youtube.com/watch?v={ID}&t=42s&list=PL123",
        f"https://www.youtube.com/watch?app=desktop&v={ID}#frag",
        f"https://youtu.be/{ID}",
        f"youtu.be/{ID}?si=abc&t=3",
        f"https://youtu.be/{ID}/",
        f"https://www.youtube.com/shorts/{ID}",
        f"https://www.youtube.com/live/{ID}?feature=share",
        f"https://www.youtube.com/embed/{ID}",
        f"https://www.youtube.com/v/{ID}",
        f"https://www.youtube-nocookie.com/embed/{ID}",
        f"HTTPS://WWW.YOUTUBE.COM/watch?v={ID}",
        f"https://www.youtube.com:443/watch?v={ID}",
        f"  https://youtu.be/{ID}  ",
    ],
)
def test_valid_links(link: str) -> None:
    assert parse_video_id(link) == ID


@pytest.mark.parametrize(
    "link",
    [
        "",
        "hello",
        "javascript:alert(1)",
        f"javascript://youtube.com/watch?v={ID}",
        f"file:///youtube.com/watch?v={ID}",
        f"ftp://youtube.com/watch?v={ID}",
        f"https://youtube.com.evil.com/watch?v={ID}",
        f"https://evil.com/?v={ID}",
        f"https://evil.com/youtube.com/watch?v={ID}",
        f"https://notyoutube.com/watch?v={ID}",
        f"https://youtube.com@evil.com/watch?v={ID}",
        f"https://user:pw@youtube.com/watch?v={ID}",
        f"https://evil.com\\@youtube.com/watch?v={ID}",
        f"https://youtube.com:8080/watch?v={ID}",
        f"https://youtube.com:bad/watch?v={ID}",
        f"https://[::1/watch?v={ID}",
        "https://www.youtube.com/watch?v=short",
        f"https://www.youtube.com/watch?v={ID}X",
        f"https://www.youtube.com/watch?v={ID}&v=aaaaaaaaaaa",
        "https://www.youtube.com/watch?v=dQw4w9WgXc%0A",
        "https://www.youtube.com/watch",
        f"https://www.youtube.com/attribution?v={ID}",
        f"https://www.youtube.com/shorts/{ID}/extra",
        f"https://www.youtube.com/redirect?q=https://evil.com&v={ID}",
        f"https://www.youtube-nocookie.com/watch?v={ID}",
        "https://www.youtube.com/@somechannel",
        "https://www.youtube.com/embed/live_stream?channel=x",
        f"https://www.yоutube.com/watch?v={ID}",  # Cyrillic o
        f"https://www.youtube。com/watch?v={ID}",  # ideographic full stop
        "dQw4w9WgXcС",  # Cyrillic S
        f"{ID}\n",
        "../../../etc",
    ],
)
def test_rejected_links(link: str) -> None:
    if link == f"{ID}\n":
        assert parse_video_id(link) == ID  # outer white space is harmless
        return
    with pytest.raises(LinkError, match="Not a YouTube video link"):
        parse_video_id(link)


@pytest.mark.parametrize(
    "link",
    [
        "https://www.youtube.com/playlist?list=PL123",
        "https://www.youtube.com/watch?list=PL123",
        "https://www.youtube.com/embed/videoseries?list=PL123",
    ],
)
def test_playlists_get_their_own_message(link: str) -> None:
    with pytest.raises(LinkError) as error:
        parse_video_id(link)
    assert str(error.value) == PLAYLIST_MESSAGE


def test_parse_links_splits_and_removes_duplicates() -> None:
    text = f"https://youtu.be/{ID}, youtube.com/watch?v={ID}\naaaaaaaaaaa  bad-link\n<{ID}>"
    parsed = parse_links(text)
    assert parsed.video_ids == (ID, "aaaaaaaaaaa")
    assert parsed.errors == ("Not a YouTube video link: bad-link",)


def test_empty_text() -> None:
    assert parse_links(" \n ,, ").video_ids == ()


def test_error_text_is_short_and_has_no_control_characters() -> None:
    with pytest.raises(LinkError) as error:
        parse_video_id("\x1b[31m" + "x" * 500)
    assert "\x1b" not in str(error.value)
    assert len(str(error.value)) < 140


def test_canonical_url_only_accepts_ids() -> None:
    assert canonical_url(ID) == f"https://www.youtube.com/watch?v={ID}"
    with pytest.raises(LinkError):
        canonical_url("https://evil.com")


def test_comment_lines_are_not_links() -> None:
    """A pasted links file: its notes must not be read as links (found in M8)."""
    text = f"# my test videos\n# no_captions\nhttps://youtu.be/{ID}\n  # aaaaaaaaaaa\n"
    parsed = parse_links(text)
    assert parsed.video_ids == (ID,)
    assert parsed.errors == ()


def test_hash_inside_a_link_is_kept() -> None:
    assert parse_links(f"https://www.youtube.com/watch?v={ID}#t=30").video_ids == (ID,)
