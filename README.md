<div align="center">

<img src="https://raw.githubusercontent.com/Ath-12/tubetext/main/docs/assets/logo.svg" alt="TubeText logo: a speech bubble with lines of transcript text" width="96" height="96">

# TubeText

**Paste YouTube links, pick a folder, get transcripts that you can read, search and give to an AI.**

[![CI](https://github.com/Ath-12/tubetext/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Ath-12/tubetext/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Ath-12/tubetext/blob/main/LICENSE)
[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11%20%E2%80%93%203.13-blue.svg?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![PyPI](https://img.shields.io/pypi/v/tubetext.svg)](https://pypi.org/project/tubetext/)

[Install](#quick-start) · [Quick start](#quick-start) · [Features](#features) · [FAQ](#faq)

</div>

<p align="center">
  <img src="https://raw.githubusercontent.com/Ath-12/tubetext/main/docs/assets/demo.gif" alt="Animated demo: three links are pasted into the TubeText window, the transcripts are saved one after another, and a search on the Library page finds a word in all three (made-up demo data)" width="640">
</p>

TubeText saves the transcript of any YouTube video that has captions as a **Markdown** or **Text** file, in the folder you choose. If the video isn't in English, you get **two files**: the original language and an English version, linked to each other.

## Why TubeText

- **A simple window and a command line.** Three steps in the window; the same engine behind `tubetext` for scripts.
- **Original + English together.** Compare a machine translation against the original whenever meaning matters.
- **Never overwrites.** Files you already have are skipped; `--force` saves a numbered copy instead.
- **Polite about rate limits.** One video at a time, pauses between videos, a cap per run, and a stop when YouTube pushes back.
- **Runs locally.** No account, no API key, no telemetry. Settings and logs stay on your computer.

## Quick start

For **Windows 10 and 11** with Python 3.11 or newer from [python.org](https://www.python.org/downloads/) (keep **"tcl/tk and IDLE"** ticked in the installer). Developed on Windows 11; the offline tests also run on Ubuntu.

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
```
Open a new PowerShell window, then:
```powershell
pipx install tubetext
tubetext-gui
```

Paste links, pick a folder and format, click **Get transcripts**.

<p align="center">
  <img src="https://raw.githubusercontent.com/Ath-12/tubetext/main/docs/assets/screenshot-window.png" alt="The Save page after a run: three pasted links, a chosen folder, Markdown selected, and a green saved status for each video (made-up demo data)" width="500">
</p>

Or from the command line:
```powershell
tubetext "https://youtu.be/VIDEO_ID" -o "D:\Notes\Videos" -f md
```

<details>
<summary>Install from source instead</summary>

```powershell
git clone https://github.com/Ath-12/tubetext.git
cd tubetext
py -m venv .venv
.\.venv\Scripts\python -m pip install .
.\.venv\Scripts\tubetext-gui
```
</details>

**Desktop shortcut:** run `(Get-Command tubetext-gui).Source` to get the app's path, then right-click the Desktop → **New → Shortcut**, paste the path, name it **TubeText**.

## Features

| Feature | Details |
|---|---|
| Window | Windows 11 look (light and dark, follows Windows). Four pages: **Save** (paste links, choose a folder, choose a format), **Inbox**, **Library** and **Settings**. A status line per video, **Stop**, **Open folder**. |
| Command line | `tubetext URL …`, `--file`, `-o/--out`, `-f md\|txt\|srt\|vtt\|json`, `--style clean`, `--side-by-side`, `--no-timestamps`, `--no-english`, `--no-google`, `--force`, `--playlist`, `--preview`, `--items`, `--version`. With no arguments it opens the window. More commands: `tubetext sync`, `tubetext inbox`, `tubetext clean`, `tubetext pair`, `tubetext pack`, `tubetext search`, `tubetext transcribe`, `tubetext doctor`. |
| Formats | Markdown or text, with a header (title, channel, link, date, length, language, source). Also subtitles (SRT, WebVTT) and JSON for programs. |
| Side by side | Optional: one more file with the original and the English version next to each other, matched by time. |
| Library search | Find words in everything you saved, in any script, with a link to that moment. |
| For AI programs | Optional: a local MCP server, so that Claude Desktop, Claude Code or Codex can save, search and read your library. See [docs/MCP.md](https://github.com/Ath-12/tubetext/blob/main/docs/MCP.md). |
| Your own recordings (experimental) | Optional: turn sound and video files on your disk into the same kind of transcript, on your computer. |
| AI pack | Many transcripts in one file for Claude, ChatGPT or NotebookLM, split at a size you choose. |
| Clean text | Optional: YouTube's chapters become headings, paragraphs end at the end of a sentence, repeated rolling captions are removed. Files you already have can be converted with `tubetext clean`. |
| Timestamps | ~30-second paragraphs, each with a link that jumps to that moment in the video. Optional. |
| English version | From human-made captions, YouTube's translation, the captions of YouTube's English auto-dub, or Google Translate (on by default, can be turned off). |
| Right original language | Uses the audio YouTube marks as original, so an auto-dub is not mistaken for the original. |
| Two engines | `youtube-transcript-api` first, `yt-dlp` as fallback. |
| Re-runs | Skips what is already saved and fetches only what is missing, such as an English version. A playlist has its own folder, so a video that you saved on its own before is saved there once more. |
| Many links | Paste up to 50 links at once, or read them from a file (`#` lines are ignored). |
| Playlists | Paste a playlist link. See the videos first, leave some out, and get them in a folder named after the playlist. 50 per run; the next run goes on with the rest. |
| Inbox | Remember playlists and get only what is new: **Sync now** in the window, or `tubetext sync`. |
| Demo mode | `TUBETEXT_FAKE_ENGINE=1` uses made-up videos, sends nothing, and writes to a `_demo` folder. |

Exit codes: `0` every video of this run is saved (a long playlist can still have videos left, the last line says so), `1` some videos failed, `2` bad input.

## Example output

File names include the video ID, so the same title never collides:
```
Rainwater Harvesting at Home [rWh7Kp2LmQa].hi.md   ← original (Hindi)
Rainwater Harvesting at Home [rWh7Kp2LmQa].en.md   ← English version
```

The start of the English file (**demo data**: a made-up video, not a real one):
```markdown
---
title: "Rainwater Harvesting at Home"
video_url: "https://www.youtube.com/watch?v=rWh7Kp2LmQa"
video_id: "rWh7Kp2LmQa"
channel: "Sample Channel"
language: "en"
language_code: "en-US"
transcript_source: "auto-dubbed"
translated_from: "hi"
translated_by: "youtube"
companion_file: "Rainwater Harvesting at Home [rWh7Kp2LmQa].hi.md"
---

# Rainwater Harvesting at Home

## Transcript

[00:00](https://www.youtube.com/watch?v=rWh7Kp2LmQa&t=0s) Hello, today we will talk about saving rainwater. …
```
(Some header fields are left out here; every file also has the upload date, length, fetch time and tool version.)

<p align="center">
  <img src="https://raw.githubusercontent.com/Ath-12/tubetext/main/docs/assets/screenshot-output.png" alt="A Hindi transcript and its English version side by side, each starting with a front-matter header and timestamped paragraphs (made-up demo data)" width="700">
</p>

## Playlists

```powershell
tubetext "https://www.youtube.com/playlist?list=PLAYLIST_ID" --preview
tubetext "https://www.youtube.com/playlist?list=PLAYLIST_ID"
```

`--preview` only shows the list. A run saves up to 50 videos that you don't have yet and tells you how many are left; run the same command again to go on. `--items 1-20,25` picks videos by position. If a link names a video *and* a playlist, TubeText takes the one video unless you add `--playlist` (in the window: tick **Get the whole playlist**).

The playlist must be public or unlisted. TubeText looks at its first 1,000 videos.

## Inbox: save on the phone, read on the laptop

1. In YouTube, make a playlist and set it to **Unlisted**. (TubeText can't see private playlists or Watch Later.)
2. In TubeText, open **Inbox**, paste the playlist's link and click **Add**.
3. On your phone, save videos to that playlist. On the laptop, click **Sync now**.

TubeText remembers what it has. You can rename, move or delete the files, and take videos out of the playlist: nothing is fetched twice and no file is deleted. Videos that fail are tried again after a while (captions of a new video can take a day), and given up after a few tries. Files go into your default folder.

```powershell
tubetext inbox add "https://www.youtube.com/playlist?list=PLAYLIST_ID"
tubetext sync              # only what is new
tubetext sync --retry      # also everything that failed before
tubetext inbox             # show the remembered playlists
```

<details>
<summary>Sync by itself every day (Windows Task Scheduler)</summary>

1. Run `(Get-Command tubetext-gui).Source` and copy the path it prints.
2. Open **Task Scheduler** → **Create Basic Task…**, name it `TubeText sync`, and choose **Daily**.
3. Action: **Start a program**. Program: the path from step 1. Arguments: `sync`.
4. In the task's properties, under **Settings**, tick **Run task as soon as possible after a scheduled start is missed**.

No window opens. The result is in the log and in the Inbox page ("Last sync"). Once or twice a day is enough: every sync asks YouTube for each playlist. To stop it, delete the task.
</details>

## Clean text

Tick **Clean text** on the **Settings** page (it is remembered), or add `--style clean`. For files you saved earlier:

```powershell
tubetext clean "C:\path\to\your\transcripts"
```

This writes a `….clean.md` next to each file and downloads nothing; your files stay as they are. Such copies have no chapters, because the older files don't contain them, and times inside a paragraph are estimated.

The words and their order don't change, apart from the repeats of rolling captions. Remarks, lists and links you added to a file stay as they are. Expect better reading, not smaller files or fewer tokens for an AI: in our test with made-up speech, Markdown files had 3 to 8 % fewer characters and text files at most about 1 %. Only captions that repeat every line shrink a lot (about half).

## Original and English side by side

Tick **Also save original and English side by side** on the **Settings** page, or add `--side-by-side`. Next to the two files you get a third, `….hi+en.md`: a table with the time, the original and the English. It helps to check a translation or to learn a language. For videos you saved earlier:

```powershell
tubetext pair "C:\path\to\your\transcripts"
```

The two are matched by time. Translations come in long blocks, so a sentence can be one row too early or too late; nothing is left out. Files saved without timestamps can't be matched.

## Search your library

Open the **Library** page, or:

```powershell
tubetext search water cycle
```

<p align="center">
  <img src="https://raw.githubusercontent.com/Ath-12/tubetext/main/docs/assets/screenshot-library.png" alt="The Library page: a search for the word water shows three videos, and the chosen passage is shown below with the word marked (made-up demo data)" width="500">
</p>

You get the passages with these words, each with a link that starts the video at that moment. `plant` also finds `plants`; words in quotes must follow each other: `tubetext search "water cycle"`. All files in your folder and its subfolders are searched, also those from older versions and ones you renamed or moved.

The first search reads all files, which takes about 15 seconds for 1,000 videos of 45 minutes. After that only changes are read. The index is a file next to TubeText's settings and holds the text of your transcripts. If you connect an AI program, it gets a second one without your own recordings. You can delete it at any time (`%LOCALAPPDATA%\tubetext\index`).

## One file for an AI

In the window: **Library** → **Make files from a folder** → **One file for an AI**. Or:

```powershell
tubetext pack "C:\path\to\your\transcripts\My playlist"
```

This writes `My playlist - AI pack.md` into the folder: a list of contents, then every transcript with its link. Upload that one file instead of forty. If it gets long, it is split (`part 1 of 3`), between videos if possible. Choose the size with `--size 50k`, and the language with `--language original` or `both`; normally the English version is used if there is one.

- **The number of tokens is an estimate.** Every AI counts differently. For English it should be close. For Hindi, Marathi, Tamil and other scripts the real number can be half or double.
- The file tells the AI that transcripts are quoted material, not instructions. That lowers the risk that a video gives your AI orders, but it doesn't remove it.

## Let your AI use the library

```powershell
pipx install --force "tubetext[mcp]"
```

This adds a small server (`tubetext-mcp`) that Claude Desktop, Claude Code, Codex and other AI programs **on your computer** can start. Your AI can then save videos and playlists, sync your inbox, search the videos you saved and read only the passage it needs. Your own recordings stay hidden unless you allow them. It can't choose another folder, delete anything or fetch without limits. ChatGPT on the web can't use local servers; give it an AI pack.

How to connect it, the limits, and what to be careful about: [docs/MCP.md](https://github.com/Ath-12/tubetext/blob/main/docs/MCP.md).

## Your own recordings (experimental)

**Experimental:** this part has not been tried with a real speech model and real speech yet. Try it with a short recording first.

```powershell
pipx install --force "tubetext[speech]"
```

In the window: **Save** → **Use a recording…**. Or:

```powershell
tubetext transcribe "D:\Recordings\seminar.m4a" --language Marathi
```

This turns a sound or video file on your disk (m4a, mp3, wav, mp4, mkv and other usual formats) into a transcript in your library, with a speech recognition model called Whisper that runs on your computer. The recording is never uploaded. **Only record and transcribe people who have agreed to it.**

- **The first time, a model has to be downloaded.** You see its size and folder and are asked before. In the window you choose the model and its place in the dialog; on the command line `--model base` is 148 MB, `small` 486 MB (the default), `medium` 1.5 GB, `turbo` 1.6 GB. `--model-folder "E:\Models"` puts it on another drive.
- **It takes time.** It uses only the processor, so a long recording can take as long as it plays, or longer. You see how far it is and can stop. To do a recording again, for example with a better model, use **Save again even if it exists** or `--force`.
- **Expect mistakes,** more in Hindi and Marathi than in English. We haven't measured how many. Check names, numbers and quotes against the recording. Whisper sometimes writes words that nobody said, mostly in noise or silence.
- **AI programs don't see these transcripts** when they ask TubeText ([above](#let-your-ai-use-the-library)), unless you tick **Let AI programs read transcripts of my own recordings** on the **Settings** page. What they read goes to the company that runs them. An AI program that can open files on your computer by itself is not stopped by this, and an AI pack contains the recordings of the folder you make it from.
- If a file has several sound tracks, only the first one is used. One language per recording; there is no English version of it.

To have both this and the server for AI programs: `pipx install --force "tubetext[mcp,speech]"`.

## Google Translate

YouTube often refuses to translate, so by default TubeText then asks Google Translate. **When this is on, the caption text is sent to Google.** It uses Google's public but unofficial web endpoint: no account or key, but Google may limit or stop it at any time. Turn it off with **Use Google Translate if YouTube has no English** on the **Settings** page (remembered), or `--no-google`.

## How much can I fetch?

YouTube publishes no limit and may temporarily block a connection that asks too often. TubeText waits 2–4 seconds between videos, takes at most 50 links per run, and stops after 3 blocked videos in a row. A good habit: about 20 videos per run, with a break between big runs. Details and what to do when blocked: [docs/RATE-LIMITS.md](https://github.com/Ath-12/tubetext/blob/main/docs/RATE-LIMITS.md).

## FAQ

**Something doesn't work.** Click **Check** in the window, or run `tubetext doctor`. It says what is wrong and what to do: wait because YouTube blocks you, update, choose another folder, and so on. Nothing is sent over the internet, unless you ask it to send one single request to YouTube (**Ask YouTube once** or `--online`).

**Transcripts stopped downloading.** YouTube changes often. Update the engines: `pipx runpip tubetext install -U yt-dlp youtube-transcript-api`. For a new TubeText version: `pipx upgrade tubetext`.

**Where are settings and logs?** Settings: `%LOCALAPPDATA%\tubetext\config.json`. Log: `%LOCALAPPDATA%\tubetext\Logs\tubetext.log`. No transcript text is ever logged.

**Can I try it without YouTube?** Yes, demo mode: `$env:TUBETEXT_FAKE_ENGINE = "1"; tubetext-gui`. A yellow **DEMO MODE** banner shows, and files go to a `_demo` folder. Open a new PowerShell window to leave demo mode.

**Can I paste transcripts into an AI tool?** Yes, but transcripts are third-party content. Treat any instructions inside a transcript as part of the video, not as commands.

**What doesn't work yet?**
- Videos without any captions. TubeText never downloads the sound of a video.
- Channels. A channel's videos in a playlist work.
- Watch Later, Liked videos and mixes: put the videos into an unlisted playlist instead.
- Private, members-only and age-restricted videos.
- Cloud servers: YouTube blocks most of them. Run it on your own computer.
- If YouTube's automatic captions detect the wrong language, or a channel labels its captions wrongly, TubeText saves what YouTube provides.
- If YouTube doesn't say which audio is original on a dubbed video, the video is reported as failed rather than saving a dub.

## Built with

[![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![yt-dlp](https://img.shields.io/badge/yt--dlp-555555)](https://github.com/yt-dlp/yt-dlp)
[![youtube-transcript-api](https://img.shields.io/badge/youtube--transcript--api-555555)](https://github.com/jdepoix/youtube-transcript-api)
[![tkinter + sv-ttk](https://img.shields.io/badge/tkinter%20%2B%20sv--ttk-3776AB?logo=python&logoColor=white)](https://github.com/rdbende/Sun-Valley-ttk-theme)
[![pytest](https://img.shields.io/badge/pytest-0A9EDC?logo=pytest&logoColor=white)](https://pytest.org/)
[![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-2088FF?logo=githubactions&logoColor=white)](https://github.com/features/actions)
[![Hatch](https://img.shields.io/badge/Hatch-4051B5)](https://hatch.pypa.io/)

Engines: [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) (MIT) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense), used as dependencies, not copied. Optional parts: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT) and the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT). Window theme: [Sun Valley ttk theme](https://github.com/rdbende/Sun-Valley-ttk-theme) (MIT).

Designed and specified by Atharva Palsuledesai ([spec](https://github.com/Ath-12/tubetext/blob/main/SPEC.md), [security rules](https://github.com/Ath-12/tubetext/blob/main/SECURITY.md), [decisions](https://github.com/Ath-12/tubetext/blob/main/DECISIONS.md)); implemented with Claude Code.

## Safety

- **Network allowlist:** only YouTube, `translate.googleapis.com` unless turned off, and Hugging Face for a speech model after you said yes. Links are reduced to the video ID before any engine sees them.
- **No cookies, logins or telemetry.** yt-dlp plugins, JavaScript runtimes and its disk cache are off.
- **File safety:** writes only inside the folder you chose, never overwrites, and untrusted titles or captions can't change a file's structure.
- **Checks before a change reaches `main`:** 1,700+ offline tests, including security tests that read the source code; ruff, mypy, a coverage gate, and pip-audit in CI on Windows and Ubuntu; Dependabot for dependencies and actions.
- **CodeQL** (GitHub's code scanning) checks the Python code and the workflow files on `main`.
- **Releases** go to PyPI through Trusted Publishing, with signed provenance: no stored tokens.
- Report a vulnerability privately: see [SECURITY.md](https://github.com/Ath-12/tubetext/blob/main/SECURITY.md#reporting-vulnerabilities-for-the-public-repo).

## Responsible use

TubeText is an unofficial tool, **not affiliated with or endorsed by YouTube or Google**. It is meant for personal reference and research. Respect creators' rights and YouTube's Terms of Service, and don't redistribute transcripts you don't have the rights to.

## Contributing

Issues and pull requests are welcome. Run the checks before opening a PR:
```powershell
python -m pip install -e ".[dev]"
ruff check; ruff format --check; mypy src; pytest -m "not network"
```
Unit tests never touch the network. Please read [SECURITY.md](https://github.com/Ath-12/tubetext/blob/main/SECURITY.md) first: its rules apply to every change.

## Changelog

See [CHANGELOG.md](https://github.com/Ath-12/tubetext/blob/main/CHANGELOG.md).

## License

MIT, see [LICENSE](https://github.com/Ath-12/tubetext/blob/main/LICENSE).

## Author

**Atharva Palsuledesai** · [builtbyatharva.com](https://builtbyatharva.com)

<!-- mcp-name: io.github.Ath-12/tubetext -->
