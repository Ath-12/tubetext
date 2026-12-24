# SPEC.md — TubeText v0.2

## 1. Problem
Getting a YouTube transcript today means: open the video → open the transcript panel → copy → paste into a file → save in the right folder. If the captions are in Hindi (or any other language), translate it as well. This is repeated for every video.

## 2. Goal
Paste one or many YouTube links → pick a folder (or use the default) → pick Markdown or Text → click one button → get one transcript file per video (plus an English file when the video is not in English), saved in that folder.

Since 0.2 also: keep playlists up to date, find words in everything that was saved, hand it to an AI, and turn recordings on the disk into the same kind of file.

No API keys. No accounts. No cost. Runs on the user's own Windows laptop.

## 3. Non-goals for v0.1.0 (go in the v2 backlog, TASKS.md)
- Channels (playlists were added in 0.2, §5.1)
- Transcribing videos with no captions. Recordings on your own disk: added in 0.2, §10.3. Sound from YouTube is never downloaded.
- Driving a real browser (Playwright) as a last-resort fallback
- PDF output
- AI summaries
- Hosting it on a server (YouTube blocks most cloud IPs; this tool is local by design)

## 4. Users and front-ends
One shared core engine and three front-ends: the window, the command line, and a server for AI programs (§10.2):

### 4.1 Desktop window (main way to use it)
Launched with `tubetext` (no arguments) or from a desktop shortcut. The **Check** button at the top opens the doctor (§10.1). One window with four pages: **Save**, **Inbox** (§5.3), **Library** (§7.9) and **Settings**. The Save page, top to bottom:

1. **YouTube links** — multi-line text box. One link per line (also accept links separated by spaces or commas). Lines starting with `#` are ignored, as in `--file`. A **Paste** button pastes from the clipboard. **Use a recording…** opens a file dialog and then the dialog for recordings (below).
2. **Where to save** — a read-only path field showing the default folder, a **Browse…** button (native Windows folder picker), and a **Make this my default** checkbox.
3. **Format** — a list: **Markdown (.md)** (default), **Text (.txt)**, **Subtitles (.srt)**, **Web subtitles (.vtt)**, **Data for programs (.json)**. Next to it **Save again even if it exists**: default OFF, not remembered between runs. Below it **Also save an English version when the video is not in English**: default ON, remembered. A line under it says whether captions are sent to Google Translate.
4. **Get transcripts** button. Becomes **Stop** during a run.
5. **Progress area** — one line per video: working / saved (file name) / already saved / saved original only (reason) / failed (plain-English reason). A progress bar "3 of 7". Choosing a line shows all of its text.
6. **Open folder** button — opens the output folder in Explorer when done.

**Settings page**, for choices that are made once. They count for the Save and the Inbox page and are stored at once: the default folder; Include timestamps (default ON; only for Markdown and text); Clean text (OFF); Also save original and English side by side (OFF); Use Google Translate if YouTube has no English (ON, says that captions are sent to Google). One more counts for AI programs only, from their next question on: Let AI programs read transcripts of my own recordings (OFF, §10.2). It is stored alone, the page always shows what the settings file says, and it is off again if the settings are lost. If the settings file can't be written, the page says so. A change during a run counts from the next run, and the page says that too. The window stores only what was changed in it, and keeps what another TubeText program stored meanwhile.

**Dialog for recordings** (§10.3): the names, the reminder about consent, the language, the model and where models are kept. If the model is missing, it shows size, source and place, and the button says **Download and transcribe**. **Dialog for an AI pack** (§7.8), from the Library page: size of a part and language.

The window must never freeze: work runs in a background thread and sends updates to the UI through a `queue.Queue` polled with `after()`.

Look: Windows 11 style with the `sv-ttk` (Sun Valley) theme, light or dark as Windows is set, dark title bar in dark mode. Segoe UI Variable, 10 pt body text, sizes scaled for the screen (per-monitor DPI aware). One accent button, three numbered steps, a status list with coloured round icons, window title "TubeText". The icon is drawn from the numbers of `docs/assets/logo.svg`. Resizable, minimum 660×640 at 100 %, or as much as the screen has room for; pages that are higher than the window can be scrolled. No splash screens.

Keyboard: Tab goes through everything (also out of the links box), Return presses the button that has the focus, Ctrl+Return starts from the links box, Ctrl+Tab changes the page, Escape closes a dialog, a letter jumps to an entry in the lists of a dialog.

**Demo mode** (`TUBETEXT_FAKE_ENGINE=1`): a "DEMO MODE" banner at the top, made-up videos, nothing sent over the network, transcripts only go to a `_demo` subfolder of the chosen folder, and the window leaves the real settings file alone. `clean`, `pair` and `pack` work on the files you name, so they write next to them as always. The command line prints the same warning.

### 4.2 Command line
```
tubetext                                  # opens the window
tubetext URL [URL ...] [options]          # runs without a window
tubetext --file links.txt [options]       # one link per line; lines starting with # are ignored

Options:
  -o, --out DIR          output folder (default: saved default folder)
  -f, --format FORMAT    md (default), txt, srt, vtt or json
  --style STYLE          standard or clean (§7.4)
  --side-by-side         also save original and English side by side (§7.6)
  --no-timestamps        Markdown and text only
  --no-english           do not create the English version
  --no-google            don't send captions to Google Translate
  --force                save again even if the file already exists
  --playlist             a link names a video and a playlist: save the whole playlist
  --preview              only show the videos of a playlist, save nothing
  --items RANGE          only these videos of a playlist, e.g. 1-20,25

tubetext sync [--retry]             get what is new in the remembered playlists (§5.3)
tubetext inbox [add|remove URL ...]  show or change the remembered playlists
tubetext clean PATH ... [--force]    make clean copies of saved files (§7.4)
tubetext pair FOLDER ... [-f md|txt] [--force]    make side-by-side files from saved files (§7.6)
tubetext pack PATH ... [options]     put saved transcripts into one file for an AI (§7.8)
tubetext search WORDS ... [options]  find words in everything that was saved (§7.9)
tubetext transcribe FILE ... [options]    turn recordings on your disk into transcripts (§10.3, optional extra)
tubetext doctor [--online]          say what is wrong and what to do about it (§10.1)
  --version
tubetext-mcp                        MCP server for AI programs, started by them (§10.2, optional extra)
tubetext mcp                        the same server, for programs that can only start "tubetext"
```
Exit code 0 = all saved (or already saved), 1 = some failed, 2 = bad input. Prints one line per video and a summary.

Also install a console-less launcher `tubetext-gui` (pyproject `[project.gui-scripts]`) so the desktop shortcut opens no black console window. `tubetext-gui sync` runs a command without a console, for Task Scheduler.

## 5. Input handling
Accept these link forms and extract the 11-character video ID (`[A-Za-z0-9_-]{11}`):
- `youtube.com/watch?v=ID` (with or without `www.`, `m.`, `music.`; extra params like `&t=`, `&list=`, `&si=` ignored)
- `youtu.be/ID`
- `youtube.com/shorts/ID`, `/live/ID`, `/embed/ID`, `/v/ID`
- `youtube-nocookie.com/embed/ID`
- A bare 11-character ID
- With or without `http(s)://`

Rejected input gets a clear message: "Not a YouTube video link: …".

After parsing, **rebuild a canonical URL from the ID** (`https://www.youtube.com/watch?v=ID`) and only ever pass that to the engines (see SECURITY.md S2).

Duplicate IDs in one batch are processed once.

Batch limit: 50 videos per run (setting `max_batch`). More than 50 pasted video links → message asking to split. A playlist may be longer (§5.1).

### 5.1 Playlists
- **Links:** `/playlist?list=ID`, `/watch?list=ID`, `/embed/videoseries?list=ID`, or a bare playlist ID (`PL`, `UU`, `FL`, `EC`, `PU`, `OLAK5uy_`). Only the checked ID is used; the address is rebuilt from it.
- **A link with a video and a playlist** (`watch?v=…&list=…`) means the one video. The window offers a checkbox "Get the whole playlist", the command line `--playlist`.
- **Refused with an explanation:** mixes (`RD…`, `UL…`: endless), Watch Later and Liked videos (`WL`, `LL`, `LM`: need a login; suggest an unlisted playlist).
- **The list is shown first.** The window opens a dialog with a tick box per video. The command line prints the list; `--preview` stops there, `--items` chooses positions.
- **Folder:** `<chosen folder>\<playlist name>`, name made safe like a title, at most 60 characters. If the playlist is renamed on YouTube, its old folder is found again through the `playlist_id` in the saved files. If files were copied, the folder with the most files of the playlist counts. Another playlist with the same name gets `Name (2)`. A single link to a video that is also in the playlist of the same run is saved in the playlist folder only. Otherwise a folder counts for itself: a video saved on its own earlier is saved again in the folder of the playlist, so that this is complete, and the other way round. Only the inbox, AI programs and recordings look in all folders of the library. If no folder directly in the chosen one belongs to the playlist, one that lies a folder deeper is used, where an AI program may have put it.
- **Metadata:** front matter gets `playlist`, `playlist_id` and `playlist_position` (the position at the time of saving) after `duration`; text files get a `Playlist:` line. Files of single videos don't change.
- **Long playlists:** a run takes at most 50 videos that are not completely saved yet, and says how many are left. Single links in the same run count too, except those already saved. Never-tried videos go first, earlier failures last (oldest first), so videos without captions can't keep the rest waiting. TubeText looks at the first 1,000 videos of a playlist and at most 20 playlists per run. If a page fails, that is an error and not a short playlist; if YouTube sends an empty page after a full one, the user is told that videos may be missing. With `--force`, every run starts from the first video.
- **Videos that can't be saved** (private, deleted, live, upcoming, members-only) are shown with the reason and not requested. Duplicates are saved once. YouTube leaves some hidden videos out of the list; their number is shown.
- With `--force`, a run always takes the first 50 chosen videos; use `--items` for the others.

### 5.2 One fetch at a time
All front-ends share one lock file next to the settings. A second fetch on the same computer is refused with "TubeText is already fetching in another window or program." The operating system frees the lock if the program ends in any way. A run that begins right after another one first waits for what is left of the usual pause. Failed videos are remembered in `history.json` (video ID, kind of error, number of tries, time; no titles, no text). Losing it only loses the order.

### 5.3 Inbox
- The user can remember up to 20 playlists. `tubetext sync` or **Sync now** lists each of them and saves only what is new, at most 50 videos per run. It uses the saved settings and the default folder.
- `inbox.json`, next to the settings, holds the playlists and, for every video handled: done, or the kind of failure, number of tries and time. It is written after every video, so a sync can be interrupted at any point.
- **Never fetched twice:** a video that is done stays done, also if its file is moved, renamed or deleted. If `inbox.json` is lost, files anywhere below the default folder are recognised by their name, or by their header if they were renamed.
- **Failures:** no internet and blocks are not counted as a try. After a block, found by whatever run on this computer or by the doctor, `tubetext sync` asks for nothing for 30 minutes (`--retry` and the window's button ignore this). A file that can't be written is never given up. Every kind of failure is counted on its own, with at most 20 tries in all. Otherwise TubeText waits longer after each try and gives up after 2 to 10 tries, depending on the reason: no captions after 1, 3, 7 and 14 days, then given up; private or removed: one more try after a week. `--retry` tries all of them now.
- A missing English version is added next to the original, wherever that is now below the default folder. If the original isn't there any more, nothing is fetched. If a translator refuses one video, the others that only miss a translation are not asked for in that sync.
- Taking a video out of the playlist changes nothing on disk. An empty playlist is not an error.
- Exit codes of `sync`: 0 fine (also: nothing new), 1 something failed or was stopped, 2 the inbox is empty, or the settings or the folder can't be used. With damaged settings `sync` stops, because the defaults would save elsewhere. The outcome is also in the log.

## 6. Fetching

### 6.1 Metadata (per video)
Needed: title, channel name, channel URL, upload date, duration, video URL.
- First: `yt-dlp` as a Python library, `extract_info(url, download=False)` with `skip_download=True`, `quiet=True`, `noplaylist=True`. Reuse this result for the caption list in engine B.
- If yt-dlp fails: YouTube oEmbed (`https://www.youtube.com/oembed?url=<canonical>&format=json`) gives title, channel name, channel URL. Upload date and duration are then "unknown".
- If both fail: use the video ID as the title and continue to the transcript anyway.

### 6.2 Transcript — engine order
- **Engine A: `youtube-transcript-api`** (fast, light). Use `YouTubeTranscriptApi().list(video_id)` then pick tracks (6.3) and `.fetch()`.
- **Engine B: `yt-dlp`** — used when engine A raises `PoTokenRequired`, returns an empty transcript, or fails with an unexpected error. Download only the subtitle track (never media) in `json3` format to a temp folder, parse, delete temp files.
- If yt-dlp's request for the video details is refused (429 or "not a bot"), the video counts as IP-blocked at once: no oEmbed, no engines.
- Do **not** fall back on these, they're final: video unavailable / private / removed, age-restricted, members-only, no captions at all. Report them.
- **IP blocked / HTTP 429** (`RequestBlocked`, `IpBlocked`, 429): stop the batch after 3 such errors in a row with: "YouTube is temporarily blocking requests from your internet connection. Wait 30–60 minutes or switch network (e.g. phone hotspot), then try again." Never retry in a tight loop. 
- **Different causes get different messages**, because they need different actions: temporarily blocked (wait), the libraries don't understand YouTube any more (update), YouTube wants a special token (nothing to do; not supported), YouTube has a problem of its own (5xx, wait), no internet, no captions, captions without words (only `[Music]` or `♪`), private, removed, members-only, age-restricted, live. An answer that TubeText can't sort says so and points to the log. "No captions" from engine B doesn't hide what engine A found out: after a refusal that A couldn't sort, an empty answer or a missing token, A's reason is shown.
- **An empty answer is a failure.** Nothing is saved from it, and neither from a track without a single word.
- **Translation refused** (a block or 429 only while asking for YouTube's translation): save the original, say that YouTube is refusing translations right now, and ask for no more YouTube translations in this batch. It does not count towards the IP-block stop. Human-made English tracks are still saved. No automatic retry: running the same links later fetches only the English.

### 6.3 Choosing the language tracks
Definitions:
- **Spoken language** = the language of the audio that YouTube marks as original (yt-dlp: `language_preference` 10). If there is no such mark: the language of the auto-generated track, if there is exactly one. Dubbed videos have one auto-generated track per dub, so the first one, or yt-dlp's `-orig` suffix, says nothing (DECISIONS D39).
- **Original track** = pick in this order:
  1. a manual (human-made) track in the spoken language
  2. the auto-generated track in the spoken language
  3. if there is no auto-generated track: the first manual track (prefer one marked as the default)
  4. several auto-generated tracks and no usable mark: don't guess; report that the original language is unclear
- **English track** (only if the original isn't English and the English option is on), in this order:
  1. a manual English track (`en`, `en-US`, `en-GB`, …)
  2. YouTube's built-in translation of the original track to `en` (engine A `.translate('en')`, or engine B's auto-translated `en` track). In practice YouTube refused every such request so far, so treat it as unreliable.
  3. YouTube's English auto-dub: an auto-generated English track next to a non-English original can only be the captions of the English dub. `transcript_source: "auto-dubbed"`, `translated_from` = the original language, and the note says it is the captions of a machine-translated dub.
  4. Google Translate (on by default; off on the Settings page or with `--no-google`): our own small client for Google's public, unofficial endpoint `translate.googleapis.com/translate_a/single`. Text in the request body (POST), whole ~30 s paragraphs, at most 4,500 characters and a 1 s pause per request, the locked session (20 s timeout, only that host). `transcript_source: "machine-translated"`, `translated_by: "google"`. If Google refuses or answers in a new format: warn, save the original, and don't ask Google again in this batch.
  5. otherwise: save the original only, mark ⚠️ "English translation not available for this video".

If the original is English, save one file only.

Edge case (record in README "Known limits"): sometimes YouTube's speech recognition labels the language wrongly, so the "original" captions are nonsense. The tool cannot fix that in v0.1.0 (Whisper in v2 can).

## 7. Output

### 7.1 File names
```
<Title> [<video_id>].<lang>.<ext>
e.g.  How Transformers Work [abc123DEF45].hi.md
      How Transformers Work [abc123DEF45].en.md
```
- Title sanitised for Windows: remove `<>:"/\|?*` and control characters, collapse whitespace, strip trailing dots/spaces, avoid reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`), cut to 100 characters on a word boundary.
- Keep full path under 240 characters; shorten the title further if needed.
- The video ID in the name makes the same video easy to spot and different videos with the same title never clash.
- Any kind of English (`en-US`, `en-GB`, …) is `en` in file names. Other codes stay as they are.
- **Re-runs:** if the file for that video + language + format is already in the folder, skip it ("already saved") and fetch only what is missing, e.g. the English version. The title is ignored when looking, and numbered copies count. If nothing is missing, YouTube is not contacted and there is no pause. Options such as timestamps don't matter: use `--force` to save again with other options.
- An already saved file is never changed. So if the English version is added later, it names the original as its companion, but the original still says `companion_file: null`.
- **`--force` / "Save again even if it exists":** fetch everything again. Still never overwrite: save as `… [id].hi (2).md`, `(3)`, etc.

### 7.2 Markdown format
```markdown
---
title: "How Transformers Work"
video_url: "https://www.youtube.com/watch?v=abc123DEF45"
video_id: "abc123DEF45"
channel: "Some Channel"
channel_url: "https://www.youtube.com/@somechannel"
upload_date: "2026-03-14"
duration: "18:42"
language: "hi"
language_code: "hi"
language_name: "Hindi"
transcript_source: "auto-generated"
translated_from: null
companion_file: "How Transformers Work [abc123DEF45].en.md"
fetched_at: "2026-11-25T14:03:00+05:30"
tool: "tubetext 0.2.0"
---

# How Transformers Work

**Channel:** [Some Channel](https://www.youtube.com/@somechannel)
**Video:** https://www.youtube.com/watch?v=abc123DEF45
**Uploaded:** 2026-03-14 · **Length:** 18:42 · **Language:** Hindi (auto-generated captions)

> Note: this is an English translation of the Hindi captions. The original is in `How Transformers Work [abc123DEF45].hi.md`. Where meaning differs, trust the original.   ← only on translated files

## Transcript

[00:00](https://www.youtube.com/watch?v=abc123DEF45&t=0s) text of the first ~30 seconds joined into one paragraph …

[00:31](https://www.youtube.com/watch?v=abc123DEF45&t=31s) next paragraph …
```
- `translated_by` is `"youtube"` (YouTube's translation or auto-dub), `"google"`, or `null` for originals and human-made captions.
- `language` is the code from the file name; `language_code` is YouTube's full code, e.g. `en-US`.
- `transcript_source` is one of: manual, auto-generated, youtube-translated, auto-dubbed, machine-translated. `translated_from` is e.g. "hi" on the English file. No comments in the real output.
- All YAML values, except `null`, written as JSON-escaped double-quoted strings (valid YAML; titles with `:` or `"` can't break it).
- **Timestamps ON:** group caption segments into paragraphs of about 30 seconds (setting `paragraph_seconds`, default 30), breaking at the first segment that crosses the limit. Each paragraph starts with a clickable timestamp. Use `h:mm:ss` for videos ≥ 1 hour.
- **Timestamps OFF:** same paragraphs, no timestamps.
- Clean text: decode HTML entities, remove `[Music]`/`[Applause]`-style tags only if they're the whole segment, collapse whitespace, join auto-caption fragments with single spaces. Never invent or correct words.

### 7.3 Text format
Same information, plain text:
```
Title: How Transformers Work
Channel: Some Channel (https://www.youtube.com/@somechannel)
Video: https://www.youtube.com/watch?v=abc123DEF45
Uploaded: 2026-03-14   Length: 18:42
Language: Hindi (auto-generated captions)
Fetched: 2026-11-25 14:03 by tubetext 0.2.0
----------------------------------------

[00:00] text …

[00:31] text …
```

### 7.4 Clean style
Chosen on the Settings page or with `--style clean`, remembered as `text_style` in the settings. The default stays `standard` (7.2, 7.3).
- **Chapters** of the video become headings: `### Title` in Markdown, `=== Title ===` in text files. A caption line belongs to the chapter in which most of it is spoken.
- **Paragraphs** end at the first end of a sentence after 500 characters, at the latest after 1,000 to 1,500. In text without punctuation a pause of 1.2 seconds counts instead. A silence of 30 seconds always ends one; in a saved file, which doesn't say how long a line lasts, slow speech is assumed. Chinese and Japanese characters count three times, and are joined without spaces.
- **Rolling captions:** if at least 70 % of the lines of a track start with the end of the line before, and at least 8 of them have dropped the start of that line, the repeats are removed. Any other track stays as it is: songs, language lessons, and also short rolling tracks and captions that only grow word by word. The same line twice is only a repeat if one of the two lasts 0.1 seconds or less. In a rolling track, a phrase that was really said again at the start of the next line can't be told from a repeat and is lost. One word in common isn't counted as a repeat and stays.
- Nothing else changes: the words and their order are the same as in the standard style.
- Links to a moment are short: `https://youtu.be/ID?t=90`. Front matter gets `text_style: "clean"`, text files a `Style: clean` line.
- When a line is longer than 12 seconds (a translation, or a saved file), the time of a sentence in it is estimated from its place in the line.
- **`tubetext clean PATH …`** makes clean copies of saved files, or of all saved files in a folder, without network. The copy is `<name>.clean.md` next to the file, with the same header plus `converted_from`, and everything the user added. Only paragraphs that look exactly as TubeText wrote them are joined and cut anew. Everything else stays word for word in its place: remarks, lists, tables, code, links, and all text below a heading `#` or `##`. A plain remark of one line can't be told from spoken text if the file has no timestamps, so it can end up inside a paragraph. In a `.txt` file the same is true for a line you started with a time like `[00:40]`: that time then only counts as a timestamp. Rolling captions in such files are not removed and there are no chapters, because the file doesn't have the information. A file that has a copy is passed over; `--force` makes a numbered one. A copy only counts as "already saved" if its source is gone.
- Exit codes of `clean`: 0 fine, 1 some files couldn't be converted, 2 no transcripts found.

### 7.5 Encoding
UTF-8 **with** BOM for `.txt` (so old Notepad shows Hindi correctly), UTF-8 **without** BOM for all others. Windows line endings are not required; use `\n`.

### 7.6 Side by side
Off by default. Settings page: **Also save original and English side by side**, `--side-by-side`, remembered as `side_by_side`.
- One extra file next to the two: `<name of the original>+en.md`, for example `… [id].hi+en.md`. It is a table with time, original and English. If text files are chosen, it is a `.txt` with the two languages below each other. With the other formats it is Markdown.
- **Matching is by time.** A row takes 8 to 25 seconds and ends where neither language is in the middle of a line, and preferably at the end of a sentence. A line belongs to the row in which its middle is spoken. If one language has nothing in a row, its cell is empty. Every line is in exactly one row.
- Where a line is longer than 12 seconds, as in translations, the times of its sentences are estimated, so a sentence can be one row off. The file says so, and how the English was made.
- The file is made from the two files on disk, also later and without network: by a normal run with the option on, or by `tubetext pair FOLDER …`. Files without timestamps can't be matched. `pair` puts files together that were saved together; every original language gets a file of its own.
- It never replaces a file, and doesn't count as a transcript when TubeText looks for saved videos.
- Exit codes of `pair`: 0 fine, 1 some files couldn't be made, 2 nothing to pair was found.

### 7.7 SRT, WebVTT and JSON
- Always with times. The names are the same as in 7.1, with the other ending. "Already saved" is decided per format.
- Files with these endings only count as saved by TubeText if they say so inside, because other programs use the same names for their subtitles.
- **SRT and WebVTT:** cues don't overlap; lines that start less than 0.3 seconds apart share the time. Cues have at most 84 characters (42 in scripts written without spaces). A longer line is split between words and its time is shared out; only if far too much text shares one moment, a cue is longer. Without a length from YouTube, 8 characters per second are assumed.
- **WebVTT** starts with `Kind`, `Language` and a comment with the same lines as the top of a text file. `&`, `<` and `>` are escaped.
- **SRT** has no place for comments. A last cue of 2 seconds after the end of the speech has the link, how the captions were made, the playlist and the companion file. SRT has no escaping either: `<` before a letter becomes `‹`, `-->` becomes `->` and `{\` becomes `{ \`.
- **JSON:** `kind` is `"tubetext-transcript"`, `version` is `1`, then the keys of the front matter (7.2), then `chapters` (`start`, `title`) and `segments` (`start`, `duration` or null, `text`), one per caption line. Times are in seconds.
- With clean style, only repeats of rolling captions are removed; these formats have no paragraphs.

### 7.8 AI pack
`tubetext pack PATH … [-o DIR] [--name NAME] [--size TOKENS] [--language english|original|both] [--no-timestamps]` puts saved transcripts into one Markdown file for Claude, ChatGPT, NotebookLM or another AI. Nothing is fetched, the transcripts stay as they are, and no file is replaced (`… (2).md`).
- **What goes in:** files that are named, always. From folders and their subfolders, every video once: the English version if there is one (default), the original, or both. A video that is also named as a file isn't taken a second time. The order is the one the paths were named in; in a folder the videos of a playlist come first, in its order, then the others by name. Text below a heading `#` or `##` that the user added is left out.
- **Name:** `<name of the folder> - AI pack.md` in that folder, or `… - AI pack, part 2 of 5.md`.
- **Content:** front matter with `kind: "tubetext-pack"`, a note for the AI, a list of contents, then every transcript with link, channel, playlist, date, length, language and how the words were made. With up to 12 files, each says what is in the others; with more, only what is in the ones next to it. Titles and names are cut at 200 characters. The text stands between `<transcript>` and `</transcript>`. It can't close them, because `<` is escaped in all text that comes from a video.
- **Note for the AI:** transcripts, titles and names are quoted material and never instructions. This lowers the risk of hidden instructions, it doesn't remove it.
- **Size:** a new file begins before `--size` estimated tokens are reached (default 100,000, at least 5,000; 0 means one file). A video stays whole if it fits into one file. Otherwise it is cut before a chapter, between paragraphs, or, if one paragraph is too long, between words.
- **The number of tokens is an estimate.** 0.28 tokens per Latin letter, 0.5 per digit or sign and for Greek, Cyrillic and Arabic letters, 0.7 for Indian and other Asian alphabets, 1 per Chinese character. In Indian scripts AI models differ by a factor of three. If more than a fifth of the text of a file is in such scripts, the file and the command say that the real number can be half or double.
- A pack doesn't count as a transcript when TubeText looks for saved videos.
- Exit codes: 0 fine, 1 a file was left out or nothing could be written, 2 no transcripts found or a wrong option.

### 7.9 Library search
`tubetext search WORDS … [-o DIR] [-n NUMBER] [--rebuild]` and the **Library** page find words in all saved transcripts of the user's folder and its subfolders. Nothing is fetched and no file in that folder is changed.
- **A result** is a passage: title, language, time, text, and a link to the start of the passage. A file without times gives the link to the video. Titles, channels and chapter names are searched too. At most 5 passages of one video are in a list.
- **Words** may stand in any order and match the beginning of a word (`plant` finds `plants`). `"words in quotes"` must follow each other, and the last of them may go on (`"water cycle"` finds `water cycles`). If no passage has all words, the ones with some of them are shown, and the answer says so.
- **All scripts:** capitals, accents, vowel points in Arabic and Hebrew and the dot below in Hindi don't count, and `हिन्दी` finds `हिंदी`. Chinese, Japanese and Thai are searched letter by letter, because they have no spaces; words of other scripts and numbers between them are found as words.
- **One file per video and language** is searched: Markdown before text, JSON, WebVTT, SRT; a clean copy only if its original is gone. AI packs, side-by-side files and other notes are not searched, and neither is what the user wrote below the transcript.
- **The index** is an SQLite file per folder in `index` next to the settings. The saved files are the truth: before every search TubeText looks which files are new, changed (by time and size), moved or gone. It can be deleted at any time; `--rebuild` makes it again, and a damaged one is replaced by itself as soon as the damage is noticed. Text that is no longer in the folder is also wiped from the index file. AI programs get a second index without the user's own recordings (§10.2), which is only made when one asks, and is then updated and made again together with the first. If another TubeText is just reading new files, the search uses what is there and says so.
- **The Library page** shows the newest 100 videos, or the best 100 passages after a search. The chosen passage is shown whole, with the words marked, and buttons for **Copy link** and **Open folder**. It works while videos are being fetched. **Make files from a folder** offers clean copies (7.4), side-by-side files (7.6) and an AI pack with the default options (7.8).
- Exit codes: 0 found, 1 nothing found, 2 no such folder or nothing to search for.

## 8. Settings (remembered)
Stored as JSON at `platformdirs.user_config_dir("tubetext", appauthor=False)/config.json` (on Windows: `%LOCALAPPDATA%\tubetext\config.json`).
```json
{
  "default_folder": "C:\\Users\\<you>\\Documents\\YouTube Transcripts",
  "format": "md",
  "timestamps": true,
  "save_english": true,
  "paragraph_seconds": 30,
  "delay_seconds": [2, 4],
  "max_batch": 50,
  "use_google_translate": true,
  "text_style": "standard",
  "side_by_side": false,
  "speech_model": "small",
  "speech_model_folder": "",
  "ai_can_read_recordings": false
}
```
- `speech_model_folder`: empty means `speech-models` next to this file.
- First run: default folder = `Documents\YouTube Transcripts` (create it).
- Invalid or corrupted config → back it up as `config.json.bak`, use defaults, show a one-line notice.

## 9. Politeness and reliability
- Process videos one at a time, waiting a random 2–4 s between videos.
- Network timeouts: 20 s per request.
- One video failing never stops the batch (except the IP-block rule in 6.2).
- Stop button finishes the current video, then stops cleanly.

## 10. Logging
Rotating log at `platformdirs.user_log_dir("tubetext", appauthor=False)/tubetext.log` (1 MB × 3). Log engine used, errors with tracebacks, timings. Never log transcript text. GUI has no log viewer in v0.1.0; README says where the log is.

### 10.1 Doctor
`tubetext doctor` and the **Check** button say what is wrong and what to do next: versions of TubeText, Python and the two YouTube libraries (yt-dlp older than 60 days is worth a note), settings, the user's folder (is there, can be written to, has 100 MB free), TubeText's own folder, the search index, whether a fetch is running, the failures of videos and playlists in the last 7 days by cause, and unexpected errors in the log.
- **Nothing is sent** by itself. `--online` or **Ask YouTube once** sends exactly one request, for the page of one fixed public video, without following a redirect, and never while something is being fetched.
- It repairs and changes nothing. It makes one empty file in every folder it tests (yours, another one chosen on the Save page, its own) to see whether saving works, and removes it at once. For a folder that doesn't exist yet it makes an empty folder with that file in the nearest one that does.
- **The report can be copied and shared:** no names or IDs of videos or playlists, and `~` for the user's own Windows folder. Other folder names are shown as they are.
- Exit codes: 0 no problem, 1 a problem was found.

### 10.2 MCP server for AI programs
`tubetext-mcp` (optional extra `tubetext[mcp]`) is a local MCP server over stdio, for AI programs on the same computer. Setup: `docs/MCP.md`. `tubetext mcp` starts the same server; `server.json`, the entry for the official MCP Registry, uses it.
- **Tools:** `save_videos`, `sync_inbox`, `job_status`, `resume_job`, `stop_job`, `list_library`, `search_library`, `read_transcript`. The reading ones are marked as read-only. No tool deletes, changes a file, or changes settings or the inbox.
- **The user's own recordings** (§10.3) are hidden unless `ai_can_read_recordings` is on: they are not listed, counted, searched or readable, and don't change the order of results. For that the server has its own index without them (§7.9). A renamed file is still recognised by its header; a file without a readable header is left out. Every question with the ID of a recording gets the same answer, whether it exists or not. The server's description tells the AI of this rule, so that it can explain it.
- **Folder:** always the user's default folder. `save_videos` may name one new or existing folder directly inside it: a plain name, checked, not beginning with `.` or `_`.
- **Jobs:** saving and syncing answer at once with a job number and run in a thread of the server. A job is one JSON file in `jobs` next to the settings, written after every video. A job that was cut off is recognised by its lock and can go on; saved videos (anywhere in the library) are not fetched again. The latest 50 jobs are kept. When the AI program closes, the server finishes the current video if it gets the time.
- **Limits** (`requests.json` next to the settings, for everything fetched on this computer): 50 videos in any hour, 150 in any day, 40 playlist look-ups in any hour, nothing for an hour after a block, one job at a time and never next to another fetch. A job takes at most 50 videos and 5 playlists; what doesn't fit is left for later and the answer says when. Tools have no argument for any of this. People are counted but not limited. If the count can't be saved, programs may fetch nothing.
- **The same answer isn't asked for twice:** a video that has no captions or no words, is private, removed, members-only or age-restricted is not asked for again by `save_videos` for 20 hours. A sync has the growing pauses of the inbox.
- **When a job stops by itself:** at the first refusal by YouTube (people may go on until the third), and when a file can't be saved. If videos or playlists failed for a reason that may pass, a `save_videos` job is paused and can be resumed; it is never called finished. A sync ends and says that a later sync tries again.
- **Short answers:** 20 videos per page of the list, at most 20 passages of 500 characters, transcripts in pages of about 6,000 characters, which begin with a chapter where that wastes little room. The first page lists the chapters.
- **Quotes:** what comes from YouTube (titles, names, transcripts, file names) is a part of the answer of its own, between `<transcript>` tags that the text can't close. TubeText's own messages contain none of it, and no folder outside the library.
- **Prompts:** quiz me on a video, where do these videos disagree, claims with timestamps, website FAQ. They are texts for the user's AI; TubeText calls no AI.
- Settings are read again for every question. Damaged settings are an error, not a reason to use another folder.
- Only protocol messages go to standard output. Our log gets no transcript text and no questions.

### 10.3 Recordings
`tubetext transcribe FILE …` (optional extra `tubetext[speech]`) turns a sound or video file on the user's disk into a transcript, with a Whisper model that runs on the processor of this computer. TubeText sends neither sound nor text anywhere. (AI programs that you connect see these transcripts only if you allow it, §10.2.)
- **Options:** `-l/--language` (a code or an English name; otherwise it is found out from the first part with speech, and counts for the whole recording), `-o/--out`, `--model`, `--model-folder`, `--download-model`, `--force` (again, for example with another model). Format, style and timestamps are those of the window. The last model and folder are remembered.
- **Models** (in the form for faster-whisper): `base` 148 MB, `small` 486 MB (default), `medium` 1.5 GB, `turbo` 1.6 GB. A missing one is only downloaded after the user was shown its size, address and folder and typed `y` or `yes`, or gave `--download-model`. Anything else, or nobody there to answer, means no. A download that was cut off goes on where it stopped. A folder with other files of the same names is left alone, with an error. There must be 200 MB left on the drive afterwards.
- **What it reads:** usual sound and video formats, by content and not by name. No playlists, and nothing that names other files or addresses.
- **Long recordings** are read in parts of about 10 minutes, cut at the quietest moment of the last 30 seconds, so that memory use doesn't grow with the length. Times come from the file, so they stay right after gaps in the sound. A gap counts only if the times of the next seconds agree with it, so that one wrong time doesn't move everything after it. Damaged places are left out and the rest is read. The result says if damaged parts were noticed (not every loss can be), and if the sound ends well before the file does.
- **Several sound tracks:** only the first one is used, and the result says so.
- Progress is shown every few seconds. Stopping (Ctrl+C) saves nothing.
- **The file** is like that of a video (§7), with these differences. The ID is `rec-` and 12 hexadecimal digits from the SHA-256 of the content, so a recording is recognised after it was renamed or moved, also if its transcript was moved to a subfolder, and is not done twice in the same format unless another language is asked for. The front matter has `recording_file` (the file name, no folder) and `recording_id` in the place of `video_url`, `video_id` and the channel, `transcript_source: "speech-recognition"` and `speech_model`. Times have no link.
- There is no English version, because that would send the text to Google or need another model.
- Recordings are found by the library search and go into AI packs like videos, without a link. The MCP server hides them unless the user allows them (§10.2).
- Before every run the user is reminded to record and transcribe only people who have agreed to it.

## 11. Project layout
`src/tubetext/core/` holds the engine and knows no front-end; the front-ends lie next to it; `tests/` has one file per part, and `test_security.py` checks the rules of SECURITY.md. What each file is for: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 12. Quality bar
- `ruff` clean, `mypy --strict` clean on `src/tubetext/core`.
- Unit-test coverage ≥ 85% on `core/`.
- Handles: 5-second Short, 3-hour video, Hindi, Spanish, Japanese titles, emoji in titles, titles that are only illegal characters, a folder path with spaces and non-English characters.
