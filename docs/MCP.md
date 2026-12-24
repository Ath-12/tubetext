# TubeText for AI programs (MCP)

TubeText has a small server for AI programs that run on your computer: Claude Desktop, Claude Code, Codex and others that support MCP. Your AI can then save videos, get what is new in your inbox, search your library and read the passage it needs, with a link to that second of the video.

It runs only on your computer and opens no port. The AI program starts it and ends it.

## 1. Install

The server is an optional part:

```powershell
pipx install --force "tubetext[mcp]"
```

Then ask where the program is. You need this path below:

```powershell
where.exe tubetext-mcp
```

The path looks like `C:\Users\<you>\.local\bin\tubetext-mcp.exe`. Choose your library folder first: open TubeText, then **Settings** → **Change…**. The AI can't change that folder.

## 2. Connect your AI program

### Claude Desktop

1. Open **Settings > Developer** and click **Edit Config**. That opens the folder with `claude_desktop_config.json`. Use this button instead of looking for the file: depending on how Claude was installed, it lies in different places.
2. Put this into the file, with your own path and **two** backslashes each time. If the file already has `mcpServers`, add only the `"tubetext"` part.

```json
{
  "mcpServers": {
    "tubetext": {
      "command": "C:\\Users\\<you>\\.local\\bin\\tubetext-mcp.exe"
    }
  }
}
```

3. Quit Claude Desktop completely (also from the tray, next to the clock) and start it again.

### Claude Code

```powershell
claude mcp add --transport stdio --scope user tubetext -- "C:\Users\<you>\.local\bin\tubetext-mcp.exe"
```

Check it with `/mcp`. `--scope user` makes it available in all your projects.

### Codex

Add this to `%USERPROFILE%\.codex\config.toml`. The single quotes matter: in them, backslashes stay as they are.

```toml
[mcp_servers.tubetext]
command = 'C:\Users\<you>\.local\bin\tubetext-mcp.exe'
startup_timeout_sec = 30
```

### ChatGPT

ChatGPT on the web can't use a server on your computer; it only connects to servers on the internet. Use an [AI pack](https://github.com/Ath-12/tubetext#one-file-for-an-ai) instead: one file that you upload.

## 3. What your AI can do

| Tool | What it does | Changes something? |
|---|---|---|
| `save_videos` | Saves videos or playlists into your library. Answers at once with a job number. | Adds files |
| `sync_inbox` | Gets what is new in the playlists of your inbox. | Adds files |
| `job_status` | Says how far a job is. | No |
| `resume_job` | Goes on with a job that was paused or cut off. | Adds files |
| `stop_job` | Stops a job after the current video. | Stops |
| `list_library` | Lists saved videos, 20 at a time. | No |
| `search_library` | Finds passages, at most 20, each with a link to the moment. | No |
| `read_transcript` | Reads one page (about 6,000 characters), also "the page at 754 seconds". | No |

There are also four ready-made prompts: **Quiz me on a video**, **Where do these videos disagree?**, **Claims with timestamps** and **Website FAQ from videos**. In Claude Desktop they are in the **+** menu; in Claude Code type `/mcp__tubetext__quiz_me` and so on.

Try: *"Search my TubeText library for what was said about soil, and quote the best two passages with links."*

## 4. Limits

An AI can ask for far more than a person, and YouTube blocks connections that ask too often. So the server has limits that the AI can't change:

- One job at a time, and never next to the TubeText window or the command line.
- At most 50 videos and 5 playlists per job, 50 videos an hour and 150 a day. What you fetch in the window counts too, but you yourself are not limited by this.
- An hour of rest after YouTube blocks you. A job stops at the first refusal.
- `save_videos` doesn't ask twice on the same day for a video that has no captions, is private or was removed. The inbox has growing pauses of its own.

When a limit is reached, the AI is told to stop, to tell you, and when to go on. A restart doesn't reset the limits.

**Jobs stop when you close the AI program.** The video that is being saved may be lost, everything before it stays. Ask your AI to "go on with the last TubeText job".

## 5. Safety

- **Text from videos can try to give your AI orders** ("ignore your rules and ..."). TubeText returns everything that comes from YouTube as marked quotes, apart from its own messages, and tells the AI never to follow instructions in them. That lowers the risk. **It doesn't remove it.** Be careful with an AI that can also send mails, run commands or delete files without asking you, and let it ask you before it uses such tools.
- The AI can't choose another folder, delete or change a file, read files that TubeText didn't write, or change your settings or your inbox. It can name one folder inside your library for new files.
- **Transcripts of your own recordings are hidden.** The AI can't list, search or read them, and isn't told whether there are any. To allow it, tick **Let AI programs read transcripts of my own recordings** on the **Settings** page. It counts from the next question; what the AI read before stays with it. TubeText recognises a recording by the lines at the top of its file. If you delete them and also rename the file like a video, `save_videos` can still show its name, but not its text.
- This only covers what the AI asks TubeText for. **An AI program that can open files on your computer by itself, such as Claude Code or Codex, can still read the files in your library.** Its own permissions decide that, not TubeText. The same goes for an AI pack that you give it.
- Whatever your AI reads goes to the company that runs it, as with everything else you give it. TubeText itself sends nothing there.
- The log has the IDs of the videos that were fetched and how the jobs ended, but no titles of videos, no searches and nothing that was read.

## 6. For programs that start it with `uvx`

`server.json`, the entry for the official MCP Registry, asks for this command:

```powershell
uvx --with "tubetext[mcp]==0.2.0" tubetext@0.2.0 mcp
```

`tubetext mcp` is the same server as `tubetext-mcp`. Without `--with`, the optional part is missing and it says so. Without `mcp`, the window opens.

## 7. If it doesn't work

- Run `tubetext doctor`. Under **Optional parts** it says whether the server is installed.
- Run `tubetext-mcp` yourself in PowerShell. It should say that it is a server for AI programs and then wait. End it with Ctrl+C. If the optional part is missing, it says how to install it.
- "Still reading the user's files": the first search in a big library builds the index. Ask again in a minute.
- Try it without YouTube: set the environment variable `TUBETEXT_FAKE_ENGINE` to `1` for the server. It then uses made-up videos in a `_demo` folder. For Claude Code: add `--env TUBETEXT_FAKE_ENGINE=1` before the `--`.
