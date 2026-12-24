"""Security tests: the rules of SECURITY.md, checked end to end."""

import ast
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests

from tests.conftest import ID, NOW, FakeEngine, make_meta, make_track, segments
from tubetext import cli
from tubetext.core.config import Settings
from tubetext.core.engines import EngineA
from tubetext.core.errors import FetchError
from tubetext.core.files import FileSafetyError, build_path, check_inside
from tubetext.core.models import Segment, Status, Track, VideoJob, VideoMeta
from tubetext.core.network import YouTubeSession
from tubetext.core.pipeline import BatchOptions, Services, process_video
from tubetext.core.urls import LinkError, canonical_url, is_video_id, parse_links
from tubetext.core.ytdlp import YtDlpClient

SOURCE = Path(__file__).parent.parent / "src" / "tubetext"
EVIL_LINKS = [
    "javascript:alert(1)",
    "file:///C:/Windows/win.ini",
    f"https://youtube.com.evil.com/watch?v={ID}",
    f"https://evil.com/?v={ID}",
    f"https://evil.com/youtube.com/watch?v={ID}",
    f"https://youtube.com@evil.com/watch?v={ID}",
    "https://www.youtube.com/redirect?q=https://evil.com",
    "ftp://youtube.com/x",
    "https://youtube.com:8080/watch?v=" + ID,
    "\\\\server\\share\\x",
]


# ---- S2: nothing but a video ID reaches the engines


class Recorder(FakeEngine):
    """An engine that records exactly what it was given."""

    def list_tracks(self, video_id: str) -> tuple[Track, ...]:
        self.calls.append(video_id)
        return (make_track("en", "English"),)


def test_bad_links_never_reach_the_engines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Recorder()
    asked_for_details: list[str] = []

    def metadata(video_id: str) -> VideoMeta:
        asked_for_details.append(video_id)
        return make_meta(video_id)

    def factory(_settings: Settings) -> Services:
        return Services(metadata, (engine,), lambda: NOW, wait=lambda *_: None)

    monkeypatch.setattr(cli, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli, "log_path", lambda: tmp_path / "log" / "tubetext.log")
    links = [*EVIL_LINKS, f"https://youtu.be/{ID}?si=x"]
    assert cli.main([*links, "-o", str(tmp_path / "out")], factory) == 1
    assert engine.calls == [ID]
    assert asked_for_details == [ID]
    _close_log()


def test_ytdlp_only_ever_gets_the_rebuilt_address() -> None:
    seen: list[str] = []

    class Fake:
        def extract_info(self, url: str, download: bool) -> Any:
            seen.append(url)
            return {"id": ID, "extractor_key": "Youtube", "title": "T"}

    client = YtDlpClient()
    client._ydl = Fake()
    client.info(ID)
    assert seen == [f"https://www.youtube.com/watch?v={ID}"]


@pytest.mark.parametrize("bad", ["", "../../etc", f"https://evil.com/?v={ID}", ID + "x"])
def test_ytdlp_refuses_anything_but_an_id(bad: str) -> None:
    client = YtDlpClient()
    client._ydl = object()  # would fail if it were ever used
    with pytest.raises(Exception, match="video ID"):
        client.info(bad)


def test_ytdlp_refuses_answers_for_other_sites() -> None:
    class Generic:
        def extract_info(self, url: str, download: bool) -> Any:
            return {"id": ID, "extractor_key": "Generic", "title": "T"}

    client = YtDlpClient()
    client._ydl = Generic()
    with pytest.raises(FetchError):
        client.info(ID)


def test_engine_a_gets_the_bare_id(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = EngineA(requests.Session())
    seen: list[str] = []
    monkeypatch.setattr(engine._api, "list", lambda video_id: seen.append(video_id) or [])
    with pytest.raises(FetchError):
        engine.list_tracks(ID)
    assert seen == [ID]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.com/",
        "http://www.youtube.com/",
        "https://translate.google.com/",
        "https://www.youtube.com.evil.com/",
        "https://user@www.youtube.com/",
    ],
)
def test_our_session_only_talks_to_youtube(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        requests.Session, "send", lambda _self, request, **_kw: sent.append(request.url)
    )
    with pytest.raises(FetchError):
        YouTubeSession().get(url)
    assert sent == []


def test_redirects_are_checked_too(monkeypatch: pytest.MonkeyPatch) -> None:
    session = YouTubeSession()
    prepared = requests.Request("GET", "https://evil.com/after-redirect").prepare()
    monkeypatch.setattr(requests.Session, "send", lambda *_args, **_kw: pytest.fail("sent"))
    with pytest.raises(FetchError):
        session.send(prepared)


# ---- S4: files only inside the chosen folder


HOSTILE_TITLES = [
    "../../../../Windows/System32/evil",
    "..\\..\\..\\evil",
    "C:\\Windows\\evil",
    "\\\\server\\share\\evil",
    "CON",
    "nul.txt",
    "evil\u202e\u202dgpj.exe",
    "\x00\x1b[31m",
    "/" * 300,
    "a" * 1000,
]


@pytest.mark.parametrize("title", HOSTILE_TITLES)
def test_hostile_titles_stay_in_the_folder(tmp_path: Path, title: str) -> None:
    folder = tmp_path / "out"
    services = Services(
        lambda video_id: replace(make_meta(video_id), title=title),
        (FakeEngine([make_track("hi", "Hindi", generated=True, english="Hi")]),),
        lambda: NOW,
    )
    result = process_video(ID, BatchOptions(folder), services)
    assert result.status is Status.SAVED
    assert len(result.files) == 2
    for path in result.files:
        assert path.parent == folder.resolve()
        assert path.name.endswith((f"[{ID}].hi.md", f"[{ID}].en.md"))
        assert "\u202e" not in path.name
    assert sorted(path.name for path in tmp_path.rglob("*")) == sorted(
        [path.name for path in result.files] + ["out"]
    )


def test_bad_ids_and_languages_cannot_build_paths(tmp_path: Path) -> None:
    with pytest.raises(FileSafetyError):
        build_path(tmp_path, "T", "..\\..\\x", "en", "md")
    assert build_path(tmp_path, "T", ID, "..\\..\\x", "md").parent == tmp_path.resolve()
    with pytest.raises(FileSafetyError):
        check_inside(tmp_path / ".." / "x.md", tmp_path)


@pytest.mark.parametrize("folder", ["../outside", "../chosen-not", ".."])
def test_a_job_cannot_leave_the_chosen_folder(tmp_path: Path, folder: str) -> None:
    chosen = tmp_path / "chosen"
    engine = FakeEngine([make_track("en", "English")])
    services = Services(make_meta, (engine,), lambda: NOW)
    result = process_video(VideoJob(ID, chosen / folder), BatchOptions(chosen), services)
    assert result.status is Status.FAILED
    assert "outside the chosen folder" in result.message
    assert not result.used_network  # so it can't hide blocks in a row (S6)
    assert engine.calls == []
    assert list(tmp_path.rglob("*.md")) == []


def test_existing_files_are_never_overwritten(tmp_path: Path) -> None:
    services = Services(make_meta, (FakeEngine([make_track("en", "English")]),), lambda: NOW)
    first = process_video(ID, BatchOptions(tmp_path), services)
    original = first.files[0].read_bytes()
    for _ in range(3):
        process_video(ID, BatchOptions(tmp_path, force=True), services)
    assert first.files[0].read_bytes() == original
    assert len(list(tmp_path.iterdir())) == 4


# ---- S5: untrusted text can't change the file's structure


def test_title_cannot_create_front_matter(tmp_path: Path) -> None:
    evil = 'Hack"\n---\ntitle: fake\nvideo_url: "https://evil.com"\n---\n# Owned'
    services = Services(
        lambda video_id: replace(make_meta(video_id), title=evil, channel=evil),
        (FakeEngine([make_track("en", "English")]),),
        lambda: NOW,
    )
    text = process_video(ID, BatchOptions(tmp_path), services).files[0].read_text("utf-8")
    lines = text.split("\n")
    end = lines.index("---", 1)
    values = {}
    for line in lines[1:end]:
        key, value = line.split(": ", 1)
        values[key] = json.loads(value)
    assert values["video_url"] == f"https://www.youtube.com/watch?v={ID}"
    assert "\n" not in values["title"]
    assert lines.count("---") == 2
    assert [line for line in lines if line.startswith("# ")] == [f"# {values['title']}"]


def test_captions_cannot_inject_markdown(tmp_path: Path) -> None:
    attacks = [
        "# Heading",
        "## Another",
        "> quote",
        "---",
        "```",
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "![tracker](https://evil.com/pixel.png)",
        "[click](javascript:alert(1))",
        "[ref]: https://evil.com",
        "1. list",
        "- list",
        "| table |",
    ]
    track = Track(
        "en",
        "English",
        False,
        lambda: tuple(Segment(index * 40.0, text) for index, text in enumerate(attacks)),
    )
    services = Services(make_meta, (FakeEngine([track]),), lambda: NOW)
    options = BatchOptions(tmp_path, timestamps=False)
    text = process_video(ID, options, services).files[0].read_text("utf-8")
    body = text.split("## Transcript\n", 1)[1]
    for line in filter(None, body.split("\n")):
        assert line[0] not in "#>-`<|[", line
        assert not re.match(r"\d+[.)]", line), line  # "1\." is the escaped form
        assert not line.startswith("!["), line  # "!\[" is the escaped, harmless form
    assert "<script" not in text and "<img" not in text
    assert "](https://evil.com" not in text
    assert "](javascript:" not in text


def test_control_characters_are_removed(tmp_path: Path) -> None:
    track = make_track("en", "English", text="bell\x07 escape\x1b[2J null\x00 end")
    services = Services(make_meta, (FakeEngine([track]),), lambda: NOW)
    for file_format in ("md", "txt"):
        options = BatchOptions(tmp_path, file_format)
        data = process_video(ID, options, services).files[0].read_bytes()
        assert not any(byte < 32 and byte not in (10,) for byte in data)


def test_every_file_names_its_source(tmp_path: Path) -> None:
    services = Services(make_meta, (FakeEngine([make_track("en", "English")]),), lambda: NOW)
    for file_format in ("md", "txt"):
        path = process_video(ID, BatchOptions(tmp_path, file_format), services).files[0]
        assert f"https://www.youtube.com/watch?v={ID}" in path.read_text("utf-8-sig")


# ---- S3 and S1: no code execution, no secrets, no cookies


FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint", "input"}
FORBIDDEN_MODULES = {"pickle", "marshal", "shelve", "subprocess", "yaml", "dill"}
FORBIDDEN_ATTRIBUTES = {"system", "popen", "spawnl", "spawnv", "execv", "execl", "load_cookies"}
FORBIDDEN_TEXT = ("shell=True", "--cookies", "cookies_from_browser")
COOKIE_SETTING = re.compile(r'"cookie(?:file|sfrombrowser)":(?!\s*None\b)')


def _sources() -> list[Path]:
    files = sorted(SOURCE.rglob("*.py"))
    assert len(files) > 15
    return files


@pytest.mark.parametrize("path", _sources(), ids=lambda path: path.name)
def test_no_dangerous_code(path: Path) -> None:
    text = path.read_text("utf-8")
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{path.name}:{node.lineno}"
        if isinstance(node, ast.Attribute):
            assert node.attr not in FORBIDDEN_ATTRIBUTES, f"{path.name}:{node.lineno}"
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [alias.name for alias in node.names]
            module = getattr(node, "module", None) or ""
            for name in [module, *names]:
                assert name.split(".")[0] not in FORBIDDEN_MODULES, f"{path.name}:{node.lineno}"
    for snippet in FORBIDDEN_TEXT:
        assert snippet not in text, f"{path.name}: {snippet}"
    assert not COOKIE_SETTING.search(text), f"{path.name}: cookie settings must stay None"


def test_the_only_program_started_is_explorer() -> None:
    users = [path.name for path in _sources() if "startfile" in path.read_text("utf-8")]
    assert users == ["panel.py"]
    text = (SOURCE / "panel.py").read_text("utf-8")
    assert "not folder.is_dir()" in text


def test_ytdlp_never_reads_cookies_or_runs_programs() -> None:
    options = __import__("tubetext.core.ytdlp", fromlist=["options"]).options
    settings = options(object())
    assert settings["cookiefile"] is None
    assert settings["cookiesfrombrowser"] is None
    assert settings["js_runtimes"] == {}
    assert settings["remote_components"] == set()
    assert settings["postprocessors"] == []
    assert settings["allowed_extractors"] == ["youtube"]
    assert "external_downloader" not in settings
    assert "exec" not in settings


def test_no_secrets_or_personal_paths_in_the_repository() -> None:
    root = SOURCE.parent.parent
    tracked = [
        path
        for folder in ("src", "tests", ".github")
        for path in (root / folder).rglob("*")
        if path.is_file() and path.suffix in {".py", ".md", ".json", ".yml", ".toml", ".txt"}
    ]
    tracked += [path for path in root.glob("*.*") if path.suffix in {".md", ".toml"}]
    # Built from pieces, so this file doesn't match its own patterns.
    secrets = re.compile(
        "|".join(
            (
                "gh" + "p_[A-Za-z0-9]{20,}",
                "github" + "_pat_",
                "AK" + "IA[A-Z0-9]{16}",
                "PRIVATE" + " KEY-----",
                "@gm" + r"ail\.com",
                r"(?i:[a-z]:[\\/]+us" + r"ers[\\/]+(?!<)[a-z0-9])",  # a real user folder
            )
        )
    )
    for path in tracked:
        if path.name in {"PROMPTS.md", "PR_v0.1.0.md"} or "output" in path.parts:
            continue
        found = secrets.search(path.read_text("utf-8", errors="replace"))
        assert found is None, f"{path}: {found}"


def _close_log() -> None:
    logger = __import__("logging").getLogger("tubetext")
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    logger.propagate = True


def test_english_text_alone_is_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    words = "the words of the video"
    track = Track("hi", "Hindi", True, lambda: segments(words), lambda: segments(words))
    services = Services(make_meta, (FakeEngine([track]),), lambda: NOW)
    with caplog.at_level("DEBUG", "tubetext"):
        process_video(ID, BatchOptions(tmp_path), services)
    assert words not in caplog.text


# ---- S10: AI programs


def test_the_mcp_server_is_only_local() -> None:
    """It talks over standard input and output. Nothing in the source opens a port."""
    for path in SOURCE.rglob("*.py"):
        text = path.read_text("utf-8")
        for word in (
            "streamable",
            "sse_app",
            "uvicorn",
            "starlette",
            "socketserver",
            "http.server",
        ):
            assert word not in text, path.name
    server = (SOURCE / "mcp_server.py").read_text("utf-8")
    assert re.findall(r"\.run\((.*)\)", server) == ['transport="stdio"']


def test_no_tool_can_change_a_limit_or_the_folder() -> None:
    """The arguments of the tools are few, and none of them is a setting."""
    tree = ast.parse((SOURCE / "mcp_server.py").read_text("utf-8"))
    tools = {
        node.name: {argument.arg for argument in node.args.args}
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any("server.tool" in ast.unparse(decorator) for decorator in node.decorator_list)
    }
    assert tools == {
        "save_videos": {"links", "whole_playlist", "subfolder"},
        "sync_inbox": set(),
        "job_status": {"job_id"},
        "resume_job": {"job_id"},
        "stop_job": {"job_id"},
        "list_library": {"about", "page"},
        "search_library": {"query", "video", "limit"},
        "read_transcript": {"video", "page", "at_seconds", "language"},
    }


# ---- recordings


def test_only_the_settings_show_recordings_to_ai_programs() -> None:
    """S10. The library is opened in one place, and nothing in the server changes the choice."""
    tree = ast.parse((SOURCE / "agent.py").read_text("utf-8"))
    opened = [
        {word.arg: ast.unparse(word.value) for word in node.keywords}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "Library"
    ]
    assert opened == [{"recordings": "allowed"}]
    assert ast.unparse(tree).count("allowed = ") == 2
    assert ast.unparse(tree).count("allowed = self._settings().ai_can_read_recordings") == 1
    assert ast.unparse(tree).count("allowed = settings.ai_can_read_recordings") == 1
    users = {p.name for p in _sources() if "ai_can_read_recordings" in p.read_text("utf-8")}
    assert users == {"config.py", "agent.py", "gui.py"}  # the window stores it, the agent reads it
    assert Settings().ai_can_read_recordings is False


def test_only_speech_recognition_loads_a_library_by_name() -> None:
    """And only these names, which stand in the source."""
    users = [path.name for path in _sources() if "import_module" in path.read_text("utf-8")]
    assert users == ["speech.py"]
    names = re.findall(r'_library\("([^"]+)"\)', (SOURCE / "core" / "speech.py").read_text("utf-8"))
    assert sorted(set(names)) == ["av", "faster_whisper", "faster_whisper.vad", "numpy"]


def test_a_recording_id_never_becomes_a_link() -> None:
    source_id = "rec-0123456789ab"
    assert not is_video_id(source_id)
    with pytest.raises(LinkError):
        canonical_url(source_id)
    assert parse_links(source_id).video_ids == ()


# ---- S2, S4: who may use the network, and who may move or delete files

# Library, and the only files that may use it. All others for the network are forbidden.
NETWORK_USERS = {
    "requests": {"doctor.py", "engines.py", "google.py", "metadata.py", "network.py",
                 "speech_models.py"},
    "yt_dlp": {"ytdlp.py"},
    "youtube_transcript_api": {"engines.py"},
}  # fmt: skip
OTHER_NETWORK = {
    "urllib3", "http", "httpx", "aiohttp", "socket", "ssl", "ftplib", "smtplib", "websockets",
    "asyncio", "webbrowser", "xmlrpc", "socketserver", "telnetlib", "curl_cffi", "importlib",
}  # fmt: skip
IMPORTLIB_USERS = {"doctor.py", "speech.py", "speech_models.py"}  # versions and speech recognition
FILE_CHANGES = {"unlink", "rmdir", "rename", "write_text", "write_bytes", "rmtree", "symlink_to"}
FILE_CHANGERS = {
    "config.py", "doctor.py", "files.py", "inbox.py", "jobs.py", "library.py",
    "speech_models.py",
}  # fmt: skip
WRITERS = {("doctor.py", "xb"), ("files.py", "xb"), ("locks.py", "ab"), ("speech_models.py", "ab"),
           ("speech_models.py", "wb")}  # fmt: skip


def network_problems(name: str, tree: ast.AST) -> list[str]:
    """Return every way into the network that this file must not have."""
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if alias.name.startswith("urllib.request") or (top == "requests" and alias.asname):
                    problems.append(alias.name)
                if name not in NETWORK_USERS.get(top, {name}):
                    problems.append(alias.name)
                if top in OTHER_NETWORK and not (top == "importlib" and name in IMPORTLIB_USERS):
                    problems.append(alias.name)
        if isinstance(node, ast.ImportFrom):
            module, names = node.module or "", {alias.name for alias in node.names}
            top = module.split(".")[0]
            if module == "urllib.request" or (module == "urllib" and "request" in names):
                problems.append("urllib.request")
            if top in {"requests", *OTHER_NETWORK} or names & {"requests", "yt_dlp"}:
                problems.append(module)  # by another name it could not be followed
            if name not in NETWORK_USERS.get(top, {name}):
                problems.append(module)
        if isinstance(node, ast.Attribute) and node.attr == "urlopen" and name != "ytdlp.py":
            problems.append("urlopen")
        if isinstance(node, ast.Attribute) and ast.unparse(node).startswith("urllib."):
            problems.append(ast.unparse(node))
        if isinstance(node, ast.Call) and re.match(r"requests\.", ast.unparse(node.func)):
            problems.append(ast.unparse(node.func))  # always through a session that is locked
    return problems


def file_changes(name: str, tree: ast.AST) -> tuple[bool, set[tuple[str, str]], list[str]]:
    """Return whether a file moves or deletes files, how it opens files to write, and problems."""
    changes, modes, problems = False, set(), []
    names = {"remove", "unlink", "replace", "rename", "renames", "move", "truncate", "rmdir",
             "removedirs", "symlink", "open", "write"}  # fmt: skip
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            changes |= node.attr in FILE_CHANGES
            if ast.unparse(node.value) in {"os", "shutil"} and node.attr in names:
                problems.append(ast.unparse(node))
        if isinstance(node, ast.ImportFrom) and node.module in {"os", "shutil"}:
            problems.append(f"from {node.module}")
        if not isinstance(node, ast.Call):
            continue
        called = node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
        if isinstance(node.func, ast.Attribute) and called == "replace" and len(node.args) == 1:
            changes = True  # of a path: for a text there are two
        if called == "open":
            for part in [*node.args, *(word.value for word in node.keywords)]:
                for value in ast.walk(part):
                    text = value.value if isinstance(value, ast.Constant) else None
                    if isinstance(text, str) and re.fullmatch(r"[rwxab+t]{1,3}", text):
                        modes |= {(name, text)} if set(text) & set("wxa+") else set()
    return changes, modes, problems


def _trees() -> list[tuple[str, ast.Module]]:
    return [(path.name, ast.parse(path.read_text("utf-8"))) for path in _sources()]


def test_only_these_files_use_the_network() -> None:
    assert {name: found for name, tree in _trees() if (found := network_problems(name, tree))} == {}
    network = (SOURCE / "core" / "network.py").read_text("utf-8")
    assert "class LockedSession(requests.Session):" in network
    others = [path.name for path in _sources() if "(requests.Session)" in path.read_text("utf-8")]
    assert others == ["network.py"]


def test_only_these_files_move_or_delete_files() -> None:
    changers, writers = set(), set()
    for name, tree in _trees():
        changes, modes, problems = file_changes(name, tree)
        assert problems == [], name
        changers |= {name} if changes else set()
        writers |= modes
    assert changers == FILE_CHANGERS
    assert writers == WRITERS


@pytest.mark.parametrize(
    "code",
    [
        "from requests import get",
        "from requests import Session",
        "import requests as web",
        "import requests\nrequests.get('https://evil.example')",
        "import requests\nrequests.Session()",
        "import urllib.request",
        "from urllib import request",
        "import urllib\nurllib.request.urlopen('https://evil.example')",
        "from tubetext.core.network import requests as web",
        "import http.client",
        "from socket import socket",
    ],
)
def test_the_check_of_the_network_sees_this(code: str) -> None:
    for name in ("new.py", "engines.py", "ytdlp.py"):
        assert network_problems(name, ast.parse(code)), name


@pytest.mark.parametrize(
    "code",
    [
        "from os import remove",
        "import os\nos.replace(a, b)",
        "path.open('w')",
        "open(path, 'w')",
        "open(path, mode='a')",
        "path.replace(other)",
        "path.unlink()",
        "import shutil\nshutil.rmtree(path)",
    ],
)
def test_the_check_of_files_sees_this(code: str) -> None:
    changes, modes, problems = file_changes("new.py", ast.parse(code))
    assert changes or modes or problems


def test_a_sound_file_cannot_open_an_address() -> None:
    text = (SOURCE / "core" / "speech.py").read_text("utf-8")
    assert re.findall(r'"protocol_whitelist": *([^,}]+)', text) == ['"file"']
    assert re.findall(r'"format_whitelist": *([^,}]+)', text) == ["_FORMATS"]
    assert text.count("av.open(") == 1
