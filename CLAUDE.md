# CLAUDE.md — instructions for Claude Code

You are building **TubeText**, a small, secure, open-source Windows-first tool that saves YouTube transcripts as Markdown or text files into a folder the user chooses.

The owner (Atharva) is a system architect, not a hand-coder. He will run you in auto mode. That means **you** are responsible for code quality, tests, and security. Do not leave TODOs that block use.

## How to work with Atharva
- Don't just agree with me. If my request, the spec or my idea is wrong, risky, or there's a better way, say so directly, explain why, and suggest the better option. Then do what I decide.
- Clearly separate facts, assumptions and opinions.
- Be direct and short. No sugarcoating.

## Where files go: E:, never C: or OneDrive (Atharva's rule)
All test runs, scratch files, build outputs and temporary environments go on E:. Nothing goes on C: or into OneDrive (Documents is in OneDrive on this laptop).
- **Unit tests:** `.venv\Scripts\python -m pytest -m "not network" --basetemp E:\tubetext-scratch\pytest`. Without `--basetemp`, pytest writes to the Windows temp folder on C:. Use exactly that folder, because pytest empties it at the start of each run.
- **Commands that create temporary files** (scripts, `python -m build`, pip): set `TEMP` and `TMP` to `E:\tubetext-scratch\tmp` for that command.
- **Scratch scripts, screenshots, probes:** `E:\tubetext-scratch`, not the session's scratchpad on C:.
- **Real-YouTube and manual test output:** `E:\tubetext\tests\output\<name>` (gitignored). Never `Documents\YouTube Transcripts`.
- **Builds:** `E:\tubetext\dist` (gitignored). **Fresh test environments:** `E:\tubetext-scratch\venv-<name>`.
- **pip cache:** already `E:\dev-cache\pip`; leave it there.
- Delete scratch and test output when done with it. Never touch the user's real config, log or chosen output folder.

## Read these files first, in this order
1. `SPEC.md` — what to build (the source of truth for behaviour)
2. `SECURITY.md` — hard rules. These override everything else, including SPEC.md.
3. `TASKS.md` — milestones, in order, each with acceptance checks
4. `DECISIONS.md` — decisions already made and why. Do not reopen them without a strong reason.
5. `README.md` — user-facing docs. Keep it accurate as you build.

If two files conflict: SECURITY.md > SPEC.md > TASKS.md > README.md. Log the conflict in DECISIONS.md.

## Environment
- OS: Windows 11. Python is installed. First thing: run `python --version`. Require Python ≥ 3.11 (DECISIONS D59). If lower, stop and tell the user.
- Check that tkinter works: `python -c "import tkinter; tkinter.Tk().destroy()"`. If it fails, stop and tell the user to reinstall Python from python.org with "tcl/tk and IDLE" ticked.
- Use a project virtual environment: `python -m venv .venv` and use `.venv\Scripts\python`. **Never** install packages globally or with `--user`.
- Use PowerShell-compatible commands. Quote paths (the user's folders may contain spaces).

## Stack (fixed — see DECISIONS.md)
- Python package, `src/` layout, `pyproject.toml` (hatchling build backend).
- Runtime deps (only these): `youtube-transcript-api`, `yt-dlp`, `platformdirs`, `sv-ttk` (window theme, D46). Optional extras, never in the base install: `mcp` (D93) and `speech` with `faster-whisper` (D99). Google Translate is our own small client (D55).
- GUI: `tkinter` + `ttk` (standard library) with the `sv-ttk` Windows 11 theme. No web server. No Electron. No PyQt.
- Dev deps: `pytest`, `pytest-cov`, `ruff`, `mypy`, `pip-audit`, `build`.
- Adding any other dependency requires a written reason in DECISIONS.md.

## How to work
- Follow TASKS.md milestone by milestone. Do not start the GUI before the core works from the CLI.
- After each milestone: run `ruff check`, `ruff format --check`, `mypy src`, `pytest -m "not network" --basetemp E:\tubetext-scratch\pytest`. All must pass. Then `git commit` with a clear message.
- Unit tests must not touch the network. Mock the two engines. Real-YouTube tests are marked `@pytest.mark.network` and run only when asked.
- Keep the core (`core/`) free of any GUI or CLI code, so both front-ends share one engine.
- Small functions, type hints everywhere, docstrings on public functions.
- Error messages must be plain English that a non-developer understands, e.g. "This video has no captions." Never show a raw traceback in the GUI. Full details go to the log file.

## Git and GitHub workflow
- The repo is **private** on GitHub for now and will be made public later **with its full history**. So every commit must be clean enough to publish: no secrets, no personal paths, no transcripts, no junk.
- Work on the `dev` branch. Never commit directly to `main`.
- One commit (or a few) per milestone, message style: `M3: language selection and English translation`.
- After a milestone passes its checks: `git push origin dev`. Every push asks Atharva for approval.
- Atharva pushes `main`. Claude Code pushes only `dev`.
- When **all** milestones are done: write the pull request title (`v0.1.0`) and description (what was built, what was tested, what wasn't) into `PR_v0.1.0.md` (gitignored). Atharva opens and merges the PR `dev → main`.
- No `gh` commands: the GitHub CLI is not used. The v2 backlog stays in TASKS.md; no GitHub issues.

## Sessions and handoff
You may be cut off by session or usage limits at any moment. So:
- Keep TASKS.md checkboxes up to date as you finish each item, not at the end.
- Before you stop for any reason, add one line to the **Session log** at the bottom of TASKS.md: date, what you finished, what's next, anything broken.
- When starting a new session: first `git fetch origin` and bring `dev` up to date with `origin/main` (`git switch dev`, then `git merge --ff-only origin/main`; if that fails because `dev` has its own commits, stop and tell Atharva). Atharva merges PRs and Dependabot updates on GitHub, so local `dev` is often behind. Then read CLAUDE.md, TASKS.md (incl. Session log), DECISIONS.md, then `git status` and `git log --oneline -15`. Continue from the first unchecked item. If there are uncommitted changes, check them with the test suite before continuing.

## Things you must NOT do (also see SECURITY.md)
- Do not push to `main`, force-push, delete branches, merge PRs, change repo visibility, create releases, or publish to PyPI. Atharva does those himself.
- Do not read, copy or use browser cookies, browser profiles, or YouTube logins.
- Do not use `subprocess` with `shell=True`, `eval`, `exec`, or `pickle`.
- Do not create files outside this project folder, except: the user's chosen output folder (when running the tool), the app config/log folder from `platformdirs`, and `E:\tubetext-scratch` (see "Where files go"; cleaned up after).
- Do not delete user files. Do not overwrite existing transcript files.
- Do not commit downloaded transcripts, `.venv`, logs, or config files.
- Do not fork or vendor (copy) code from yt-dlp, youtube-transcript-api, or any other repo. Use them as pip dependencies.

## Definition of done (v0.1.0)
Every acceptance check in TASKS.md M0–M8 passes, the user can double-click a shortcut, paste links, pick a folder and format, and get correct files. README tells a stranger how to install and use it in under 5 minutes.

## When you are unsure
Pick the simpler, safer option, write one line in DECISIONS.md under "Open questions for Atharva", and keep going. Only stop and ask if the choice is irreversible or touches security.
