"""Commands that start with a word instead of a link, such as ``tubetext sync``."""

import argparse
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from tubetext import services
from tubetext.console import (
    EXIT_BAD_INPUT,
    EXIT_OK,
    EXIT_SOME_FAILED,
    allow_any_character,
    complain,
    print_event,
    print_summary,
)
from tubetext.core import config
from tubetext.core.config import Settings, SettingsError
from tubetext.core.convert import NOT_OURS, ONLY_TEXT, clean_copies
from tubetext.core.doctor import State, examine, report
from tubetext.core.files import FileSafetyError
from tubetext.core.formatters import timestamp
from tubetext.core.inbox import Inbox, InboxError, SyncPlan, summary, sync
from tubetext.core.library import QUOTES, Library, LibraryError, excerpt
from tubetext.core.models import BatchResult, Status
from tubetext.core.pack import (
    DEFAULT_SIZE,
    LANGUAGES,
    MIN_SIZE,
    PackOptions,
    choose_files,
    make_pack,
)
from tubetext.core.pairs import make_pairs
from tubetext.core.pipeline import BatchOptions, Services
from tubetext.core.recordings import CANNOT_READ, CONSENT, transcribe
from tubetext.core.runner import BusyError
from tubetext.core.speech import NOT_INSTALLED, Progress, is_installed, language_code
from tubetext.core.speech_models import (
    MODELS,
    ModelSession,
    SpeechError,
    download,
    is_there,
    megabytes,
    model_folder,
)
from tubetext.core.tokens import about
from tubetext.core.urls import parse_links
from tubetext.words import BEING_UPDATED, answer, files, videos, when

_log = logging.getLogger("tubetext.commands")
MOST_RESULTS = 200
PROGRESS_SECONDS = 3.0
BESIDE = {"clean", "pair", "pack"}  # these write next to the files that the user names
ServicesFactory = Callable[[Settings], Services]


@dataclass(frozen=True)
class Session:
    """What every command needs."""

    settings: Settings
    options: BatchOptions
    state: Path
    make_services: ServicesFactory


def main(argv: Sequence[str], make_services: ServicesFactory) -> int:
    """Run one command and return the exit code."""
    describe, run = COMMANDS[argv[0]]
    parser = argparse.ArgumentParser(prog=f"tubetext {argv[0]}")
    describe(parser)
    arguments = parser.parse_args(argv[1:])
    allow_any_character()
    config.start_logging(config.log_path())
    _log.info("command: %s", argv[0])
    try:
        settings = config.read_settings(config.config_path())
    except SettingsError as error:
        if argv[0] != "doctor":  # it says itself what is wrong with them
            return _refuse(error, EXIT_BAD_INPUT)
        settings = Settings()
    demo = services.demo_enabled()
    options = services.saved_options(settings, demo)
    if demo:
        where = "" if argv[0] in BESIDE else f" Files go to {options.folder}"
        complain(f"DEMO MODE: made-up videos, nothing is downloaded.{where}")
    session = Session(settings, options, services.state_folder(demo), make_services)
    try:
        return run(arguments, session)
    except (BusyError, InboxError) as error:
        return _refuse(error, EXIT_SOME_FAILED)
    except FileSafetyError as error:
        return _refuse(error, EXIT_BAD_INPUT)
    except KeyboardInterrupt:
        print("Stopped.")
        return EXIT_SOME_FAILED


def _refuse(error: Exception, code: int) -> int:
    """Tell the user, and the log for runs without a console."""
    _log.warning("%s", error)
    complain(str(error))
    return code


# ---- sync


def _describe_sync(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Get what is new in the playlists of your inbox. Uses the folder and the choices "
        "you made in the window."
    )
    parser.add_argument(
        "--retry",
        action="store_true",
        help="also try all videos again now that failed before",
    )


def _sync(arguments: argparse.Namespace, session: Session) -> int:
    inbox = _open_inbox(session)
    if not inbox.playlists:
        empty = InboxError("Your inbox is empty. Add a playlist first: tubetext inbox add URL")
        return _refuse(empty, EXIT_BAD_INPUT)
    batch_services = session.make_services(session.settings)
    try:
        report = sync(
            inbox,
            session.options,
            batch_services,
            print_event,
            session.state,
            session.settings.max_batch,
            on_plan=_print_plan,
            retry=arguments.retry,
        )
    finally:
        batch_services.close()
    for error in report.errors:
        _log.warning("sync: %s", error)
        complain(error)
    saved = sum(result.status is Status.SAVED for result in report.batch.results)
    _log.info("sync: %d saved. %s", saved, summary(report))
    if report.batch != BatchResult():
        print_summary(report.batch, 0, session.options.folder)
    if text := summary(report):
        print(text)
    failed = any(result.status is Status.FAILED for result in report.batch.results)
    complete = not failed and not report.errors and not report.batch.not_processed
    return EXIT_OK if complete else EXIT_SOME_FAILED


def _print_plan(plan: SyncPlan) -> None:
    if plan.jobs:
        print(f"{videos(len(plan.jobs))} to get.")


# ---- inbox


def _describe_inbox(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Show, add or remove the playlists that 'tubetext sync' looks at. "
        "Without an action, the inbox is shown."
    )
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    for name, text in (
        ("add", "remember playlists"),
        ("remove", "forget playlists; their files are kept"),
    ):
        action = actions.add_parser(name, help=text, description=text)
        action.add_argument("links", nargs="+", metavar="URL", help="link to a playlist")


def _inbox(arguments: argparse.Namespace, session: Session) -> int:
    inbox = _open_inbox(session)
    if arguments.action is None:
        for item in inbox.playlists:
            print(f"{item.title or '(name not known yet)'}")
            print(f"  https://www.youtube.com/playlist?list={item.playlist_id}")
            print(f"  Last sync: {when(item.synced)}")
        if not inbox.playlists:
            print("Your inbox is empty. Add a playlist: tubetext inbox add URL")
        return EXIT_OK
    parsed = parse_links("\n".join(arguments.links), whole_playlists=True)
    problems = list(parsed.errors)
    problems += [f"Not a playlist: {video_id}" for video_id in parsed.video_ids]
    for playlist_id in parsed.playlist_ids:
        try:
            if arguments.action == "add":
                inbox.add(playlist_id)
                print(f"Added: {playlist_id}")
            else:
                inbox.remove(playlist_id)
                print(f"Removed: {playlist_id}. Its files were kept.")
        except InboxError as error:
            problems.append(f"{playlist_id}: {error}")
    for problem in problems:
        complain(problem)
    return EXIT_BAD_INPUT if problems else EXIT_OK


def _open_inbox(session: Session) -> Inbox:
    inbox = Inbox(session.state)
    if inbox.notice:
        complain(inbox.notice)
    return inbox


# ---- clean


def _describe_clean(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Make clean copies of transcripts you saved earlier: longer paragraphs with one "
        "timestamp each. The copies go next to the files, which stay as they are. "
        "Nothing is downloaded."
    )
    parser.add_argument(
        "paths", nargs="+", type=Path, metavar="PATH", help="a saved file, or a folder with them"
    )
    parser.add_argument(
        "--force", action="store_true", help="make another copy where there is one already"
    )


def _clean(arguments: argparse.Namespace, _session: Session) -> int:
    paths = _existing(arguments.paths)
    if not paths:
        return EXIT_BAD_INPUT
    made = passed = 0
    failed = len(arguments.paths) - len(paths)
    for result in clean_copies(paths, another=arguments.force):
        if result.copy is not None:
            made += 1
            print(f"Saved: {result.copy}")
        elif result.failed or result.reason in {NOT_OURS, ONLY_TEXT}:
            failed += 1
            complain(f"{result.source}: {result.reason}")
        else:
            passed += 1
    if not made + passed + failed:
        complain("No transcripts saved by TubeText were found there.")
        return EXIT_BAD_INPUT
    print(f"{made} clean {'copy' if made == 1 else 'copies'} made.")
    if passed:
        print(f"{passed} already in clean style or with a clean copy.")
    return EXIT_SOME_FAILED if failed else EXIT_OK


# ---- pair


def _describe_pair(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Put the original and its English version side by side in a new file, for every video "
        "in a folder that has both. The files stay as they are. Nothing is downloaded."
    )
    parser.add_argument(
        "folders", nargs="+", type=Path, metavar="FOLDER", help="a folder with saved files"
    )
    parser.add_argument("-f", "--format", choices=("md", "txt"), default="md", help="default: md")
    parser.add_argument(
        "--force", action="store_true", help="make another file where there is one already"
    )


def _pair(arguments: argparse.Namespace, _session: Session) -> int:
    folders = _existing(arguments.folders)
    if not folders:
        return EXIT_BAD_INPUT
    made = passed = 0
    failed = len(arguments.folders) - len(folders)
    for result in make_pairs(folders, arguments.format, another=arguments.force):
        if result.file is not None:
            made += 1
            print(f"Saved: {result.file}")
        elif result.failed:
            failed += 1
            complain(f"{result.original}: {result.reason}")
        else:
            passed += 1
    if not made + passed + failed:
        complain("No video with an original and an English version was found there.")
        return EXIT_BAD_INPUT
    print(f"{made} side-by-side {'file' if made == 1 else 'files'} made.")
    if passed:
        print(f"{passed} there already.")
    return EXIT_SOME_FAILED if failed else EXIT_OK


# ---- pack


def _describe_pack(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Put many saved transcripts into one file for Claude, ChatGPT, NotebookLM or another "
        "AI, with a list of contents and a link for every video. Nothing is downloaded, and "
        "the transcripts stay as they are."
    )
    parser.add_argument(
        "paths", nargs="+", type=Path, metavar="PATH", help="saved files, or folders with them"
    )
    parser.add_argument("-o", "--out", type=Path, metavar="DIR", help="folder for the new file")
    parser.add_argument("--name", help="name of the pack (default: the name of the folder)")
    parser.add_argument(
        "--size",
        type=_pack_size,
        default=DEFAULT_SIZE,
        metavar="TOKENS",
        help="begin a new file after about this many tokens, e.g. 50000 or 50k; 0: one file "
        f"(default: {DEFAULT_SIZE:,})",
    )
    parser.add_argument(
        "--language",
        choices=LANGUAGES,
        default="english",
        help="english: the English version if there is one (default); original; or both",
    )
    parser.add_argument("--no-timestamps", action="store_true", help="leave out the times")


def _pack_size(text: str) -> int:
    match = re.fullmatch(r"(\d{1,9})(k?)", text.strip().lower())
    if match is None:
        raise argparse.ArgumentTypeError("write a number such as 50000 or 50k")
    size = int(match[1]) * (1000 if match[2] else 1)
    if 0 < size < MIN_SIZE:
        raise argparse.ArgumentTypeError(f"at least {MIN_SIZE:,}, or 0 for one file")
    return size


def _existing(paths: Sequence[Path]) -> list[Path]:
    """Return the files and folders that exist, and tell the user about the others."""
    for path in paths:
        if not path.exists():
            complain(f"{path}: There is no such file or folder.")
    return [path for path in paths if path.exists()]


def _pack(arguments: argparse.Namespace, _session: Session) -> int:
    if len(_existing(arguments.paths)) < len(arguments.paths):
        return EXIT_BAD_INPUT
    first: Path = arguments.paths[0].resolve()
    home = first if first.is_dir() else first.parent
    options = PackOptions(
        name=arguments.name or home.name or "Transcripts",
        size=arguments.size,
        language=arguments.language,
        timestamps=not arguments.no_timestamps,
    )
    try:
        pack = make_pack(
            choose_files(arguments.paths, arguments.language), arguments.out or home, options
        )
    except ValueError:
        complain("No transcripts saved by TubeText were found there.")
        return EXIT_BAD_INPUT
    except FileSafetyError as error:
        return _refuse(error, EXIT_SOME_FAILED)
    for path in pack.unreadable:
        complain(f"{path}: Left out, because no transcript can be read from it.")
    for path, tokens in zip(pack.files, pack.tokens, strict=True):
        print(f"Saved: {path} ({about(tokens)} tokens)")
    count = "1 transcript" if pack.transcripts == 1 else f"{pack.transcripts} transcripts"
    print(f"{count} packed. The number of tokens is an estimate.")
    if pack.unsure:
        print("For Hindi and other scripts than Latin, the real number can be half or double.")
    return EXIT_SOME_FAILED if pack.unreadable else EXIT_OK


# ---- search


def _describe_search(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Find words in everything you saved, with a link to the moment they are said. "
        "Nothing is downloaded. The search works on your computer only."
    )
    parser.add_argument(
        "words",
        nargs="*",
        metavar="WORD",
        help='words to find, in any order; "in quotes" they must follow each other',
    )
    parser.add_argument(
        "-o", "--folder", type=Path, metavar="DIR", help="search here instead of in your folder"
    )
    parser.add_argument(
        "-n", type=_count, default=10, metavar="NUMBER", help="show at most so many (default: 10)"
    )
    parser.add_argument(
        "--rebuild", action="store_true", help="read all files again before the search"
    )


def _count(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 0 < int(text) <= MOST_RESULTS:
        raise argparse.ArgumentTypeError(f"write a number from 1 to {MOST_RESULTS}")
    return int(text)


def _search(arguments: argparse.Namespace, session: Session) -> int:
    # The shell has taken the quotes away: "water cycle" arrives as one word with a space.
    question = " ".join(
        f'"{word}"' if len(word.split()) > 1 and not set(word) & QUOTES else word
        for word in arguments.words
    )
    if not arguments.rebuild and not question.strip():
        complain("Write what to search for, for example: tubetext search water cycle")
        return EXIT_BAD_INPUT
    folder: Path = arguments.folder or session.options.folder
    try:
        with Library(session.state, folder) as library:
            if arguments.rebuild:
                library.forget()
            changes = library.update(_say_progress())
            if changes.unreadable:
                complain(f"No text could be read from {files(changes.unreadable)}.")
            if not changes.complete:
                complain(BEING_UPDATED)
            if not question.strip():
                print(f"{videos(changes.videos)} can be searched.")
                return EXIT_OK
            found = library.search(question, arguments.n)
    except LibraryError as error:
        return _refuse(error, EXIT_BAD_INPUT)
    for number, hit in enumerate(found.hits, start=1):
        moment = f"[{timestamp(hit.start, hit.start >= 3600)}] " if hit.start is not None else ""
        print(f"{number}. {hit.entry.title} ({hit.entry.language_name or hit.entry.language})")
        if not hit.is_title:
            print(f"   {moment}{excerpt(hit, 220)[0]}")
        if hit.url:
            print(f"   {hit.url}")
        print(f"   {hit.entry.path}\n")
    print(answer(found, changes.videos))
    if not found.hits and any(len(word.split()) > 1 for word in arguments.words):
        print("Words in quotes must follow each other. Without quotes they can stand anywhere.")
    return EXIT_OK if found.hits else EXIT_SOME_FAILED


def _say_progress() -> Callable[[int, int], None]:
    """Report on a long update every few seconds."""
    last = time.monotonic()

    def report(done: int, count: int) -> None:
        nonlocal last
        if time.monotonic() - last > PROGRESS_SECONDS:
            last = time.monotonic()
            print(f"Reading your files: {done} of {count}", flush=True)

    return report


# ---- doctor


def _describe_doctor(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Look at the versions, your folder, the search index and the last failures, and say "
        "what to do. Nothing is sent over the internet."
    )
    parser.add_argument(
        "--online", action="store_true", help="also send one single request to YouTube"
    )


def _doctor(arguments: argparse.Namespace, session: Session) -> int:
    demo = services.demo_enabled()
    checks = list(examine(services.doctor_place(session.options.folder, demo)))
    if arguments.online:
        checks.append(services.ask_youtube(demo))
    print(report(checks))
    if not arguments.online:
        print("\nNo request was sent. To ask YouTube once: tubetext doctor --online")
    return EXIT_SOME_FAILED if any(c.state is State.PROBLEM for c in checks) else EXIT_OK


# ---- transcribe


def _describe_transcribe(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Turn sound or video files on your disk into transcripts. It works on this computer: no "
        "sound is sent anywhere. The first time, a speech model has to be downloaded; you are "
        f"asked before. It may take as long as the recording, or longer. {CONSENT}"
    )
    parser.add_argument("paths", nargs="+", type=Path, metavar="FILE")
    parser.add_argument(
        "-l",
        "--language",
        type=_language,
        metavar="LANGUAGE",
        help="the language spoken, such as hi or Hindi (default: find it out)",
    )
    parser.add_argument(
        "-o", "--out", type=Path, metavar="DIR", help="save here instead of in your folder"
    )
    sizes = "; ".join(
        f"{model.name}: {megabytes(model.size)}, {model.about}" for model in MODELS.values()
    )
    parser.add_argument(
        "--model", choices=list(MODELS), help=f"{sizes} (default: the last one used, or small)"
    )
    parser.add_argument(
        "--model-folder",
        type=Path,
        metavar="DIR",
        help="where speech models are kept, for example on another drive; it is remembered",
    )
    parser.add_argument(
        "--download-model", action="store_true", help="download the model without asking"
    )
    parser.add_argument(
        "--force", action="store_true", help="transcribe again even if the file already exists"
    )


def _language(text: str) -> str:
    code = language_code(text)
    if code is None:
        raise argparse.ArgumentTypeError(
            f"unknown language: {text}. Write hi or Hindi, for example"
        )
    return code


def _transcribe(arguments: argparse.Namespace, session: Session) -> int:
    settings = replace(
        session.settings,
        speech_model=arguments.model or session.settings.speech_model,
        speech_model_folder=(
            str(arguments.model_folder.absolute())
            if arguments.model_folder
            else session.settings.speech_model_folder
        ),
    )
    if not any(path.is_file() for path in arguments.paths):  # before a big download
        for path in arguments.paths:
            complain(f"{path.name}: {CANNOT_READ}")
        return EXIT_SOME_FAILED
    try:
        if not services.demo_enabled():
            _prepare_model(settings, sure=arguments.download_model)
    except SpeechError as error:
        return _refuse(error, EXIT_BAD_INPUT)
    print(CONSENT)
    recognizer = services.make_recognizer(settings)
    options = replace(session.options, force=arguments.force)
    if arguments.out:
        options = replace(
            options, folder=services.output_folder(arguments.out, services.demo_enabled())
        )
    failed = False
    for path in arguments.paths:
        print(f"{path.name}: working. Press Ctrl+C to stop.", flush=True)
        result = transcribe(
            path,
            options,
            recognizer,
            lambda: datetime.now().astimezone(),
            _say_time(),
            language=arguments.language,
        )
        failed = failed or result.status is Status.FAILED
        if result.message:
            (complain if result.status is Status.FAILED else print)(
                f"{path.name}: {result.message}"
            )
        for file in result.files:
            print(f"{result.status.value.capitalize()}: {file}")
    return EXIT_SOME_FAILED if failed else EXIT_OK


def _prepare_model(settings: Settings, *, sure: bool) -> None:
    """Make sure that the model is there. It is only downloaded after a clear yes."""
    if not is_installed():
        raise SpeechError(NOT_INSTALLED)
    model, root = MODELS[settings.speech_model], config.speech_model_folder(settings)
    if is_there(root, model):
        _remember_model(settings)
        return
    print(
        f"The speech model '{model.name}' ({model.about}) is needed once.\n"
        f"  Size: {megabytes(model.size)}\n"
        f"  From: https://huggingface.co/{model.repository}\n"
        f"  To:   {model_folder(root, model)}\n"
        "Another size: --model. Another place, also on another drive: --model-folder."
    )
    if not sure and not _says_yes("Download it now? [y/N] "):
        raise SpeechError("Nothing was downloaded. To agree beforehand, use --download-model.")
    last, remembered = time.monotonic(), False

    def report(done: int, whole: int) -> None:
        nonlocal last, remembered
        if not remembered:  # the folder was accepted; after a break it goes on in the same place
            _remember_model(settings)
            remembered = True
        if time.monotonic() - last > PROGRESS_SECONDS:
            last = time.monotonic()
            print(f"  {megabytes(done)} of {megabytes(whole)}", flush=True)

    with ModelSession() as network:
        download(root, model, network, report, threading.Event())
    _remember_model(settings)
    print("The speech model is ready.")


def _remember_model(settings: Settings) -> None:
    """Store the model and its folder, and leave everything else as it is by now."""
    path = config.config_path()
    try:
        now = config.read_settings(path)
    except SettingsError:
        _log.warning("the model can't be remembered", exc_info=True)
        return
    new = replace(
        now, speech_model=settings.speech_model, speech_model_folder=settings.speech_model_folder
    )
    if new != now:
        config.save_settings(new, path)


def _says_yes(question: str) -> bool:
    print(question, end="", flush=True)
    answer = sys.stdin.readline() if sys.stdin is not None else ""
    if not answer:  # nobody is there to answer
        print()
    return answer.strip().lower() in {"y", "yes"}


def _say_time() -> Progress:
    """Report every few seconds how far a recording is."""
    last = time.monotonic()

    def report(done: float, whole: float | None) -> None:
        nonlocal last
        if time.monotonic() - last > PROGRESS_SECONDS:
            last = time.monotonic()
            hours = max(done, whole or 0) >= 3600
            of = f" of {timestamp(int(whole), hours)}" if whole else ""
            print(f"  {timestamp(int(done), hours)}{of}", flush=True)

    return report


Describe = Callable[[argparse.ArgumentParser], None]
Run = Callable[[argparse.Namespace, Session], int]
COMMANDS: dict[str, tuple[Describe, Run]] = {
    "sync": (_describe_sync, _sync),
    "inbox": (_describe_inbox, _inbox),
    "clean": (_describe_clean, _clean),
    "pair": (_describe_pair, _pair),
    "pack": (_describe_pack, _pack),
    "search": (_describe_search, _search),
    "transcribe": (_describe_transcribe, _transcribe),
    "doctor": (_describe_doctor, _doctor),
}
