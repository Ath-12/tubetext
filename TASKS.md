# TASKS.md — build plan

Do milestones in order. A milestone is done only when all its checks pass and it's committed.
Tick boxes as you go (`- [x]`) so the user can see progress.

## Test videos (Atharva keeps the links in `test_links.local.txt`, which is gitignored)
Used only for `@pytest.mark.network` tests and the manual test in M8.
- [x] English video with captions (the link in the file is a playlist, so it was rejected; the English video with 20 dubs covered English)
- [x] Hindi video (or Hindi auto-captions)
- [x] Spanish (or any third language) video (a second Hindi video was used)
- [x] A YouTube Short
- [ ] A video you know has NO captions (optional; the listed video has captions)

If that file is missing, build everything with mocks and leave network tests skipped. Tell the user at the end.

---

## M0 — Setup
- [x] Check Python ≥ 3.10 and tkinter (see CLAUDE.md)
- [x] Git: if the folder isn't a repo yet, `git init -b main`; make the first commit of the planning files on `main`; create and switch to `dev`. If a remote `origin` exists, `git push origin dev`; Atharva pushes `main`. If no remote, continue locally and tell the user.
- [x] **Atharva:** pushes `main` (done 2026-11-26). See DECISIONS D14.
- [x] Check `git config user.email`. If it is not a `@users.noreply.github.com` address, warn the user (it becomes public later) — don't change it yourself.
- [x] `.venv`, `pyproject.toml` (name `tubetext`, version `0.1.0`, MIT, `requires-python = ">=3.10"`, scripts `tubetext = tubetext.cli:main`, gui-scripts `tubetext-gui = tubetext.gui:main`, extra `[translate]`, dev extra `[dev]`)
- [x] Skeleton per SPEC §11, empty modules with docstrings
- [x] `pip install -e ".[dev]"` inside `.venv`
- [x] ruff + mypy + pytest configured in `pyproject.toml`; pytest marker `network` registered
**Check:** `tubetext --version` prints `0.1.0`; ruff/mypy/pytest pass on the skeleton.

## M1 — URL parsing and safe files
- [x] `urls.py` per SPEC §5 (+ playlist message, dedupe)
- [x] `files.py`: sanitiser, unique-path picker, atomic writer, inside-folder check (SECURITY S4)
- [x] Tests: ≥ 25 URL cases (valid and malicious: `javascript:`, `file://`, `youtube.com.evil.com`, `evil.com/?v=dQw4w9WgXcQ`, IDs of wrong length, unicode lookalikes); ≥ 15 file-name cases (reserved names, `..\..\x`, 300-char titles, emoji, Hindi, all-illegal title → falls back to video ID)
**Check:** all pass; nothing outside the temp test folder is created.

## M2 — Engine A + metadata + formatters (single English video)
- [x] `models.py` dataclasses
- [x] `metadata.py` (yt-dlp info → oEmbed fallback → ID-only)
- [x] `engines.py` engine A
- [x] `formatters.py` Markdown + Text exactly per SPEC §7.2–7.3, paragraphs of ~30 s, timestamps on/off, escaping per SECURITY S5
- [x] `pipeline.process_batch()` for one video, emitting progress events (dataclass events, not prints)
- [x] `cli.py` minimal: `tubetext URL -o DIR -f md|txt`
**Check:** golden-file tests for both formats from a fixed fake transcript; a title like `Hack"\n---\ntitle: x` produces valid front matter.

## M3 — Languages and translation
- [x] `languages.py` track selection per SPEC §6.3
- [x] Two-file output with `companion_file`, `translated_from`, translation note
- [x] Optional deep-translator fallback behind config flag, chunked (later replaced by our own Google client, on by default: D54, D55)
**Check:** mocked tests for: English only; Hindi auto + YouTube translation; Hindi manual + English manual; translation unavailable → ⚠️ original only; Spanish manual without auto track.

## M4 — Engine B (yt-dlp) and error handling
- [x] Engine B subtitles-only, json3 parse, temp dir cleanup, extractor locked to YouTube (SECURITY S2)
- [x] Fallback rules A → B per SPEC §6.2
- [x] `errors.py` with plain-English messages for: unavailable, private, age-restricted, members-only, no captions, live-in-progress, IP blocked, network down, unknown
- [x] IP-block circuit breaker (3 in a row stops batch)
**Check:** mocked tests for every error type and for A-fails-B-succeeds.

## M5 — Batch, CLI complete, settings
- [x] Multi-link input, `--file links.txt`, 50 cap, random 2–4 s delay (mock time in tests), stop flag
- [x] `config.py` per SPEC §8 incl. corrupted-config recovery
- [x] CLI summary + exit codes
**Check:** batch of 5 mocked videos with 1 failure → 4 files, exit code 1, clear summary.

## M6 — Desktop window
- [x] `gui.py` per SPEC §4.1: links box + Paste, folder + Browse + make-default, format radios, two option checkboxes, Get/Stop button, per-video status list, progress bar, Open folder
- [x] Background thread + queue; window never freezes
- [x] Remembers last settings
- [x] Checkbox "Save again even if it exists" (off, not remembered; DECISIONS D34)
- [x] Friendly empty-state hints ("Paste one or more YouTube links, one per line")
**Check:** launch with `tubetext`; paste 3 links (mocked engine via env var `TUBETEXT_FAKE_ENGINE=1` for demo/testing only, documented, off by default); files appear; Stop works; closing the window mid-run exits cleanly.

## M7 — Hardening and CI
- [x] `test_security.py`: path traversal, front-matter injection, markdown injection, non-YouTube URL never reaches engines (assert with mocks), no `shell=True`/`eval`/`exec` in `src/` (grep test)
- [x] `pip-audit` clean
- [x] `.github/workflows/ci.yml`: ruff, mypy, pytest -m "not network", pip-audit; `permissions: contents: read`. **While the repo is private** (to save free Actions minutes): trigger only on `pull_request` to `main` and `workflow_dispatch`; matrix = Windows/Python 3.12 + Ubuntu/Python 3.10 + Ubuntu/3.13. Add a comment in the file: "When public: add push trigger and full matrix 3.10–3.13 on Windows + Ubuntu."
- [x] `.github/dependabot.yml` (pip + github-actions, weekly)
- [x] Coverage ≥ 85% on `core/`
**Check:** all green locally.

## M8 — Real-world test and release prep (no publishing)
- [x] If test links exist: run `pytest -m network` once (not in a loop). Then a manual run of all test videos via the GUI into `Documents\YouTube Transcripts\_tubetext_test`. Open each file and check against SPEC §7.
- [x] `python -m build` → wheel + sdist; install the wheel into a fresh temp venv; `tubetext --version` works
- [x] README step that explains how to make a desktop shortcut to `tubetext-gui.exe` by hand (DECISIONS D21)
- [x] Measure engine B with JavaScript runtimes off (DECISIONS D17): videos tried, successes, failures by reason. Report the numbers.
- [x] README final pass, CHANGELOG `0.1.0`
- [x] Write a short "What I tested / what I couldn't test" note at the bottom of this file
**Check:** a person who has never seen the project can follow README Quick start and get a transcript.

---

## M9 — Hand-off on GitHub
- [x] All checks green, everything pushed to `dev`
- [x] Write the PR title and description into `PR_v0.1.0.md` (gitignored). Atharva opens the PR.
- [x] v2 backlog in this file is up to date (no GitHub issues)
**Check:** Atharva can open the PR by copying `PR_v0.1.0.md`.

---

## M10 — Version 0.2.0: from downloader to library
Built on branches `night/01-groundwork` to `night/13-fixes`, one on top of the other.
- [x] Groundwork: a batch takes jobs with their own folder; captions keep their duration
- [x] Playlists: look first, choose, save into a folder, go on in the next run (SPEC §5.1)
- [x] Inbox: remembered playlists, `tubetext sync`, one fetch at a time (§5.3)
- [x] Clean text and `tubetext clean` (§7.4)
- [x] SRT, WebVTT, JSON (§7.7); original and English side by side, `tubetext pair` (§7.6)
- [x] AI pack, `tubetext pack` (§7.8)
- [x] Library search, `tubetext search` (§7.9)
- [x] Doctor, `tubetext doctor` and **Check** (§10.1)
- [x] MCP server for AI programs, extra `mcp` (§10.2, docs/MCP.md)
- [x] Recordings, `tubetext transcribe`, extra `speech` (§10.3)
- [x] Window with four pages, dialogs for recordings and packs, scrolling on small screens (§4.1)
- [x] Version 0.2.0, documents, upgrade from 0.1.1, clean installs
- [x] AI programs don't see the user's own recordings unless allowed (§10.2, D110)
- [x] The window appears finished instead of filling bit by bit (D116)
- [x] Ready for the official MCP Registry: `server.json`, `tubetext mcp`, the `mcp-name` line in the README (D115)
- [x] **Atharva:** the first real runs, 2026-12-24: a live playlist, an inbox sync, Hindi with English, Claude Desktop with the server on the real library (list, search, read, also Hindi)
- [x] **Atharva:** pull request 9, `dev → main`, merged 2026-12-24
- [x] **Atharva:** Release `v0.2.0`: TestPyPI, then PyPI, 2026-12-24. The published files are identical to `main`
- [x] **Atharva:** MCP Registry: `io.github.Ath-12/tubetext` 0.2.0, published 2026-12-24
- [ ] **Atharva:** real runs still open: a video with chapters in clean style, one Google translation, one recording with a speech model (marked as experimental until then), Codex

### For 0.2.1
- [ ] Release steps: the new version also goes into `server.json` and `docs/MCP.md` (a test checks both). After PyPI, publish `server.json` to the MCP Registry again; an entry can't be changed, only followed by a new version
- [ ] **A chapter title and its passage can appear as two search results for the same moment.** Seen by Atharva with Claude Desktop on 2026-12-24. The index keeps the title and the first paragraph of a chapter as two passages with the same start (`library.py`, `_section`), so both are found if both fit. Idea: join results of the same file with the same start, and show the title with the passage. A title that is found alone must stay
- [ ] **Dragging drops frames at the edge of a screen and between two screens.** Measured on 2026-12-24 with real mouse drags at 144 pictures per second, on a laptop at 125 % with a second, lower screen at 100 %. The whole computer was 21 to 34 % busy, this test included. Four drags each, median:

  | Drag | 0.1.1 | 0.2.0 before | 0.2.0 now |
  |---|---|---|---|
  | Laptop screen: pauses over 21 ms | 14 | 0 | 0 |
  | Second screen, window hangs over the edge: 95 % of the steps took at most | 17 ms | 78 ms | 50 ms |
  | The same: pauses over 21 ms | 15 | 20 | 31 |
  | From one screen to the other: longest pause | 226 ms | 415 ms | 372 ms |

  Causes: (1) Tk draws a whole part again when a strip of it comes back from the edge, and 0.2.0 has more and larger parts than 0.1.1. The worst one costs less now (D116), so the pauses are shorter, but there are more of them. Lists, text fields and the scroll area are left. (2) Between screens with different scaling, Windows changes the size of the window, and Tk lays out everything again. Ideas: find out which parts are laid out again without being shown; follow the scaling of the screen properly, or let Windows scale the window (`SetProcessDpiAwareness(1)`, blurred on the second screen). Each needs a check at 100, 125 and 200 %

---

## Backlog
1. ~~Playlists~~ (done for 0.2). Channels are still open
2. Videos without captions. Recordings on the disk are done for 0.2, but TubeText never downloads the sound of a video (SPEC §3)
3. Last-resort browser fallback (Playwright reading the transcript panel) — only if real-world failure rate is high
4. Clipboard watcher: copy a YouTube link anywhere → auto-saved
5. Per-video "save to" override in the batch list
6. ~~One combined file per batch option~~ Done for 0.2: the AI pack
7. Optional AI summary at the top of each file (user's own API key, off by default)
8. Windows installer / single `.exe` (PyInstaller) so non-Python users can use it
9. ~~Publish to PyPI via Trusted Publishing~~ Done: 0.1.1 published 2026-12-10 (D60)
10. Warn when a track's language uses a non-Latin script but the text is almost all Latin letters (e.g. English text uploaded as Tamil)
11. Offline translator option (e.g. Argos Translate) as a no-network fallback, so English never depends on Google
12. ~~Make the app icon match the new logo~~ Done for 0.2
13. Open a search result in the browser, only for YouTube links that TubeText built itself (D112, needs a change of SECURITY S3)
14. On Linux, with `/` itself as the library folder, messages for AI programs come out garbled (`agent.py`, `_without_paths`). Nothing leaks; Windows is not affected
15. A damaged recording in which one piece of sound claims a very low rate: PyAV 19 believes it, so what follows can be placed too late. Leave out pieces below 4,000 Hz as damaged (`speech.py`, `_pieces`)

---

## What I tested / what I couldn't test (v0.1.0, 2026-11-26)

**Tested against the real YouTube** (home Wi-Fi, 05:00–05:04, no blocks):
- `pytest -m network` once: 3 of 3 passed (engine A lists the Hindi tracks, video details, the whole pipeline on the Short).
- The real window, with the test links pasted, into `Documents\YouTube Transcripts\_tubetext_test`:

  | Video | Detected original | Files | English file's `transcript_source` |
  |---|---|---|---|
  | Hindi | Hindi (audio marked original; an English dub exists) | `.hi.md`, `.en.md` | `auto-dubbed` (YouTube refused the translation) |
  | second Hindi | Hindi (one auto track) | `.hi.md` | none: translation refused, no dub |
  | Short | Hindi | `.hi.md` | none: no translation asked after the first refusal (D38) |
  | English with 20 dubs | English | `.en.md` | it is the original |
  | playlist link | rejected with the playlist message | none | none |

  Every file checked against SPEC §7: 15 valid front-matter fields, `.md` without BOM, LF line endings, ~30 s paragraphs (median 31 s) each with a timestamp link, Hindi files 92–100 % Devanagari, English 100 % Latin, the dub note present.
- Engine B with JavaScript runtimes off (D17): 4 of 4 videos listed and their captions downloaded (1.6–3.6 s each), no PO-token warnings, one "no JavaScript runtime" notice each. With the 3 track listings of Q6, 7 of 7 listings succeeded.
- Earlier the same day: Hindi retests, track listings for the language fixtures, and Atharva's own runs (2 videos, correct).
- Wheel and sdist built; installed into a fresh virtual environment: `tubetext --version` prints `0.1.0`, both launchers exist, a demo run works. Neither package contains personal files.

**Tested offline:** 495 unit tests (99.8 % coverage of `core/`), ruff, mypy (as Windows and as Linux), pip-audit, the window in demo mode with screenshots in light and dark.

**Couldn't test:**
- YouTube's own translation: refused every time (about 10 requests over the day, two networks). Only the dub, Google and "no English" paths have worked for real.
- Google Translate beyond one run: it worked once (second Hindi video, 21.5 s for the whole video, 55 of 55 paragraphs, correct labels). It is an unofficial endpoint; its limits are unknown.
- Engine B as a fallback in a real run: engine A never failed, so B was only measured on its own.
- A video with no captions at all, a private, members-only, age-restricted or live video, against the real site (unit tests only).
- Videos longer than 30 minutes and titles with emoji against the real site (unit tests only).
- CI: it hasn't run yet; it runs on the pull request. Python 3.10 and Linux are untested here.
- 100 % and 150 % screen scaling, and switching Windows between light and dark while the app is open.
- A stranger following the README quick start: I followed it in a fresh environment, but from the built wheel, not from a downloaded ZIP.
- Installing on a computer without Python.

## What was tested / what wasn't (v0.2.0)

**Tested without the internet:** 1,700+ unit tests, ruff, mypy (as Windows and as Linux), pip-audit, all on Windows 11 with Python 3.13; the unit tests also on Linux with Python 3.11 to 3.13. The window in demo mode with screenshots (light and dark; 100, 125 and 200 %). The upgrade from an installed 0.1.1 with its settings and files, some of them renamed, edited and moved. Fresh installs from the wheel: base, `mcp` and `speech`. 65 runs killed at random moments: nothing damaged, nothing saved twice.

**Not tested:**
- By the automatic tests: anything against the real YouTube or Google Translate. Playlists were built against one recorded answer and the source code of yt-dlp. Atharva tried a live playlist, an inbox sync and Hindi with English by hand on 2026-12-24: all worked.
- Accuracy of recordings: no speech model was downloaded, so real speech was never recognised. The decoding of sound was tested with made-up tones.
- Codex and other AI programs. The automatic tests ask the server with the client of the MCP library; Atharva tried Claude Desktop by hand on 2026-12-24 (list, search and read, also Hindi: worked). The command of `server.json` was started with the real `uvx` and the package from PyPI, but not by VS Code.
- SRT and WebVTT in a real video player, and an AI pack in a real AI.
- Windows Task Scheduler itself; the window on Linux; a screen reader. Two screens with different scaling: only the dragging was measured.

## Session log
(Claude Code: one line per session — date · finished · next · problems)
- 2026-11-26 · M0 done (Python 3.13.6, tkinter OK, all checks pass) · next: M1 · `gh` not installed, so M9 needs it; `main` not pushed (D14); read the open questions in DECISIONS.md
- 2026-11-26 · M1–M5 done, 342 offline tests pass, not tested against real YouTube yet · next: Atharva tests 3 CLI commands, then M6 · history was rewritten to remove the test links and the GitHub repo recreated
- 2026-11-26 · Atharva's first real test: captions work; English was blocked (429) both times it was asked for; language choice is suspect (Q6–Q8). Added re-run skipping, `--force`, English codes; `gh` removed · next: answers to Q6–Q8 and the retry question, Hindi retest, then M6
- 2026-11-26 02:34 · Q7 done; Q6 track listing stopped at the first video: YouTube answered 429 and a bot check, 61 minutes after the last run. No fixtures, Q6 not fixed, not retried · next: Atharva decides when or on which network to list again
- 2026-11-26 03:10 · Track listing worked on another connection; fixtures saved, Q6 fixed (D39) · next: Atharva retests the Hindi video into a new folder, then M6 · engine A against the real site after this fix is untested
- 2026-11-26 · Atharva's Hindi retest: Hindi saved in Devanagari, translation refused again. Added the English auto-dub as a source (D41) and the blocked-details stop (D42) · next: M6
- 2026-11-26 · M6 built: window, demo mode, 18 window tests; checked by photographing the demo window · next: Atharva tests the window, then M7
- 2026-11-26 · Real test passed (2 videos). Windows 11 look (sv-ttk), demo banner and `_demo` folder; checked with screenshots, light and dark; no YouTube requests · next: Atharva approves the look, then M7
- 2026-11-26 · M7 done: 53 security tests, CI and Dependabot files, coverage gate 85 % (core at 99.8 %), pip-audit clean · CI itself has not run yet: it runs on the pull request or when started by hand · next: M8
- 2026-11-26 · M8 done: real tests passed without a block; found and fixed two bugs (pasted notes read as links; the dub's language code) · next: M9 (Atharva opens the PR)
- 2026-11-26 · Own Google Translate client (D55), on by default (D54); deep-translator removed · next: the one Google test, then M9
- 2026-11-26 · Google test worked once (21.5 s, 55/55 paragraphs). M9: PR_v0.1.0.md written; all milestones done · next: Atharva opens the PR dev → main, checks CI, merges
- 2026-11-26 · CI on the PR: Ubuntu/3.10 failed pip-audit (filelock fix needs 3.11; 3.10 is out of security support). Minimum raised to 3.11 (D59), CI matrix and setuptools upgrade fixed · next: CI re-runs on the PR
- 2026-11-26 · PR v0.1.0 (dev → main) merged; Dependabot PRs merged (actions/checkout and actions/setup-python v7); docs PR merged (README "How much can I fetch?", CHANGELOG matched to D54, SECURITY S7 action versions). Stable everyday install from main in its own virtual environment outside the project (desktop shortcut: `Scripts\tubetext-gui.exe`; update with `python -m pip install --upgrade --force-reinstall "tubetext @ git+https://github.com/Ath-12/tubetext.git@main"`, also in PROMPTS.md). Portfolio docs (BUILDERS-MANUAL.md, FACT-SHEET.md), demo video, 5 screenshots and poster kept outside the repo (made with made-up videos, no YouTube requests). CLAUDE.md: new sessions first fetch and sync dev with origin/main. Still untested: a video with no captions (box at the top) · next: Atharva uses it for a week and collects notes, then plans v0.2 and going public (PROMPTS.md "Going public")
- 2026-12-10 · 0.1.1 prepared, not published: README rewritten (logo, demo GIF, 2 screenshots, absolute URLs), docs/RATE-LIMITS.md, social preview, pyproject metadata, release.yml (Trusted Publishing, publish action pinned to a verified SHA), D60–D63. Built and checked in E:\tubetext-scratch, wheel tested in a fresh venv (demo mode only, no YouTube requests). Name `tubetext` still free on PyPI and TestPyPI · next: Atharva pushes dev, merges to main, sets up the trusted publishers and the `pypi`/`testpypi` environments, tries TestPyPI, then publishes a v0.1.1 Release · README says `pipx install tubetext`, which fails until the first upload; CodeQL not mentioned until Atharva confirms it is on
- 2026-12-10 · 0.1.1 published to PyPI by Atharva (Release `v0.1.1`, `release.yml` with Trusted Publishing, environments `pypi` and `testpypi`; TestPyPI tried first; provenance on PyPI names `release.yml` and `pypi`). README: PyPI badge on, CodeQL line added (default setup, confirmed on by Atharva; analysis runs pass on `main`). Everyday install now from PyPI (reported by Atharva) · next: use 0.1.1; v0.2 ideas stay in the backlog
- 2026-12-23 · Preparation for the night: optional libraries and helper scripts tried, one real playlist listing saved as a test fixture with made-up names (the only request to YouTube) · next: the branches of 0.2
- 2026-12-24 · 0.2.0 built on 12 local branches `night/01-groundwork` to `night/12-release-ready`, each reviewed by a fresh agent, the whole change by two more; nothing pushed, YouTube and Google never asked · next: Atharva pushes and merges them one by one into `dev`, starts CI by hand, and does the real tests (list above) before a release · not solved: a playlist kept one folder deeper is passed over if a copy of one of its files lies directly in the chosen folder's folders
- 2026-12-24 · `night/13-fixes`: AI programs don't see the user's own recordings unless allowed (D110, D111, D113, D114), exact numbers for clean text; three review rounds by a fresh agent, nothing left that should stop a merge · next: Atharva tries the trial install and does the real tests · known limits, all low: `save_videos` can show the name (never the text) of a recording that was renamed like a video and lost the lines at its top; a full, guessed name of a file directly in the library is confirmed if it is given as a subfolder; with some thousand files, planning a run takes about a second longer
- 2026-12-24 · CI on pull request 9 failed on Linux: four tests assumed Windows (full paths, folder order, which error comes first). Two more failed during one half hour of 24 December 2026, when their made-up clock met the real one. Tests corrected. Real bugs found on the way and fixed, all only with Python 3.11 (PyAV 18): some damaged recordings and healthy ones with a title in an old encoding could not be read; CI does not run the speech tests. The tests were run on Linux with Python 3.11 to 3.13 in a container (window tests skipped there, as in CI). The CodeQL finding was a loose check in a test, now exact · next: green CI, then Atharva's real tests
- 2026-12-24 · Atharva's first real tests worked (live playlist, inbox sync, Hindi with English). The window appears finished, dragging at the edge of a screen has shorter pauses, the rest is measured and planned for 0.2.1. Ready for the MCP Registry, not published: `server.json`, `tubetext mcp`, proven with the real `uvx` and a package built here · reviewed by a fresh agent, all its findings fixed · next: Atharva pushes `dev`, merges pull request 9, releases 0.2.0, then the registry
- 2026-12-24 · `dev` pushed, CI on pull request 9 green. Claude Desktop worked with the real library (reported by Atharva). Release date set, recordings marked as experimental, double search results planned for 0.2.1 · next: Atharva merges pull request 9 and releases 0.2.0, then the registry
- 2026-12-24 · 0.2.0 released by Atharva: pull request 9 merged, TestPyPI, PyPI, Release `v0.2.0`, MCP Registry. Checked afterwards: the files on PyPI are identical to `main`, the window and the server start from PyPI, the registry entry is live and equals `server.json` · next: the list "For 0.2.1" and the open real runs
