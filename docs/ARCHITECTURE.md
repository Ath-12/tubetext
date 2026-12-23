# Architecture

How TubeText is built, and where the 0.2 features go. SPEC.md says what it does; SECURITY.md has the rules that win over everything here.

## Today

```
cli.py   gui.py   mcp_server.py + agent.py      front-ends: read input, show results
commands.py  inbox_page.py  library_page.py  check_window.py   the other commands and pages; panel.py and background.py are shared by all pages
     \   /
   services.py                  real YouTube services, or the offline demo
       |
core/runner.py                  one fetch at a time on this computer; remembers failures
core/jobs.py                    fetching in the background for the MCP server; jobs survive a restart
core/inbox.py                   remembered playlists: what is new, what to try again and when
core/playlists.py               playlist -> folder and jobs, never-tried videos first
       |
core/pipeline.py                process_batch(): one video after another, with pauses
   |-- metadata.py              title, channel, date (yt-dlp, then oEmbed)
   |-- engines.py               caption tracks: EngineA (youtube-transcript-api), EngineB (yt-dlp)
   |-- languages.py             which track is the original, where English comes from
   |-- google.py                Google Translate, the last source for English
   |-- text.py, clean.py        caption lines -> paragraphs: standard, or clean with chapters
   |-- formatters.py            Markdown and text; escapes untrusted text
   |-- subtitles.py             SRT, WebVTT and JSON, written and read back
   |-- pairs.py, bilingual.py   the side-by-side file, matched by time
   `-- files.py                 safe names, writes that never overwrite

core/recordings.py              a file on the disk -> a transcript, saved by the same formatters.py and files.py
   |-- speech.py                decodes the sound and runs the model; the only file that needs the extra `speech`
   `-- speech_models.py         which models there are, and downloading one after a yes
```

Shared by all of them: `models.py` (data classes), `errors.py` (one error type, plain-English messages), `urls.py` (link to video ID), `network.py` and `ytdlp.py` (the only ways onto the network), `config.py` (settings and log), `history.py` (which videos and playlists failed, and when), `locks.py` (locks between programs), `reader.py` (reads saved files back, also after the user edited them), `convert.py` (clean copies of saved files), `pack.py` and `tokens.py` (one file for an AI from many saved files), `library.py` and `folding.py` (the search index, and how words are compared), `pages.py` (one page of a transcript), `ledger.py` (how much was fetched in the last day, by anybody on this computer), `doctor.py` (what can be wrong on this computer; every check returns a `Check` with advice).

Rules that keep it simple:

- **`core/` knows no front-end.** It returns results and calls `on_event`; the window and the command line decide how to show them.
- **One way to save.** Every transcript goes through `files.write_files`, and everything made from saved files through `files.write_beside`. Both refuse to leave the chosen folder or to replace a file.
- **One way to fetch.** `pipeline.process_batch` holds the pauses, the 50-video cap and the stop after 3 blocks. Nothing else may loop over videos. Front-ends call it through `runner.run_batch`, which holds the lock.
- **Programs get less than people.** `jobs.py` asks the ledger before it starts something, and gives a job at most what is left. `agent.py` decides what an AI gets to see; `mcp_server.py` only connects it to the protocol and is the only file that needs the optional extra.
- **The outside world is passed in** as `Services`, so tests and the demo can replace it.
- **Files are the truth.** Anything TubeText keeps for itself can be lost without losing a transcript.

A video in a batch is a `VideoJob`: an ID and, if it needs one, its own folder, which must be inside the chosen one. A bare ID is accepted too. A caption line is a `Segment`: start, text and, if known, duration.

## Planned for 0.2

Each step builds on the one before it. This section shrinks as the steps land.

| Step | Where it goes |
|---|---|
| Window | One window for all of it. |
