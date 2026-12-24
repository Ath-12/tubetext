# Changelog

## [0.2.0] — 2026-12-24

TubeText was a downloader. Now it is a library: playlists, search, files for AI programs and your own recordings. Files and settings from 0.1.1 stay as they are.

### Added
- **Playlists.** Paste a playlist link in the window or on the command line. You see the name and the videos first and can leave some out. The videos go into a folder named after the playlist, and each file says which playlist it came from and at which position. A run takes 50 videos; the next run goes on with the rest.
- **Inbox.** Remember playlists and get only what is new, with **Sync now** or `tubetext sync`. Moved, renamed or deleted files are not fetched again. The README shows how to run it daily with Task Scheduler.
- **Clean text** (optional): chapters as headings, paragraphs that end with a sentence, no rolling repeats. It is for reading, not for saving tokens: Markdown files had 3 to 8 % fewer characters in our test with made-up speech, text files at most about 1 %. `tubetext clean` converts files you already have into new ones, without downloading.
- **Side by side** (optional): original and English in one table, matched by time. `tubetext pair` makes it for files you already have.
- **SRT, WebVTT and JSON** output.
- **AI pack:** `tubetext pack` puts many saved transcripts into one file with a list of contents, links and an estimated number of tokens, split at a size you choose.
- **Library:** search everything you saved, in the window or with `tubetext search`. Each result has a link to that moment of the video. Works for Hindi, Marathi, Tamil, Arabic, Chinese and other scripts, and with files saved by 0.1.1.
- **For AI programs:** `tubetext[mcp]` adds a local MCP server for Claude Desktop, Claude Code, Codex and others: save, sync, search, and read one page at a time, with limits the AI can't change. Transcripts of your own recordings are hidden from it unless you allow them on the Settings page. Setup in `docs/MCP.md`.
- **Your own recordings (experimental):** `tubetext[speech]` adds **Use a recording…** in the window and `tubetext transcribe`, which turn sound and video files on your disk into transcripts, on your computer. The speech model is only downloaded after you agree. Not tried with a real speech model yet, and accuracy was not measured.
- **Check:** a button in the window and `tubetext doctor` say what is wrong and what to do next. Nothing is sent over the internet unless you ask for one single request.
- The window has pages now: Save, Inbox, Library and Settings. The Library page also makes clean copies, side-by-side files and AI packs from a folder.
- Keyboard: Tab leaves the links box, Return presses the button that has the focus, Ctrl+Return starts, Ctrl+Tab changes the page.
- Command line: `tubetext sync`, `tubetext inbox`, `tubetext clean`, `tubetext pair`, `tubetext pack`, `tubetext search`, `tubetext transcribe`, `tubetext doctor`, `--style`, `--side-by-side`, `--playlist`, `--preview`, `--items 1-20,25`.
- `tubetext mcp` starts the same server as `tubetext-mcp`, and `server.json` describes it for the official MCP Registry.
- Only one TubeText fetches at a time, so two windows can't break the pauses.

### Changed
- **Include timestamps** and **Use Google Translate** moved to the new Settings page. Your choices stay as they are. The Save page still says when captions are sent to Google.
- The window's icon is the logo now, and pages can be scrolled if the screen is too small for them.
- Failures say more exactly what happened: YouTube blocks you, the libraries need an update, YouTube has a problem of its own, or a video needs a token that TubeText doesn't support.

### Fixed
- The window appears when it is drawn. Before, it came up empty and filled bit by bit.
- Captions that have only notes such as `[Music]` are no longer saved as an empty transcript.
- With a damaged settings file, the command line and the window no longer turn Google Translate on again: without your settings it stays off, and a message says so.
- The window opens even if its theme files can only be read halfway.

### Good to know
- The automatic tests use made-up videos and saved answers. Tried by hand for real: a playlist, an inbox sync, Hindi with English, and Claude Desktop with a real library (list, search and read, also in Hindi). Not tried yet: a real speech model, Codex and other AI programs.
- If you go back to 0.1.1, your files stay as they are. But if SRT, WebVTT or JSON is the chosen format, 0.1.1 doesn't know it and starts with its default settings, where Google Translate is on. It says so and keeps a copy of yours.

## [0.1.1] — 2026-12-10

Packaging and documentation release. The program itself is unchanged.

### Added
- Ready for PyPI: full package metadata (description, author, keywords, classifiers, project links) and a release workflow that publishes with PyPI Trusted Publishing, no stored tokens.
- Logo, demo animation, screenshots and a social preview image in `docs/assets/`.
- `docs/RATE-LIMITS.md`: the "How much can I fetch?" guidance.

### Changed
- README rewritten: install with `pipx install tubetext`, a features table, example output, safety and responsible-use sections. All images and links are absolute so they also work on PyPI.

## [0.1.0] — 2026-11-26

First version.

### Added
- Desktop window in the Windows 11 style (light and dark), with three steps: paste links, choose a folder, choose a format. Progress list with a status for every video, Stop, and Open folder.
- Command line: `tubetext URL …`, `--file`, `-o`, `-f md|txt`, `--no-timestamps`, `--no-english`, `--no-google`, `--force`, `--version`.
- Markdown and Text output with front matter, ~30-second paragraphs and clickable timestamps.
- Original language plus an English version for non-English videos. English comes from human-made captions, YouTube's translation, the captions of YouTube's English auto-dub, or Google Translate (on by default; off with the window's checkbox or `--no-google`).
- The original language is taken from the audio YouTube marks as original, so auto-dubbed tracks are not mistaken for the original.
- Two engines: `youtube-transcript-api`, with `yt-dlp` as fallback.
- Re-runs skip files that are already saved and fetch only what is missing; `--force` saves numbered copies. Existing files are never overwritten.
- Polite by design: one video at a time, 2–4 s pauses, at most 50 links per run, and a stop after 3 blocked videos in a row.
- Demo mode (`TUBETEXT_FAKE_ENGINE=1`) with made-up videos, a banner, and a separate `_demo` folder.

### Security
- Only YouTube and, unless turned off, `translate.googleapis.com` are contacted. Caption text goes to Google in the request body, never in the address. Links are reduced to the video ID before any engine sees them.
- No cookies, no logins, no plugins or programs run by yt-dlp, no telemetry.
- Untrusted titles and captions can't escape the chosen folder or change the file's structure.
