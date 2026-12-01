# automeet

Records a meeting from your own laptop and transcribes it offline.
No bot joins the call: it records your **mic** (`You`) and whatever your **speakers play** (`Others`),
so it works with Zoom, Google Meet, Teams, or anything else. Windows 10/11 only.

```
mic + speakers  ->  cut into phrases at pauses  ->  Whisper (offline, onnxruntime)  ->  meetings/<date>.md
```

## Setup (once)

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

The first run downloads the speech model (~150 MB for `whisper-base`).

For AI notes, copy `.env.example` to `.env` and paste at least one free API key into it:
a [Gemini key](https://aistudio.google.com/apikey) (default, best notes) or a [Groq key](https://console.groq.com/keys)
(fast, more private). If one provider fails, the next one with a key is tried.

## Use

### App

Double-click **`Automeet.bat`**, or run `.venv\Scripts\python automeet.py app`. It opens a window (Chrome in app
mode, its own profile in `.app-profile/`) served from `http://127.0.0.1:8765`, this laptop only. Closing the black
console window quits the app.

- **Send notetaker:** paste a meet.jit.si room link, pick the bot's name and language, and send it now or at a set
  time ("Join at"; the app must be open then). Shows scheduled joins (cancel them here) and which notes providers
  have a key. Start the room in your browser and log in as moderator first; admit the bot if the lobby is on.
- **Live:** the transcript as people talk, talk time per person, warnings and the bot's log. **Stop and save** makes
  the bot leave; it still saves the transcript and writes the notes.
- **Meetings** (left): every meeting, newest first, searchable; a live badge on the one being recorded. A meeting
  shows its notes as cards (summary, decisions, action items you can tick, details, open questions, highlights),
  talk time, and the full transcript with a filter. **Generate / Regenerate notes** is off while the bot is still
  recording that meeting.
- **Ask:** a question about past meetings; the answer links to the meeting and moment each quote came from.

One bot at a time. Bot logs go to `meetings/.bots/`, the schedule to `meetings/.schedule.json`.

### Command line

```
.venv\Scripts\python automeet.py              # start, join your meeting, Ctrl+C when it ends -> transcript + notes
.venv\Scripts\python automeet.py --lang en    # fix the language (better than auto-detect)
.venv\Scripts\python automeet.py notes        # (re)write notes for the newest meeting
.venv\Scripts\python automeet.py notes meetings\2026-12-02_100000.md
.venv\Scripts\python automeet.py serve        # browse meetings + open action items: http://127.0.0.1:8765
.venv\Scripts\python automeet.py ask "what did Asha promise?"   # answer from past meetings, with citations
```

Each line is saved to `meetings/<date>.md` as soon as it's transcribed, so a crash loses at most one phrase.
After you stop, a `## Notes` section is added above the transcript: summary, key points, decisions, action items
with owners, details worth remembering (dates, numbers, links), open questions and highlights.
Running `notes` again replaces it. The transcript itself is never changed.
Wear headphones: on laptop speakers your mic also hears the other people, so their lines show up twice.

## Test

```
.venv\Scripts\python test_automeet.py
```

## Limits

- Speakers are only `You` vs `Others`, not individual names.
- `SILENCE_RMS` in `automeet.py` is the calibration knob: raise it if a noisy mic never pauses.
- Uses onnxruntime instead of faster-whisper because Windows Smart App Control blocks
  faster-whisper's unsigned `ctranslate2.dll`.
- Tell people in the meeting that you're recording it.
- Notes send the transcript to the chosen AI provider. On Gemini's free tier, Google may use it to improve
  its products; use `NOTES_PROVIDER=groq` for private calls.

## Roadmap

See [PLAN.md](PLAN.md): next is a bot that joins Google Meet as a guest and transcribes with real speaker names.

## Credits

Loopback-device discovery adapted from [Ecoute](https://github.com/SevaSk/ecoute) (MIT, © 2023 SevaSk).
Speech recognition via [onnx-asr](https://pypi.org/project/onnx-asr/).
