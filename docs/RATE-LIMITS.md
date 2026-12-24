# How much can I fetch?

**Fact:** YouTube publishes no limit. It decides on its own when a connection has asked too often, and it can change that at any time.

## Built in

- One video at a time, with a random 2–4 second pause between videos.
- At most 50 videos per run, also for a playlist.
- One fetch at a time per computer: a second window or command is refused until the first is done.
- Reading a playlist takes about one request per 100 videos, plus one or two, with a second between them. At most 1,000 videos are read, and at most 20 playlists per run.
- Syncing the inbox asks for every remembered playlist. Once or twice a day is enough. Videos that failed for their own reasons are tried again after growing pauses, not at every sync. After a block, `tubetext sync` waits 30 minutes before it asks again.
- A stop after 3 blocked videos in a row.
- After YouTube refuses one translation, no more translations are asked for in that run.

- AI programs that use the MCP server get at most 50 videos an hour and 150 a day, 40 playlist look-ups an hour, and nothing for an hour after a block. Everything fetched on this computer counts, also by you, and a restart doesn't reset it. These numbers are our own careful choice, not a rule by YouTube.
- `tubetext doctor` sends nothing. `tubetext doctor --online` sends one request, and none while something is being fetched.

## Guidance, not a guarantee

- Fetch about 20 videos per run.
- Take a 15–30 minute break between big runs.
- Don't run the same links again and again. Already saved files are skipped, but missing English versions are asked for again each time.
- If you are blocked, wait 30–60 minutes (sometimes longer) or switch network. A phone tethered to the same home Wi-Fi is the same connection.
- YouTube often refuses its own translation. Then the English comes from YouTube's English auto-dub, if there is one, or from Google Translate. If both fail you get the original only; run the same links later to fetch just the English.

## Why not on a server?

YouTube blocks most cloud and datacenter addresses for transcript requests. Run TubeText on your own computer.
