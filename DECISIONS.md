# DECISIONS.md — decisions already made (and why)

| # | Decision | Why |
|---|---|---|
| D1 | **Build our own small tool on top of `youtube-transcript-api` and `yt-dlp` as dependencies. Do not fork or copy either repo, or any other transcript tool.** | yt-dlp is a huge project (1,000+ sites) that is patched constantly as YouTube changes. A fork goes stale in weeks and breaks; as a dependency, `pip install -U yt-dlp` fixes us for free. Copying code from other small tools brings license risk and code we didn't review. Our value is the workflow (paste → folder → files, bilingual output, clean format), not the scraping. |
| D2 | Desktop window with **tkinter**, not a local web page | A native folder picker works directly; a web page in a browser can't hand a real folder path to the app. No local web server = no open port = smaller attack surface. tkinter ships with Python, so zero extra installs. |
| D3 | Engine A (`youtube-transcript-api`) first, engine B (`yt-dlp`) as fallback | A is fast and light. Some videos now need a "PO token" that A can't handle; yt-dlp can. |
| D4 | No browser automation (Playwright) in v0.1.0 | Slow, heavy (downloads a browser), brittle. Only added in v2 if real failure rates justify it. |
| D5 | No Whisper in v0.1.0 | Videos with no captions are a minority; Whisper adds a big download and slow processing. v2, optional. Note: "Whisper" is OpenAI's open-source speech-to-text model, not Wispr Flow (a dictation app). |
| D6 | Two files for non-English videos (original + English), linked to each other | The user wants to give both to an AI so meaning lost in translation can be checked against the original. |
| D7 | Timestamps ON by default, grouped into ~30 s paragraphs with clickable links | Readable like paragraphs, but every part can be traced back to the exact moment in the video. |
| D8 | File name includes the video ID; never overwrite, add `(2)` | Same title ≠ same video; ID makes it unambiguous. Never losing a file is safer than "smart" overwriting. |
| D9 | Markdown + Text only, no PDF | Markdown is the best format for AI tools and notes. PDF adds a dependency and is worse for AI input. |
| D10 | MIT license | Short, permissive, standard for small tools; compatible with both deps (MIT, Unlicense). |
| D11 | Name `tubetext` (free on PyPI as of 2026-11-25) | Short, says what it does. Re-check before publishing. |
| D12 | Local-only, no server | YouTube blocks most cloud/datacenter IPs for transcript requests; home internet works. |
| D13 | Google-Translate fallback is optional and off by default | YouTube's own translation is preferred. The fallback sends text to Google; the user should opt in. |
| D14 | Conflict: TASKS M0 says push `main` once, SECURITY B2 says never push anything but `dev`. Claude Code pushes only `dev`. | SECURITY.md wins by its own rule. Atharva pushes `main`. |
| D15 | `.gitattributes` forces LF line endings | Output uses `
` (SPEC §7.4); golden-file tests would otherwise differ between Windows and Linux. |
| D16 | The version lives only in `src/tubetext/__init__.py`; `pyproject.toml` reads it | One place to change, so the two can't disagree. |

## Open questions for Atharva
(Claude Code: add questions here instead of stopping, unless CLAUDE.md says to stop.)
- Q1 (security, before M2): yt-dlp loads plugins from user folders and runs a JavaScript program (Deno) if one is installed. That breaks SECURITY S3. Proposed: turn off plugins, JS runtimes, remote components, cache, and netrc.
- Q2 (security, before M4): engine A keeps a session cookie and may set a YouTube consent cookie in memory. Proposed: allow in-memory only, and ignore environment proxies and `.netrc`.
- Q3 (before M5): `user_config_dir("tubetext")` gives `%LOCALAPPDATA%	ubetext	ubetext`, not the path in README. Proposed: pass `appauthor=False`, which gives the README path.
- Q4 (before M7): the 85% coverage check needs `pytest-cov`, which is not an allowed dev dependency. Proposed: allow it.
- Q5 (before M8): `--create-shortcut` runs PowerShell and writes to the Desktop, which SECURITY S3/S4 forbid, and `python -m build` needs an unlisted dependency. Proposed: make the shortcut a written README step, and allow `build` as a dev dependency.
