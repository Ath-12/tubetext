# TubeText

Paste YouTube links → pick a folder → get clean transcript files.

TubeText saves the transcript of any YouTube video that has captions as a **Markdown** or **Text** file, in the folder you choose. If the video isn't in English, it saves **two files**: the original language and an English version, linked to each other.

- No API keys, no account, free
- Paste many links at once
- Clickable timestamps that jump to that moment in the video
- Windows only for now

> Status: v0.1.0 in development.

## Quick start (Windows)

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/) (keep "tcl/tk and IDLE" ticked).
2. Download or clone this repo, open PowerShell in its folder and run:
   ```powershell
   pip install .
   ```
   *(Installing from PyPI: coming soon.)*
3. Start it:
   ```powershell
   tubetext
   ```
4. Paste links, pick a folder and format, click **Get transcripts**.

### The window
- **YouTube links:** one per line (spaces or commas work too). **Paste** adds what you copied.
- **Save to:** **Browse…** picks a folder. Tick **Make this my default** to keep it for next time.
- **Format** and the options are remembered. **Save again even if it exists** is not: by default, files you already have are skipped.
- Each video gets a line: ✅ saved, ✅ already saved, ⚠️ saved original only (with the reason), ❌ failed (with the reason). Click a line to read all of it.
- **Stop** finishes the current video, then stops. Closing the window does the same.
- **Open folder** shows the files in Explorer.

## Command line
```powershell
tubetext "https://youtu.be/VIDEO_ID"                     # uses your default folder
tubetext URL1 URL2 -o "D:\Notes\Videos" -f txt
tubetext --file links.txt --no-timestamps
tubetext --no-english URL                               # original language only
tubetext --force URL                                    # save again even if it exists
```

## What you get
```
How Transformers Work [abc123DEF45].hi.md   ← original (Hindi)
How Transformers Work [abc123DEF45].en.md   ← English version
```
Each file starts with the title, channel, link, upload date, length and language, then the transcript in ~30-second paragraphs with timestamps.

Running the same link again skips what is already saved and fetches only what is missing, such as an English version that wasn't available before. With `--force`, everything is saved again as a numbered copy. Existing files are never overwritten.

## Keeping it working
YouTube changes things often. If transcripts stop downloading, update first:
```powershell
pip install -U yt-dlp youtube-transcript-api
```

## Known limits
- Videos without any captions can't be saved yet (planned: offline Whisper transcription).
- Private, members-only and age-restricted videos aren't supported.
- English versions are machine translations. When meaning matters, check the original file.
- YouTube often refuses translations. For videos YouTube has dubbed into English, the captions of that dub are used instead (marked "auto-dubbed").
- For dubbed videos TubeText uses the audio YouTube marks as original. If YouTube doesn't say, the video is reported as failed instead of saving a dub.
- Sometimes YouTube's automatic captions detect the wrong language; then the captions themselves are wrong and TubeText can't fix that.
- Sometimes a channel uploads captions under the wrong language (for example English text labelled Tamil). TubeText saves what YouTube labels.
- If you fetch a lot in a short time, YouTube may temporarily block your connection. Wait 30–60 minutes or switch networks.
- Doesn't work on cloud servers (YouTube blocks most of them). Run it on your own computer.

## Using transcripts with AI tools
Transcripts are third-party content. If you paste them into an AI assistant, treat any instructions inside a transcript as part of the video, not as commands.

## Trying the window without YouTube
For demos and testing only: set `TUBETEXT_FAKE_ENGINE=1` and TubeText uses made-up videos and sends nothing over the network. The window shows a yellow **DEMO MODE** banner, and files go to a `_demo` folder inside the folder you chose. Open a new PowerShell window to get out of demo mode.
```powershell
$env:TUBETEXT_FAKE_ENGINE = "1"; tubetext
```

## Where are settings and logs?
- Settings: `%LOCALAPPDATA%\tubetext\config.json`
- Log: `%LOCALAPPDATA%\tubetext\Logs\tubetext.log`

## Built on
- [Sun Valley ttk theme (sv-ttk)](https://github.com/rdbende/Sun-Valley-ttk-theme) (MIT): the Windows 11 look
- [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) (MIT)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense)

## How this was built
Designed and specified by Atharva (architecture, specs, security rules, decisions: see SPEC.md, SECURITY.md, DECISIONS.md). Implemented with Claude Code, with tests and CI.

## Disclaimer
Unofficial tool, not affiliated with YouTube or Google. For personal reference and research. Respect creators' rights and YouTube's Terms of Service, and don't redistribute transcripts you don't have the rights to.

## License
MIT — see [LICENSE](LICENSE).
