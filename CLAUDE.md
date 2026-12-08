# actionmic

A Recall.ai-style meeting notetaker that runs only on this laptop: a bot joins a Jitsi Meet room (meet.jit.si) as
a guest, transcribes each participant's audio offline with Whisper (real names), and writes AI notes with a free
LLM API. Prototype, no server. (Google Meet was tried and dropped: see PLAN.md.)

**Read [PLAN.md](PLAN.md) before doing anything.** It holds the goal, architecture, research, phase steps,
risks and decision log. After finishing work, update its Status table, phase checkboxes and decision log.

## Commands
- Tests: `.venv\Scripts\python test_actionmic.py` (no network, audio or browser needed). Run before every commit.
- Setup: `python -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt`
- Local audio recorder (existing): `.venv\Scripts\python actionmic.py`
- App (UI for everything): `.venv\Scripts\python actionmic.py app` (or `Actionmic.bat`; `--no-window` = server only)

## Rules
- Windows 11, PowerShell, Python 3.12 in `.venv`. Bot uses the installed Google Chrome (`channel="chrome"`).
- Keep to the files listed in PLAN.md; logic worth testing lives in Python, not in `audio.js` or `app.js`.
- All Jitsi page access (text phrases, `APP.*` calls) lives in one place at the top of `meetbot.py` / `audio.js`.
- Secrets only in `.env` (gitignored). Never type, print or commit API keys. `meetings/` is private, gitignored.
- Never put real meeting content in commits, examples or tests; use made-up text.
