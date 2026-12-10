# DECISIONS.md — decisions already made (and why)

| # | Decision | Why |
|---|---|---|
| D1 | **Build our own small tool on top of `youtube-transcript-api` and `yt-dlp` as dependencies. Do not fork or copy either repo, or any other transcript tool.** | yt-dlp is a huge project (1,000+ sites) that is patched constantly as YouTube changes. A fork goes stale in weeks and breaks; as a dependency, `pip install -U yt-dlp` fixes us for free. Copying code from other small tools brings license risk and code we didn't review. Our value is the workflow (paste → folder → files, bilingual output, clean format), not the scraping. |
| D2 | Desktop window with **tkinter**, not a local web page | A native folder picker works directly; a web page in a browser can't hand a real folder path to the app. No local web server = no open port = smaller attack surface. tkinter ships with Python, so zero extra installs. |
| D3 | Engine A (`youtube-transcript-api`) first, engine B (`yt-dlp`) as fallback | A is fast and light. Some videos now need a "PO token" that A can't handle; yt-dlp can. |
| D4 | No browser automation (Playwright) in v0.1.0 | Slow, heavy (downloads a browser), brittle. Only added in v2 if real failure rates justify it. |
| D5 | No Whisper in v0.1.0 | Videos with no captions are a minority; Whisper adds a big download and slow processing. v2, optional. Note: "Whisper" is OpenAI's open-source speech-to-text model, not Wispr Flow (a dictation app). |
| D6 | Two files for non-English videos (original + English), linked to each other | The user wants to give both to an AI so meaning lost in translation can be checked against the original. |
| D7 | Timestamps ON by default, grouped into ~30 s paragraphs with clickable links | Readable like paragraphs, but every part can be traced back to the exact moment in the video. |
| D8 | File name includes the video ID; never overwrite, add `(2)` | Same title ≠ same video; ID makes it unambiguous. Never losing a file is safer than "smart" overwriting. |
| D9 | Markdown + Text only, no PDF | Markdown is the best format for AI tools and notes. PDF adds a dependency and is worse for AI input. |
| D10 | MIT license | Short, permissive, standard for small tools; compatible with both deps (MIT, Unlicense). |
| D11 | Name `tubetext` (free on PyPI as of 2026-11-25) | Short, says what it does. Re-check before publishing. |
| D12 | Local-only, no server | YouTube blocks most cloud/datacenter IPs for transcript requests; home internet works. |
| D13 | (Replaced by D54) Google-Translate fallback is optional and off by default | YouTube's own translation is preferred. The fallback sends text to Google; the user should opt in. |
| D14 | Conflict: TASKS M0 says push `main` once, SECURITY B2 says never push anything but `dev`. Claude Code pushes only `dev`. | SECURITY.md wins by its own rule. Atharva pushes `main`. |
| D15 | `.gitattributes` forces LF line endings | Output uses `\n` (SPEC §7.4); golden-file tests would otherwise differ between Windows and Linux. |
| D16 | The version lives only in `src/tubetext/__init__.py`; `pyproject.toml` reads it | One place to change, so the two can't disagree. |
| D17 | (Q1, approved) yt-dlp plugins, JavaScript runtimes, remote components, disk cache and `.netrc` are off. Measured in M8: engine B listed and downloaded 4 of 4 videos (7 of 7 listings that day), no PO-token warnings | They would run code or read files outside our control (SECURITY S3). Cost: engine B may succeed less often without a JavaScript runtime. Measure in M8 and report numbers. |
| D18 | (Q2, approved) YouTube session and consent cookies in memory only; environment proxies and `.netrc` ignored | The libraries need a session; nothing is stored or read from the user's machine. |
| D19 | (Q3, approved) `platformdirs` calls use `appauthor=False` | Gives the settings and log paths README promises. |
| D20 | (Q4, approved) `pytest-cov` allowed as a dev dependency | Needed for the 85% coverage check. |
| D21 | (Q5, approved) No `--create-shortcut`; README explains it by hand. `build` allowed as a dev dependency | Running PowerShell and writing to the Desktop break SECURITY S3/S4. |
| D22 | Transcript files are created with an operation that fails if the name exists | `os.replace` could overwrite a file created in between. |
| D23 | A block or 429 during translation counts as an IP block | Translation requests get limited first; hiding that would keep hammering YouTube. |
| D24 | Front matter: no comments, `null` unquoted | The SPEC example contradicted its own quoting rule. |
| D25 | README is Windows-only and does not say `pip install tubetext` yet | Untested elsewhere, and the PyPI name isn't ours yet, so someone else could register it. |
| D26 | Every `git push` by Claude Code asks for approval; `git config` stays denied | Atharva's decision, 2026-11-26. |
| D27 | Extra core modules: `network.py` (our HTTP session with a host allowlist) and `ytdlp.py` (the only place that uses yt-dlp) | Keeps each security rule in one place that tests can check. |
| D28 | `requests` is used directly | Already installed by `youtube-transcript-api`, which needs our own session for the 20 s timeout and host checks. Nothing new is installed. |
| D29 | No auto-generated track: the audio language YouTube reports decides, then the first manual track | Neither library says which track is the default. |
| D30 | `[text](link)` and `![image](link)` in captions, titles and channel names are escaped too | An image link could load a tracker when the file is opened. |
| D31 | If the first engine has no English, the second engine is asked too; a YouTube translation must come from exactly the original track | Fewer missing English files, at the cost of at most one more caption request. |
| D32 | Engine B reads caption files into memory, without a temp folder | Same request, but nothing touches the disk, so there is nothing to clean up. Only `www.youtube.com/api/timedtext` addresses are allowed, up to 20 MB. |
| D33 | Any English code becomes `en` in file names and `language`; the full code is in `language_code`. Other languages keep their code | Atharva's decision. `zh-Hans`/`zh-Hant` or `pt`/`pt-BR` are really different texts, so they are not merged. |
| D34 | Re-runs skip what is already saved and fetch only what is missing; `--force` gives numbered copies (replaces part of D8) | Atharva's decision. Fewer requests to YouTube and no clutter. Existing files are still never changed. |
| D35 | An English file counts as complete without asking YouTube only if its header says it has no companion | Otherwise it may be the translation of an original that is missing. |
| D36 | The log lists which caption languages YouTube offered (no caption text) | Needed to find out why a wrong language was picked. |
| D37 | No `gh`; Atharva opens the PR from `PR_v0.1.0.md`; no GitHub issues | Atharva's decision, 2026-11-26. |
| D38 | (Q7, approved; replaces D23) A refused translation stops only further YouTube translations in that batch. No automatic retry | In the first real test translations got 429 while captions kept working. A later run fetches only the missing English (D34). |
| D39 | (Q6) The original audio mark decides the spoken language; several auto tracks without a mark are an error, not a guess (changes D29) | Proven by track lists YouTube returned on 2026-11-26 (`tests/fixtures`): a Hindi video lists its English dub first, an English video lists 20 dubs. yt-dlp adds `-orig` to every auto track. A wrong file would be kept by later runs (D34). |
| D40 | Fixtures keep only language fields | YouTube's caption addresses contain the IP address and signatures of whoever asked. |
| D41 | English order: manual → YouTube translation → English auto-dub → Google (opt-in) | Atharva's decision. YouTube refused every translation so far; the dub's captions are a normal caption request. Thanks to D38 a batch asks for a translation at most until the first refusal. |
| D42 | A refused details request (429 or "not a bot") marks the video blocked; no oEmbed, no engines | Fewer requests while YouTube is blocking (SECURITY S6). A video engine A could still have fetched now fails; running it later fixes that. |
| D43 | The background thread gets no reference to the window, only the queue, the stop flag and its inputs | tkinter may only be used from the window's thread; a stray reference let Python free window objects in the wrong thread, which hung the tests. |
| D44 | Closing the window during a run hides it, stops after the current video, then quits | No half-written work, and no waiting in front of a frozen window. |
| D45 | `TUBETEXT_FAKE_ENGINE=1` (in `services.py`, outside `core/`) gives made-up videos with no network, for the window and the command line | TASKS M6 asks for it; keeping it out of `core/` means the real engine has no demo code in it. |
| D46 | Window theme: `sv-ttk` 2.6.1 (MIT, no dependencies, pip-audit clean). Dark mode read from the Windows registry with the standard library, not `darkdetect` | Atharva's choice, checked: the closest Windows 11 look while staying on tkinter. It is theme files plus 48 lines of Python. Its last release was June 2025, so updates are slow; that matters little for theme files. `darkdetect` was last released in 2022 and isn't needed. |
| D47 | If Tk can't read the theme file, retry twice, then fall back to the plain look | In tests Tk sometimes failed to read the file right after reading the dark-mode setting; a retry was needed in 2 of 3 test runs. Never reproduced in a fresh process. The window must never fail to open because of its looks. |
| D48 | Icons are drawn in code and cached; no image files in the repository | Nothing binary to review; sizes follow the screen scale. |
| D49 | Demo mode shows a banner and writes only to `<folder>\_demo`, in the window and the command line | Atharva tested demo files as real ones by mistake. |
| D50 | Security tests read the source code itself (Python's own parser) and fail on `eval`, `exec`, dynamic imports, `subprocess`, `pickle`, `os.system`, `shell=True` or cookie settings | Checked by feeding the test 8 bad snippets: all were caught. Complements ruff's own security rules. |
| D51 | CI: checkout without saved credentials; coverage gate `--cov-fail-under=85` on `core/`; window tests skip where there is no screen (Linux runners) | Least privilege; the coverage rule from SPEC §12 is enforced, not just measured. |
| D52 | Lines starting with `#` are ignored in pasted text too, not only in `--file` | Found in M8: pasting a links file sent the note `no_captions` (11 characters, so shaped like a video ID) to YouTube. Still possible: a bare 11-character word on its own line counts as an ID. |
| D53 | The dub's `language_code` keeps YouTube's code (e.g. `en-US`); `language` and the file name say `en` | Found in M8: the full code was lost. |
| D54 | (Reverses D13) Google Translate is on by default, as the last English source; off with a remembered checkbox or `--no-google` | Atharva's decision: YouTube refused every translation, and English is the core feature. The captions are public and Google already serves the video. README and the checkbox say the text is sent to Google. |
| D55 | Our own ~40-line Google client instead of `deep-translator`; the `[translate]` extra is gone | deep-translator: pip-audit finding PYSEC-2022-252 (account takeover, malicious release in 2022), no release since 2023, text in the address, no timeout. Ours: locked session, text in the body, no new dependency. Still an unofficial endpoint that may stop working. |
| D56 | The setting is now `use_google_translate`; the old `use_google_translate_fallback` is ignored | Saved settings from before held `false` for the old key, which would have silently kept the new default off. |
| D57 | Google gets whole ~30 s paragraphs, not single caption lines | More context, so better English, and fewer requests; the timestamps are those of the paragraphs. |
| D58 | Test runs, scratch, builds and temporary environments go on E: (`E:\tubetext-scratch`, `E:\tubetext\tests\output`), never C: or OneDrive | Atharva's rule, 2026-11-26, after cleaning 52.9 MB of test data from C: and OneDrive. pytest needs `--basetemp` for this; it is not set in `pyproject.toml` because CI has no E: drive. |
| D59 | Minimum Python is 3.11 (was 3.10). CI upgrades pip and setuptools before installing | CI on Python 3.10 failed pip-audit: the fixed `filelock` (pulled in by pip-audit) needs Python 3.11, so 3.10 could only get a version with 17 known vulnerabilities. Python 3.10's security support ended 2026-10-01. The code itself passed lint, types and tests on 3.10. The runner's own `setuptools` was also outdated. |
| D60 | Releases go to PyPI from `.github/workflows/release.yml` with PyPI Trusted Publishing (OIDC): a published GitHub Release publishes to PyPI, a manual run to TestPyPI, through the GitHub environments `pypi` and `testpypi`; only on `Ath-12/tubetext`; the release tag must equal `v` + the package version | No token is stored anywhere (SECURITY S7). Atharva creates the release; Claude Code never uploads (B2). Name re-checked 2026-12-10: free on PyPI and TestPyPI (D11). |
| D61 | Every image and link in README.md is an absolute `github.com` / `raw.githubusercontent.com` URL on `main`; no mermaid | PyPI shows the same README but can't resolve relative paths or render mermaid. Cost: new images show only after `dev` is merged into `main`. |
| D62 | (Reverses D25) README installs with `pipx install tubetext`; from source stays as an alternative | The name is being published. `pipx install` fails until the first upload. |
| D63 | Exception to SECURITY S7 ("pin to a major version"): `pypa/gh-action-pypi-publish` is pinned to the full commit SHA of v1.14.3 (`7245906…`, checked through the GitHub API on 2026-12-10: the annotated tag points to that commit). Other actions stay on major tags | The publish step runs with `id-token: write`, so it gets the strictest pin. Dependabot still proposes updates for SHA pins. |

## Open questions for Atharva
(Claude Code: add questions here instead of stopping, unless CLAUDE.md says to stop.)
-
