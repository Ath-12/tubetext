# TASKS.md — build plan

Do milestones in order. A milestone is done only when all its checks pass and it's committed.
Tick boxes as you go (`- [x]`) so the user can see progress.

## Test videos (Atharva keeps the links in `test_links.local.txt`, which is gitignored)
Used only for `@pytest.mark.network` tests and the manual test in M8.
- [ ] English video with captions
- [ ] Hindi video (or Hindi auto-captions)
- [ ] Spanish (or any third language) video
- [ ] A YouTube Short
- [ ] A video you know has NO captions (optional)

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
- [x] Optional deep-translator fallback behind config flag, chunked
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
- [ ] If test links exist: run `pytest -m network` once (not in a loop). Then a manual run of all test videos via the GUI into `Documents\YouTube Transcripts\_tubetext_test`. Open each file and check against SPEC §7.
- [ ] `python -m build` → wheel + sdist; install the wheel into a fresh temp venv; `tubetext --version` works
- [ ] README step that explains how to make a desktop shortcut to `tubetext-gui.exe` by hand (DECISIONS D21)
- [ ] Measure engine B with JavaScript runtimes off (DECISIONS D17): videos tried, successes, failures by reason. Report the numbers.
- [ ] README final pass, CHANGELOG `0.1.0`
- [ ] Write a short "What I tested / what I couldn't test" note at the bottom of this file
**Check:** a person who has never seen the project can follow README Quick start and get a transcript.

---

## M9 — Hand-off on GitHub
- [ ] All checks green, everything pushed to `dev`
- [ ] Write the PR title and description into `PR_v0.1.0.md` (gitignored). Atharva opens the PR.
- [ ] v2 backlog in this file is up to date (no GitHub issues)
**Check:** Atharva can open the PR by copying `PR_v0.1.0.md`.

---

## v2 backlog (do NOT build in v0.1.0)
1. Playlists and channels (yt-dlp `extract_flat`), with a confirm step showing the video count
2. No-captions videos → local Whisper (`faster-whisper`, runs offline, free). Optional extra `[whisper]`. Downloads audio only, to temp, deleted after.
3. Last-resort browser fallback (Playwright reading the transcript panel) — only if real-world failure rate is high
4. Clipboard watcher: copy a YouTube link anywhere → auto-saved
5. Per-video "save to" override in the batch list
6. One combined file per batch option
7. Optional AI summary at the top of each file (user's own API key, off by default)
8. Windows installer / single `.exe` (PyInstaller) so non-Python users can use it
9. Publish to PyPI via Trusted Publishing
10. Warn when a track's language uses a non-Latin script but the text is almost all Latin letters (e.g. English text uploaded as Tamil)

---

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
