# TubeText

Paste YouTube links → pick a folder → get clean transcript files.

TubeText saves the transcript of any YouTube video that has captions as a **Markdown** or **Text** file, in the folder you choose. If the video isn't in English, it saves **two files**: the original language and an English version, linked to each other.

- No API keys, no account, free
- Paste many links at once
- Clickable timestamps that jump to that moment in the video
- Windows 10 and 11 only for now

> Status: v0.1.0, the first version. Not on PyPI yet.

## Quick start (Windows)

1. Install Python 3.11 or newer from [python.org](https://www.python.org/downloads/). In the installer, keep **"tcl/tk and IDLE"** ticked.
2. Get TubeText: on GitHub, **Code → Download ZIP**, and unzip it (or clone the repository).
3. Open PowerShell in the TubeText folder (in Explorer: right-click the folder → **Open in Terminal**) and run these two lines:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python -m pip install .
   ```
   This installs TubeText into its own folder, `.venv`, and changes nothing else on your computer.
4. Start it:
   ```powershell
   .\.venv\Scripts\tubetext-gui
   ```
5. Paste links, pick a folder and format, click **Get transcripts**.

### A desktop shortcut
1. In the same PowerShell window, show the full path of the app:
   ```powershell
   (Resolve-Path .\.venv\Scripts\tubetext-gui.exe).Path
   ```
2. Right-click the Desktop → **New → Shortcut**, paste that path, click **Next**, name it **TubeText**, click **Finish**.

### The window
1. **Paste YouTube links:** one per line (spaces or commas work too). **Paste** adds what you copied.
2. **Choose where to save:** **Browse…** picks a folder. Tick **Make this my default** to keep it for next time. The first default is `Documents\YouTube Transcripts`. If your Documents folder is in OneDrive, the files sync to OneDrive.
3. **Choose a format:** Markdown or Text, plus options. They are remembered, except **Save again even if it exists**: by default, files you already have are skipped.

Then **Get transcripts**. Each video gets a line with a round icon:
- green: saved, or already saved
- amber: original saved, no English version (with the reason)
- red: failed (with the reason)

Click a line to read all of it. **Stop** finishes the current video, then stops; closing the window does the same. **Open folder** shows the files in Explorer. The window follows Windows' light or dark mode.

## Command line
In the TubeText folder:
```powershell
.\.venv\Scripts\tubetext "https://youtu.be/VIDEO_ID"                   # uses your default folder
.\.venv\Scripts\tubetext URL1 URL2 -o "D:\Notes\Videos" -f txt
.\.venv\Scripts\tubetext --file links.txt --no-timestamps
.\.venv\Scripts\tubetext --no-english URL                             # original language only
.\.venv\Scripts\tubetext --force URL                                  # save again even if it exists
.\.venv\Scripts\tubetext --no-google URL                              # never send captions to Google
.\.venv\Scripts\tubetext                                              # opens the window
```
Exit code 0: everything saved (or already saved). 1: some videos failed. 2: bad input.

## What you get
```
How Transformers Work [abc123DEF45].hi.md   ← original (Hindi)
How Transformers Work [abc123DEF45].en.md   ← English version
```
Each file starts with the title, channel, link, upload date, length and language, then the transcript in ~30-second paragraphs with timestamps. The English file says where its text comes from: human-made captions, YouTube's translation, the captions of YouTube's English auto-dub, or Google Translate (`translated_by` in the file).

Running the same link again skips what is already saved and fetches only what is missing, such as an English version that wasn't available before. With `--force`, everything is saved again as a numbered copy. Existing files are never overwritten.

## Keeping it working
YouTube changes things often. If transcripts stop downloading, update first (in the TubeText folder):
```powershell
.\.venv\Scripts\python -m pip install -U yt-dlp youtube-transcript-api
```

## Known limits
- Videos without any captions can't be saved yet (planned: offline Whisper transcription).
- Playlists and channels aren't supported yet: paste the individual video links.
- Private, members-only and age-restricted videos aren't supported.
- English versions are machine translations. When meaning matters, check the original file.
- YouTube often refuses translations. Then TubeText uses the captions of YouTube's English auto-dub if there is one, otherwise Google Translate (see below). If both fail you get the original only; run the same links later to fetch just the English.
- For dubbed videos TubeText uses the audio YouTube marks as original. If YouTube doesn't say, the video is reported as failed instead of saving a dub.
- Sometimes YouTube's automatic captions detect the wrong language; then the captions themselves are wrong and TubeText can't fix that.
- Sometimes a channel uploads captions under the wrong language (for example English text labelled Tamil). TubeText saves what YouTube labels.
- If you fetch a lot in a short time, YouTube may temporarily block your connection. Wait an hour or more, or switch networks. A phone tethered to the same home Wi-Fi is the same connection.
- Doesn't work on cloud servers (YouTube blocks most of them). Run it on your own computer.

## How much can I fetch?
**Fact:** YouTube publishes no limit. It decides on its own when a connection has asked too often, and it can change that at any time.

**Built in:** TubeText waits 2–4 seconds between videos, takes at most 50 links per run, and stops after 3 blocked videos in a row. After YouTube refuses one translation, it asks for no more translations in that run.

**Guidance, not a guarantee:**
- Fetch about 20 videos per run.
- Take a 15–30 minute break between big runs.
- Don't run the same links again and again. Already saved files are skipped, but missing English versions are asked for again each time.
- If you are blocked, wait 30–60 minutes (sometimes longer) or switch network.
- YouTube often refuses its own translation. Then the English comes from YouTube's English auto-dub, if there is one, or from Google Translate.

## Google Translate
YouTube often refuses to translate, so by default TubeText then asks Google Translate. **When this is on, the caption text is sent to Google.** It uses Google's public but unofficial web endpoint (the one Google's own pages use): it needs no account or key, but Google may limit it or stop it at any time. Then you get the original only, and running the same links later fetches just the English.

To turn it off: untick **Use Google Translate if YouTube refuses** in the window (remembered), or use `--no-google` on the command line.

## Using transcripts with AI tools
Transcripts are third-party content. If you paste them into an AI assistant, treat any instructions inside a transcript as part of the video, not as commands.

## Trying the window without YouTube
For demos and testing only: set `TUBETEXT_FAKE_ENGINE=1` and TubeText uses made-up videos and sends nothing over the network. The window shows a yellow **DEMO MODE** banner, and files go to a `_demo` folder inside the folder you chose. Open a new PowerShell window to get out of demo mode.
```powershell
$env:TUBETEXT_FAKE_ENGINE = "1"; .\.venv\Scripts\tubetext-gui
```

## Where are settings and logs?
- Settings: `%LOCALAPPDATA%\tubetext\config.json`
- Log: `%LOCALAPPDATA%\tubetext\Logs\tubetext.log` (no transcript text is ever logged)

## Built on
- [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) (MIT)
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense)
- [Sun Valley ttk theme (sv-ttk)](https://github.com/rdbende/Sun-Valley-ttk-theme) (MIT): the Windows 11 look

## How this was built
Designed and specified by Atharva (architecture, specs, security rules, decisions: see SPEC.md, SECURITY.md, DECISIONS.md). Implemented with Claude Code, with tests and CI.

## Disclaimer
Unofficial tool, not affiliated with YouTube or Google. For personal reference and research. Respect creators' rights and YouTube's Terms of Service, and don't redistribute transcripts you don't have the rights to.

## License
MIT — see [LICENSE](LICENSE).
