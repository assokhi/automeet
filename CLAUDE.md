# automeet

A Recall.ai-style meeting notetaker that runs only on this laptop: a bot joins a Google Meet as a guest, saves
a speaker-named transcript from Meet's captions, and writes AI notes with a free LLM API. Prototype, no server.

**Read [PLAN.md](PLAN.md) before doing anything.** It holds the goal, architecture, research, phase steps,
risks and decision log. After finishing work, update its Status table, phase checkboxes and decision log.

## Commands
- Tests: `.venv\Scripts\python test_automeet.py` (no network, audio or browser needed). Run before every commit.
- Setup: `python -m venv .venv` then `.venv\Scripts\pip install -r requirements.txt`
- Local audio recorder (existing): `.venv\Scripts\python automeet.py`

## Rules
- Windows 11, PowerShell, Python 3.12 in `.venv`. Bot uses the installed Google Chrome (`channel="chrome"`).
- Keep to the files listed in PLAN.md; logic worth testing lives in Python, not in `captions.js`.
- Meet selectors live in one place (top of `captions.js` / `meetbot.py`); prefer ARIA roles/labels over classes.
- Secrets only in `.env` (gitignored). Never type, print or commit API keys. `meetings/` is private, gitignored.
- Never put real meeting content in commits, examples or tests; use made-up text.
