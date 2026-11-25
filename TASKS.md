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
- [x] Git: if the folder isn't a repo yet, `git init -b main`; make the first commit of the planning files on `main`; create and switch to `dev`. If a remote `origin` exists, `git push -u origin main` **only for this first commit** (empty repo), then `git push -u origin dev`. If no remote, continue locally and tell the user.
- [ ] **Atharva:** push `main` yourself (`git push origin main`). Claude Code may not: SECURITY B2 overrides this file, see DECISIONS D14.
- [x] Check `git config user.email`. If it is not a `@users.noreply.github.com` address, warn the user (it becomes public later) — don't change it yourself.
- [x] `.venv`, `pyproject.toml` (name `tubetext`, version `0.1.0`, MIT, `requires-python = ">=3.10"`, scripts `tubetext = tubetext.cli:main`, gui-scripts `tubetext-gui = tubetext.gui:main`, extra `[translate]`, dev extra `[dev]`)
- [x] Skeleton per SPEC §11, empty modules with docstrings
- [x] `pip install -e ".[dev]"` inside `.venv`
- [x] ruff + mypy + pytest configured in `pyproject.toml`; pytest marker `network` registered
**Check:** `tubetext --version` prints `0.1.0`; ruff/mypy/pytest pass on the skeleton.

## M1 — URL parsing and safe files
- [ ] `urls.py` per SPEC §5 (+ playlist message, dedupe)
- [ ] `files.py`: sanitiser, unique-path picker, atomic writer, inside-folder check (SECURITY S4)
- [ ] Tests: ≥ 25 URL cases (valid and malicious: `javascript:`, `file://`, `youtube.com.evil.com`, `evil.com/?v=dQw4w9WgXcQ`, IDs of wrong length, unicode lookalikes); ≥ 15 file-name cases (reserved names, `..\..\x`, 300-char titles, emoji, Hindi, all-illegal title → falls back to video ID)
**Check:** all pass; nothing outside the temp test folder is created.

## M2 — Engine A + metadata + formatters (single English video)
- [ ] `models.py` dataclasses
- [ ] `metadata.py` (yt-dlp info → oEmbed fallback → ID-only)
- [ ] `engines.py` engine A
- [ ] `formatters.py` Markdown + Text exactly per SPEC §7.2–7.3, paragraphs of ~30 s, timestamps on/off, escaping per SECURITY S5
- [ ] `pipeline.process_batch()` for one video, emitting progress events (dataclass events, not prints)
- [ ] `cli.py` minimal: `tubetext URL -o DIR -f md|txt`
**Check:** golden-file tests for both formats from a fixed fake transcript; a title like `Hack"\n---\ntitle: x` produces valid front matter.

## M3 — Languages and translation
- [ ] `languages.py` track selection per SPEC §6.3
- [ ] Two-file output with `companion_file`, `translated_from`, translation note
- [ ] Optional deep-translator fallback behind config flag, chunked
**Check:** mocked tests for: English only; Hindi auto + YouTube translation; Hindi manual + English manual; translation unavailable → ⚠️ original only; Spanish manual without auto track.

## M4 — Engine B (yt-dlp) and error handling
- [ ] Engine B subtitles-only, json3 parse, temp dir cleanup, extractor locked to YouTube (SECURITY S2)
- [ ] Fallback rules A → B per SPEC §6.2
- [ ] `errors.py` with plain-English messages for: unavailable, private, age-restricted, members-only, no captions, live-in-progress, IP blocked, network down, unknown
- [ ] IP-block circuit breaker (3 in a row stops batch)
**Check:** mocked tests for every error type and for A-fails-B-succeeds.

## M5 — Batch, CLI complete, settings
- [ ] Multi-link input, `--file links.txt`, 50 cap, random 2–4 s delay (mock time in tests), stop flag
- [ ] `config.py` per SPEC §8 incl. corrupted-config recovery
- [ ] CLI summary + exit codes
**Check:** batch of 5 mocked videos with 1 failure → 4 files, exit code 1, clear summary.

## M6 — Desktop window
- [ ] `gui.py` per SPEC §4.1: links box + Paste, folder + Browse + make-default, format radios, two option checkboxes, Get/Stop button, per-video status list, progress bar, Open folder
- [ ] Background thread + queue; window never freezes
- [ ] Remembers last settings
- [ ] Friendly empty-state hints ("Paste one or more YouTube links, one per line")
**Check:** launch with `tubetext`; paste 3 links (mocked engine via env var `TUBETEXT_FAKE_ENGINE=1` for demo/testing only, documented, off by default); files appear; Stop works; closing the window mid-run exits cleanly.

## M7 — Hardening and CI
- [ ] `test_security.py`: path traversal, front-matter injection, markdown injection, non-YouTube URL never reaches engines (assert with mocks), no `shell=True`/`eval`/`exec` in `src/` (grep test)
- [ ] `pip-audit` clean
- [ ] `.github/workflows/ci.yml`: ruff, mypy, pytest -m "not network", pip-audit; `permissions: contents: read`. **While the repo is private** (to save free Actions minutes): trigger only on `pull_request` to `main` and `workflow_dispatch`; matrix = Windows/Python 3.12 + Ubuntu/Python 3.10 + Ubuntu/3.13. Add a comment in the file: "When public: add push trigger and full matrix 3.10–3.13 on Windows + Ubuntu."
- [ ] `.github/dependabot.yml` (pip + github-actions, weekly)
- [ ] Coverage ≥ 85% on `core/`
**Check:** all green locally.

## M8 — Real-world test and release prep (no publishing)
- [ ] If test links exist: run `pytest -m network` once (not in a loop). Then a manual run of all test videos via the GUI into `Documents\YouTube Transcripts\_tubetext_test`. Open each file and check against SPEC §7.
- [ ] `python -m build` → wheel + sdist; install the wheel into a fresh temp venv; `tubetext --version` works
- [ ] Create a desktop shortcut helper: `tubetext --create-shortcut` makes a `.lnk` on the Desktop pointing to `tubetext-gui.exe` (use PowerShell `WScript.Shell` COM via a fixed script string with the path passed as an argument — no string-concatenated commands). Ask the user before running it.
- [ ] README final pass, CHANGELOG `0.1.0`
- [ ] Write a short "What I tested / what I couldn't test" note at the bottom of this file
**Check:** a person who has never seen the project can follow README Quick start and get a transcript.

---

## M9 — Hand-off on GitHub
- [ ] All checks green, everything pushed to `dev`
- [ ] PR `dev → main` titled `v0.1.0` (see CLAUDE.md) — do not merge
- [ ] One GitHub issue per v2 backlog item, label `v2`
**Check:** Atharva can see the PR and the issues on GitHub.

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

---

## Session log
(Claude Code: one line per session — date · finished · next · problems)
- 2026-11-26 · M0 done (Python 3.13.6, tkinter OK, all checks pass) · next: M1 · `gh` not installed, so M9 needs it; `main` not pushed (D14); read the open questions in DECISIONS.md
