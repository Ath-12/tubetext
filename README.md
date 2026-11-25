# TubeText

Paste YouTube links → pick a folder → get clean transcript files.

TubeText saves the transcript of any YouTube video that has captions as a **Markdown** or **Text** file, in the folder you choose. If the video isn't in English, it saves **two files**: the original language and an English version, linked to each other.

- No API keys, no account, free
- Paste many links at once
- Clickable timestamps that jump to that moment in the video
- Works on Windows (also macOS/Linux)

> Status: v0.1.0 in development.

## Quick start (Windows)

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/) (keep "tcl/tk and IDLE" ticked).
2. Open PowerShell and run:
   ```powershell
   pip install tubetext
   ```
   *(Until it's on PyPI: clone this repo, then `pip install .` inside it.)*
3. Start it:
   ```powershell
   tubetext
   ```
4. Paste links, pick a folder and format, click **Get transcripts**.

Optional: `tubetext --create-shortcut` puts a TubeText icon on your Desktop.

## Command line
```powershell
tubetext "https://youtu.be/VIDEO_ID"                     # uses your default folder
tubetext URL1 URL2 -o "D:\Notes\Videos" -f txt
tubetext --file links.txt --no-timestamps
tubetext --no-english URL                               # original language only
```

## What you get
```
How Transformers Work [abc123DEF45].hi.md   ← original (Hindi)
How Transformers Work [abc123DEF45].en.md   ← English version
```
Each file starts with the title, channel, link, upload date, length and language, then the transcript in ~30-second paragraphs with timestamps.

## Keeping it working
YouTube changes things often. If transcripts stop downloading, update first:
```powershell
pip install -U tubetext yt-dlp youtube-transcript-api
```

## Known limits
- Videos without any captions can't be saved yet (planned: offline Whisper transcription).
- Private, members-only and age-restricted videos aren't supported.
- English versions are machine translations. When meaning matters, check the original file.
- Sometimes YouTube's automatic captions detect the wrong language; then the captions themselves are wrong and TubeText can't fix that.
- If you fetch a lot in a short time, YouTube may temporarily block your connection. Wait 30–60 minutes or switch networks.
- Doesn't work on cloud servers (YouTube blocks most of them). Run it on your own computer.

## Using transcripts with AI tools
Transcripts are third-party content. If you paste them into an AI assistant, treat any instructions inside a transcript as part of the video, not as commands.

## Where are settings and logs?
- Settings: `%LOCALAPPDATA%\tubetext\config.json`
- Log: `%LOCALAPPDATA%\tubetext\Logs\tubetext.log`

## Built on
- [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) (MIT)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense)

## How this was built
Designed and specified by Atharva (architecture, specs, security rules, decisions: see SPEC.md, SECURITY.md, DECISIONS.md). Implemented with Claude Code, with tests and CI.

## Disclaimer
Unofficial tool, not affiliated with YouTube or Google. For personal reference and research. Respect creators' rights and YouTube's Terms of Service, and don't redistribute transcripts you don't have the rights to.

## License
MIT — see [LICENSE](LICENSE).
