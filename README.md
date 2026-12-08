# actionmic

**A meeting notetaker that runs on your own laptop.** Send a bot into a Jitsi Meet call. It writes down who said
what, by name, and when the call ends it leaves AI notes: summary, decisions, action items with owners, details
worth remembering, open questions. No server, no subscription. Speech is transcribed offline. Only the finished
transcript goes to a free AI API for the notes.

![Meeting notes in the actionmic app](docs/app-meeting.png)

## How it works

```mermaid
flowchart LR
  A[actionmic app] -->|send notetaker| B[Bot: its own Chrome window<br/>joins meet.jit.si as a guest]
  B -->|each participant's audio,<br/>separately, with their name| W[Whisper<br/>offline on this laptop]
  W -->|line by line| T[(meetings/date.md)]
  T -->|call ends| N[Free AI API<br/>Gemini / Groq / OpenRouter]
  N -->|notes above the transcript| T
  T --> A
```

1. You start a room on [meet.jit.si](https://meet.jit.si) in your browser (log in once as moderator).
2. In the app you paste the room link and click **Send notetaker**. "Actionmic Notetaker" joins muted, camera off.
   If the room's lobby is on, you admit it like any guest.
3. It records each person's audio track on its own, so every line has the speaker's Jitsi name. Whisper turns it
   into text on your laptop, and each line is saved the moment it's transcribed.
4. When everyone has left (2 minutes alone), or it's kicked, or you press Stop, it leaves, writes the notes, and the
   meeting shows up in the app.

## Setup (Windows 10/11, once)

Needs Python 3.12 and Google Chrome. Uploading recordings also needs ffmpeg (`winget install Gyan.FFmpeg`).

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Then open `.env` in Notepad and paste a free API key after `GEMINI_API_KEY=` (get one at
[aistudio.google.com/apikey](https://aistudio.google.com/apikey)). A [Groq key](https://console.groq.com/keys) also
works and is the more private choice. Transcripts work without any key; notes and Ask need one.
The first run downloads the speech model (~150 MB).

## Use

### The app

Double-click **`Actionmic.bat`** (or run `.venv\Scripts\python actionmic.py app`). It opens in its own window.

![Sending the notetaker](docs/app-home.png)

- **Send notetaker:** paste the room link, pick the bot's name and language (English by default), and send it now or
  at a set time (**Join at**; the app must be open then).
- **Google Meet, Zoom or Teams** (they block bots): **Record this computer**. Join the call yourself on this laptop;
  your mic is transcribed as "You" and whatever your speakers play as "Others". Wear headphones, or your mic also
  picks up the others. Press **Stop and save** when the call ends.
- **Upload a recording:** any audio or video file of a meeting (mp3, m4a, wav, mp4, webm..., up to 4 GB), such as a
  Zoom or Meet recording. Voices are told apart by how they sound: lines say "Speaker 1", "Speaker 2"... (the first
  upload downloads a 26 MB voice model). The app's copy of the file is deleted once it's transcribed.
- **Live:** the transcript as people talk, a color per speaker, talk time per person, and a **Stop** button
  (it still saves the transcript and writes the notes).
- **Meetings** (left): every meeting, searchable. Each shows its notes as cards (action items you can tick), talk
  time and the full transcript. **Rename** a speaker in Talk time to put a real name on "Speaker 2" (or "Others");
  renaming to a name already there merges the two. **Regenerate notes** is off while a meeting is still being
  recorded, and picks up new names.
- **Ask:** a question about past meetings ("what did Kabir promise?"). The answer links to the moment it came from.

### Command line

```
.venv\Scripts\python actionmic.py join https://meet.jit.si/YourRoom --lang en   # bot only, no app
.venv\Scripts\python actionmic.py notes                 # (re)write notes for the newest meeting
.venv\Scripts\python actionmic.py ask "what did Kabir promise?"
.venv\Scripts\python actionmic.py serve                 # read-only meeting library at http://127.0.0.1:8765
.venv\Scripts\python actionmic.py record                # no bot: record this laptop's mic + speakers (Meet, Zoom...)
.venv\Scripts\python actionmic.py transcribe call.m4a   # transcribe a recording file, then write notes
```

See [examples/](examples/) for what a finished meeting file looks like (a made-up call).

## Privacy and consent

- **Tell people they're being recorded.** The bot's name says what it is, and it shows up in the participant list.
- Audio never leaves your laptop. The **transcript** is sent to the AI provider you chose for notes and Ask.
  On Gemini's free tier, Google may use it to improve its products; set `NOTES_PROVIDER=groq` for private calls.
- Meetings, the bot's browser profile and `.env` are kept out of git. The app only listens on `127.0.0.1`
  (this laptop), refuses other sites' requests, and never shows API keys, only whether one is set.

## Limits

- **The bot is Jitsi Meet only** (meet.jit.si). Google Meet refuses automated guests, and getting around that is out
  of scope; see [PLAN.md](PLAN.md) for the history. For Meet, Zoom or Teams use **Record this computer** or upload
  the recording. Those give "You"/"Others" or "Speaker 1, 2..." until you rename them, not names from the call.
- Telling voices apart works per phrase: two people talking in one breath go to one of them, and similar voices can
  merge (or one voice split); Rename fixes both. On a real 4-person test meeting it found the 4 people plus one
  short scrap, with about 3/4 of the speech time on the right person. Speaker 1 is whoever talks most.
- **One bot at a time.** If you close the app while a bot is in a call, the bot keeps going until the call ends.
- Jitsi starts guests muted, and someone who never unmutes is never transcribed.
- Whisper can mishear words, and on noise it sometimes invents text. Known stock phrases, repetition loops and
  noise-only clips are filtered out. Pick the meeting's language rather than Auto-detect. For Hindi, choose Hindi and use a bigger model
  (`--model onnx-community/whisper-small`; `whisper-base` writes Urdu script).
- Same laptop as the bot? Its browser is muted, so your mic won't pick up the call (headphones still help).
- Free AI tiers get busy. If the best model is overloaded, a lighter one takes over, which can take a minute.
- Edit `.env`? Restart the app.

## Tests

```
.venv\Scripts\python test_actionmic.py
```

No network, microphone or browser needed.

## Project layout

| File | What it does |
|---|---|
| `app.py`, `app.html`, `app.js`, `app.css`, `Actionmic.bat` | The app: local server, bot manager, scheduler, UI |
| `meetbot.py`, `audio.js` | The bot: joins Jitsi with Playwright; taps each participant's audio in the page |
| `actionmic.py` | CLI, audio chunking, Whisper transcription, the `record` mode |
| `notes.py` | AI notes through any OpenAI-compatible free API, with model and provider fallback |
| `library.py` | Reads meeting files; the `serve` page; `ask` |
| `PLAN.md` | Build plan, research, decisions and test results, phase by phase |

## Credits

Speech recognition via [onnx-asr](https://pypi.org/project/onnx-asr/) (Whisper on onnxruntime).
Browser automation via [Playwright](https://playwright.dev/python/). Meetings on [Jitsi Meet](https://jitsi.org/).
Loopback-device discovery for `record` adapted from [Ecoute](https://github.com/SevaSk/ecoute) (MIT, © 2023 SevaSk).
