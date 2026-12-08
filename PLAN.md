# actionmic: build plan

> **Source of truth for this project.** Every Claude session and agent reads this before working.
> Update the **Status** table and the phase checkboxes when you finish something; add to the
> **Decision log** when a choice changes. Last updated: 2026-12-08.

## Goal

A **Recall.ai-style meeting notetaker that runs entirely on my laptop**. Prototype only: no server, no cost.
Platform: **Jitsi Meet** (meet.jit.si), free and open source, and it lets an automated guest join.

```
python actionmic.py join https://meet.jit.si/OurFridayCall
```

1. A bot opens its own Chrome window and joins the Jitsi room **as a guest** ("Actionmic Notetaker"), muted, camera
   off. If the room has a lobby, I admit it like any other guest.
2. It records **each participant's audio separately** inside the page, so every line has the **speaker's real
   name**, and transcribes it **offline** with the Whisper model the project already uses. Lines go to
   `meetings/<date>.md` as the meeting goes.
3. When the meeting ends it writes **AI notes**: summary, key points, decisions, action items (with owner),
   dates/numbers/links mentioned, open questions.
4. Everything stays on the laptop except the one call to a free LLM API for the notes.

Not in scope now: a bot for Google Meet (see history), Zoom or Teams, hosting, several meetings at once, a public API.
Those calls are covered the round-about way instead (Phase 7): record this laptop, or upload the recording.

## Status

| Phase | What | Status |
|---|---|---|
| 0 | Foundation: git, .gitignore, PLAN.md, CLAUDE.md | done 2026-12-02 |
| 1 | Notes engine (LLM notes from any transcript) | done 2026-12-02 (live-tested on Gemini) |
| 2 | Bot joins a Jitsi room as a guest, stays, leaves | done 2026-12-02 (live: join, lobby admit, kick) |
| 3 | Per-speaker transcript (per-participant audio + local Whisper) | done 2026-12-02 (live with a TTS test speaker) |
| 4 | Meeting lifecycle: auto-leave, auto-notes | done 2026-12-02 (live through the app) |
| 5 | "Impressive" layer: library page, live notes, ask-your-meetings | in progress: library page and ask done 2026-12-02 (ask not yet run on a real key) |
| 6 | Polish: README, demo, architecture diagram | done 2026-12-02 (screenshots instead of a GIF) |
| App | One window for everything: send/schedule the bot, live transcript, notes, ask | done 2026-12-02 (two real Jitsi calls sent and watched from the app) |
| 7 | Meet/Zoom/Teams by recording this laptop; transcribe an uploaded recording | done 2026-12-08 (both live-tested in the app) |

Do phases in order. Each phase ends with its **Done when** checks passing and a commit.

## Architecture

```mermaid
flowchart LR
  U[me: python actionmic.py join URL] --> B[meetbot.py<br/>Playwright + installed Chrome<br/>guest join to meet.jit.si]
  B -->|audio.js: one recorder per remote participant<br/>16 kHz PCM + display name| S[actionmic.Source per speaker<br/>cut at pauses]
  S --> W[Whisper, offline<br/>existing transcribe_worker]
  W -->|append line by line| T[(meetings/date.md<br/>transcript)]
  T --> N[notes.py<br/>free LLM API]
  N -->|## Notes above transcript| T
  R[actionmic.py record<br/>existing mic+speaker+Whisper] -. fallback .-> S
```

Files (keep it to these; add a file only when a phase says so):

| File | Role |
|---|---|
| `actionmic.py` | CLI: `record` (local mic+speakers), `join <url>`, `transcribe <file>`, `notes [file]`; audio chunking (`Source`, `split`) and Whisper worker |
| `meetbot.py` | Playwright bot: launch Chrome, join Jitsi as a guest, track call state, leave |
| `audio.js` | (Phase 3) Injected into the Jitsi page: taps each remote audio track, sends PCM + name to Python |
| `library.py` | (Phase 5) `serve`: meeting library page on 127.0.0.1:8765; `ask`: questions answered from past meetings |
| `notes.py` | Transcript to notes via an OpenAI-compatible chat API (stdlib `urllib`, no SDK) |
| `app.py` | (App) `app`: local server on 127.0.0.1:8765 + JSON API; runs one bot process, schedule, notes, ask |
| `app.html`, `app.js`, `app.css` | (App) The app's single page: vanilla JS, no framework, works offline |
| `Actionmic.bat` | (App) Double-click launcher for `actionmic.py app` |
| `test_actionmic.py` | All tests: `.venv\Scripts\python test_actionmic.py` (no network, audio or browser) |
| `.env` (gitignored) / `.env.example` | API keys and provider choice |

Rule: all logic worth testing lives in **Python** (state classification, chunking, rendering). `audio.js` only
reports raw audio and names, so it stays small.

## Research summary (2026-12-02)

### Free LLM for the notes (replacing Ollama)

Ollama on this laptop (no strong GPU) is slow and its notes are weaker. Free hosted APIs are better and cost $0:

| Provider | Free? | Strong free models | Limits (free) | Fit for a 1 h meeting (~12–15k tokens) |
|---|---|---|---|---|
| **Google Gemini API** (AI Studio) | Yes, Google account, no card | `gemini-3.8-flash`, `gemini-3.5-flash-lite` | Per project, shown in AI Studio | **Best:** huge context, one call. Caveat: free-tier prompts **may be used to improve Google products**. |
| **Groq** | Yes, no card | `openai/gpt-oss-120b`, `openai/gpt-oss-20b` | ~30 RPM, 1,000 RPD, **8k tokens/min** | Fast; long transcripts are split into parts, then merged. |
| **OpenRouter** | Yes, no card | `openai/gpt-oss-120b:free` | 20 RPM, **50 requests/day** | Backup. |
| Cerebras | No: trial needs a card | | | Skip. |

All three usable options speak the OpenAI `/chat/completions` format, so one small client covers them.

### Jitsi Meet (chosen platform)

- **meet.jit.si:** since Aug 2023 the person who **starts** a room must log in (Google, GitHub or Facebook).
  **Guests join without an account** once a moderator is there. So: I open the room in my own browser and log in;
  the bot is a guest.
- **Live probe (2026-12-02):** the Playwright-driven Chrome **is let in** (no bot check like Google Meet). Before a
  moderator arrives it shows "The conference has not yet started because no moderators have yet arrived".
- **Config from the link:** Jitsi reads settings after `#` in the URL. The probe confirmed these work on
  meet.jit.si: `userInfo.displayName="Actionmic Notetaker"`, `config.prejoinConfig.enabled=false` (skip the
  device screen), `config.startWithAudioMuted=true`, `config.startWithVideoMuted=true`. No button clicking.
- **Page API:** Jitsi's web app exposes a global `APP` (e.g. `APP.conference.isJoined()`, participants and media
  tracks in `APP.store`). It's open source, so these are readable, and far steadier than Meet's obfuscated DOM.
  Every remote participant has **their own audio track**, which is how we get names without captions.
- **Lobby:** a moderator can turn on the lobby (Security options). Then guests, including the bot, wait until
  admitted: the "admit the bot" experience.
- **Captions on meet.jit.si:** not confirmed in research. Jitsi's transcription runs on the server (Jigasi or the
  bridge), so we don't rely on it; we transcribe locally.

### History: Google Meet (dropped 2026-12-02)
Recall.ai and several open-source bots read Meet's live captions in a Playwright-driven Chrome. Live test: the same
personal meeting gave a plain signed-out Chrome "Continue as guest", but the Playwright-driven Chrome "You can't
join this video call". Google's bot check rejects automated guests, and evading it is out of scope. The options
left were a signed-in bot account or a caption-reading extension; I chose to switch to Jitsi instead.

## Phases

### Phase 0: Foundation (done)
- [x] `git init`, `.gitignore` (excludes `.venv/`, `meetings/`, `.env`, `.bot-profile/`), initial commit.
- [x] `PLAN.md` (this file) and `CLAUDE.md` pointing here.

### Phase 1: Notes engine (done)
`python actionmic.py notes [file]` puts a `## Notes` section above the transcript (rerun replaces it). Notes are
also written automatically after `record`.

- [x] `notes.py`: one stdlib `urllib` client for Gemini, Groq and OpenRouter. JSON notes (`title`, `summary`,
  `key_points`, `decisions`, `action_items[{owner, task, due}]`, `facts`, `open_questions`, `highlights`) rendered
  to markdown. Long transcripts are split into parts for Groq, then merged. Invalid JSON is retried once.
- [x] Fallback order: chosen provider's models (Gemini: `gemini-3.8-flash` then `gemini-3.5-flash-lite`), then any
  other provider with a key. ~15 s of retries per model. Written atomically, transcript never changed.
- [x] Live: real Gemini key, made-up 2-minute friends' call: correct dates, prices, link, budget, 4 action items with
  owners and due date; nothing invented; one implied task missed. `gemini-3.8-flash` was overloaded (HTTP 503), so it
  fell back to the lite model; notes in 31 s.
- [ ] Groq not tried live (no key yet); its split-into-parts path is covered by tests only.

### Phase 2: Bot joins a Jitsi room as a guest
Goal: `python actionmic.py join https://meet.jit.si/<room>` puts "Actionmic Notetaker" in the room until it ends,
the bot is removed, or Ctrl+C.

1. [x] Playwright 1.65.2 installed; Smart App Control allows its driver; it drives installed Chrome 158.
2. [x] Probe: meet.jit.si accepts the automated guest; URL `#` config sets name, skips prejoin, mutes mic and camera.
3. `meetbot.py` for Jitsi:
   - `jitsi_url(link)`: accept only `https://meet.jit.si/<room>` (room = letters, digits, `-`, `_`), drop any
     `#...`/`?...` the user pasted, and add our own `#` config. Nothing else reaches the browser.
   - Launch: persistent profile `.bot-profile/`, `channel="chrome"`, headed, `--lang=en-US`, fake media devices with
     a **silent** fake mic file (the bot can never make a sound), mic and camera muted by config.
   - State each second from the page: `APP.conference.isJoined()` plus page text →
     `waiting_moderator` | `lobby` | `in_call` | `refused` | `ended` | `loading`. `classify()` is pure Python (tested).
   - Leave: `APP.conference.hangup()` or the "Leave the meeting" button; on Ctrl+C or end, then close Chrome.
4. Manual test: I start a room on meet.jit.si in my browser and log in as moderator, run the bot, and see it appear.
   Then with the lobby on: the bot waits, I admit it. Then remove it (kick) and check it notices.

**Done when:** join, lobby-admit, kick and Ctrl+C all behave, and tests pass.

Result (2026-12-02), room `AutomeetTest4821`, me as moderator in Edge:
- [x] `meetbot.py` rewritten for Jitsi; `jitsi_url` and `classify` tested (11/11 pass).
- [x] Join, no lobby: `loading → in_call` in ~10 s. Seen in my window: "Actionmic Notetaker", muted, no video.
- [x] Kick: `in_call → refused`; bot's Chrome closed; exit code 1.
- [x] Lobby on: `loading → lobby`, waited, then `in_call` the moment I clicked Admit.
- [ ] Not tested live: Ctrl+C in a terminal, and "End meeting for all" (the `ended` path). The `ended` and URL-change
  logic is covered by tests only.

### Phase 3: Per-speaker transcript (offline)
Goal: during the call, lines like `[03:12] **Rahul:** let's meet Friday at 6` appear in the terminal and in
`meetings/<date>.md`.

1. `audio.js` (run in the page after joining): every second, find remote audio tracks in `APP.store`
   (`features/base/tracks`, not local, mediaType audio). For each new track: Web Audio `AudioContext({sampleRate:
   16000})` → `MediaStreamSource` → `AudioWorklet` that converts to 16-bit PCM → every ~0.5 s call
   `window.onAudio(participantId, name, base64pcm)` (exposed from Python with `page.expose_function`). Names come
   from Jitsi's participant list, re-read on every send so renames work.
2. Python: one `actionmic.Source(name, {"maxInputChannels": 1, "defaultSampleRate": 16000})` per participant; feed it
   via its existing `callback`. The existing cut loop + `transcribe_worker` do the rest: phrases cut at pauses,
   silence dropped, Whisper offline, line written and flushed immediately.
3. My own speech: I'm also a remote participant to the bot, so I'm transcribed with my Jitsi name. No local mic
   needed.
4. Tests: PCM decoding and per-speaker routing with fake events (no browser); timestamps relative to meeting start.
5. Check CPU: 3–4 people with `whisper-base` must keep up in real time on this laptop. If not, note it and try the
   smaller/faster model or longer chunks.

**Done when:** a 5-minute call with a friend gives a transcript with correct names, nothing duplicated, and
overlapping speech still attributed to the right person.

Result (2026-12-02), live in `AutomeetTest4821` with a test guest "Priya (test)" speaking Windows-TTS speech:
- [x] `audio.js` + `Speakers` (one `Source` per participant) → existing Whisper worker. Lines like
  `[03:44] **Priya (test):** The budget is 30,000 rupees per person.` Accurate; "Anjuna" once heard as "Anjana".
- [x] Gotcha found: meet.jit.si starts guests **muted**, and Jitsi creates no audio track until someone unmutes, so a
  muted room gives the bot nothing (the `[warn]` fires correctly). Real people unmute; the test speaker now calls
  `APP.conference.muteAudio(false)`. Diagnostic harness: tracks live in `APP.store` `features/base/tracks`.
- [x] Bug fixed: Jitsi forgets a participant before their last audio arrives, which labelled it "Unknown". The
  last real name is now kept (tested).
- [x] Notes on that bot-made transcript (Gemini lite fallback): correct owner, due date, "unassigned" flight check.
- [ ] Not tested: two real people talking over each other; CPU with 3-4 speakers.
- [x] First real call through the app (2026-12-02, me speaking, language left on Auto): send → in_call → live
  transcript → Stop all worked, but Whisper **hallucinated** on quiet/noisy chunks: "Thanks for watching!", the same
  in Turkish, "RRRR…", "In In In…" loops. Fixes: `plausible()` drops stock outro phrases (short lines only),
  repetition loops (gzip ratio > 2.4, Whisper's own check) and text too long for the audio; `Source` now needs
  ≥ 0.3 s of real voice (`MIN_SPEECH`), not one noise spike; the app defaults to English. Replayed on that
  transcript: all 6 junk lines dropped, the 3 real ones kept. Also: the worker now saves a line before printing
  it, so a console that can't print Hindi can no longer kill transcription mid-meeting.

### Phase 4: Lifecycle
1. Auto-leave when the bot is the only participant for 2 min, or when Jitsi shows it was removed or the meeting
   ended. Hard cap: 3 h.
2. After leaving: run Phase 1 notes automatically and print the path.
3. Robustness: if no audio arrives for a long time while others are present, print a loud warning. On any crash, the
   transcript so far is already on disk; `notes` can be rerun.
4. File header: room name, start/end time, participant names.

**Done when:** I join, talk, everyone leaves, and notes appear with no keypress.

Result (2026-12-02): items 1-3 built (alone 2 min / kicked / ended / 3 h cap → leave → transcript flushed → notes;
no-audio warning). Header has the room link; participant names come from the transcript (library), not the header.
- [x] Seen live 2026-12-02 through the app: I spoke, hung up; "Leaving: alone in the room for 2 minutes" →
  transcript saved → Gemini 3.8-flash 503 → lite model → notes written, meeting listed in the app. No keypress.
- [x] Retest after the hallucination fix (language English): 4 lines, all real speech, no stock phrases or loops;
  notes correct ("Saturday meeting at 6 pm") with empty decisions/action items, nothing invented.

### Phase 5: Make it impressive (pick in this order; stop when it's good enough)
1. **Live notes:** every 5 min a rolling "so far" summary in the file (one LLM call on new lines; skip if no key).
2. [x] **Meeting library page:** `python actionmic.py serve` (stdlib `http.server`) on `localhost:8765`: meetings with
   date, participants, summary, and action items across all meetings. One HTML page, no framework.
   Result: `library.py`, stdlib only; 127.0.0.1 only, Host checked, all meeting text escaped, names validated; live fetch OK.
3. [x] **Ask your meetings:** `python actionmic.py ask "what did Rahul promise?"` answers from transcripts + notes with
   date and timestamp citations (Gemini's large context; no vector database).
   Result: whole meetings newest first up to the provider budget, notes' model fallback; tested with a fake LLM only.
4. **Speaking-time stats** per person (free from per-participant audio).

### App: one window that manages everything (done)
`Actionmic.bat` or `python actionmic.py app`: Chrome `--app` window on http://127.0.0.1:8765 (own profile `.app-profile/`).

- [x] `meetbot.join(stop_file=...)` / `join --stop-file F`: the bot leaves like Ctrl+C when F appears (Windows can't
  send Ctrl+C to a child), so the transcript tail and notes are still written.
- [x] `library.answer()` returns `{answer, citations, model}`; `ask` is the printing wrapper (CLI unchanged).
- [x] `app.py` (stdlib): BotManager runs `actionmic.py join` as a child (no console window), log in
  `meetings/.bots/<time>.log`, state parsed from that log (`starting|waiting_moderator|lobby|in_call|leaving|done|failed`).
  Stop = stop file; terminated only if the bot hasn't picked the file up 20 s later. Scheduler in
  `meetings/.schedule.json` (skips if a bot runs, or if the app was closed at that time). JSON API under `/api`.
- [x] Security: 127.0.0.1 only, Host check, strict CSP, every POST needs `X-Actionmic: 1` + JSON (403 otherwise),
  16 KB body cap, file names checked against the meeting list, key values never sent (only "set or not").
  `/api/notes` refused (409) for the meeting a bot is still writing. UI sets meeting text with textContent only.
- [x] UI: library sidebar with search and live badge; status pill; Send/schedule, Live (transcript, talk time, log,
  stop), Meeting (notes cards, tickable action items, talk time, filterable transcript, regenerate notes), Ask
  (answers with links to the cited moment). Light/dark, keyboard and screen-reader labels.
- [x] Tests: 25 pass (CSRF, bad file names, hidden keys, log parsing, fake-bot start/stop, one bot at a time,
  scheduler with a fake clock, 409 on live notes, `--stop-file`).
- [x] End to end with a fake bot and made-up meetings (no Jitsi): `starting → lobby → in_call → leaving → done`,
  exit 0, stop file consumed, live notes request 409. Checked in a browser: no console errors, no overflow at 375 px.
- [ ] Not tried: a real Jitsi call driven from the app, `Actionmic.bat` from a fresh double-click, a real Ask answer.

### Phase 6: Polish and demo
- Rewrite README: what it is, a 30-second GIF, setup in 4 commands, the architecture diagram, limits, privacy, consent.
- A **made-up** sample meeting in `examples/` to show the output format (never a real call).
- All tests pass with one command, and a fresh clone runs following the README.

Result (2026-12-02):
- [x] README rewritten: what it is, how it works (mermaid), setup in 3 commands + `.env`, app and CLI use, privacy
  and consent, limits, tests, project layout, credits.
- [x] `examples/2026-11-28_190000.md`: a made-up 3-person call in the bot's exact format, with notes.
- [x] `docs/app-home.png`, `docs/app-meeting.png`: the app serving a temp folder holding only that example
  (headless Chrome, dark theme). No real meeting can appear.
- [x] Fresh `git clone` into an empty folder: 26/26 tests pass. Only code, docs and the example are in it.
  Not repeated: a full `pip install` from scratch in a new venv (the clone used the existing one).
- [ ] Skipped: an animated GIF (screenshots show the same thing and need no extra tooling).

### Phase 7: Other platforms and recordings (done 2026-12-08)
Bots can't join Google Meet (bot check), and Zoom/Teams bots need an SDK app or a signed-in account. Round-about way:
the meeting runs in the user's own app, and actionmic listens on the laptop or reads the recording afterwards.

- [x] **Record this computer** (app card, `POST /api/record`): runs the existing `actionmic.py record --stop-file F`
  as the app's one job. Mic = "You", WASAPI loopback of the speakers = "Others". `record` now honours the stop file,
  prints `Transcribing to` and an `[in_call]` line, so the app's live view and log parsing work unchanged.
- [x] **Upload a recording** (app card, `POST /api/upload?name=&lang=`, raw bytes, `X-Actionmic: 1` +
  `application/octet-stream`, 4 GB cap, streamed to `meetings/.uploads/<time><ext>`, extension allow-list; the user's
  file name is only a label and never reaches a command line). Runs `actionmic.py transcribe FILE --stop-file F`;
  the app's copy is deleted when the job ends.
- [x] `transcribe`: ffmpeg (already on this laptop; winget) decodes any audio/video to 16 kHz mono; `split()` cuts it
  offline with the same rules as `Source` (pause past 4 s, cap 15 s, ≥ 0.3 s voice), each chunk starting at its first
  voice, so timestamps are positions in the recording. Fed to the existing Whisper worker one part at a time, so Stop
  keeps what's done and still writes notes. One mixed track: every line is "Speaker".
- [x] `stop_requested` moved from `meetbot.py` to `actionmic.py`, shared by join, record and transcribe.
- [x] Tests: 29 pass (`split` timings, ffmpeg decode incl. a `-`-named file and junk, upload CSRF/type/size/busy,
  streamed 3 MB upload, cleanup, record start/stop, command lines).
- [x] Live: made-up 2-voice TTS clip as m4a via CLI: 3 lines, timestamps 00:03/00:06/00:10, notes written (Gemini
  3.8-flash timed out, lite took over). In the app: a file put into the upload card → upload → Live "Transcribing" →
  done → "notes skipped" on silence; `.uploads` emptied. Test meetings deleted afterwards.
- [x] Live QA round (2026-12-08, app running with keys blanked so notes skip): uploads 20/20 via a script sending
  the browser's exact request: junk `.mp3` and a video with no audio fail with a clear `[error]`; an mp4 with speech
  and an accented name gives 3 lines at 00:03/00:06/00:10; Stop mid-way through a 3 min file finishes in 1.6 s with
  the partial transcript; a second upload or a record while busy gets 409 and leaves no file; an upload cut off
  mid-body leaves no file and the server keeps going; a foreign Host or a missing `X-Actionmic` gets 403; `.uploads`
  empty after every job. **Record this computer** clicked in the app with TTS on the speakers: both sentences word
  for word as "Others", Stop → done, exit 0, in 1 s.
- [x] Bugs found by review/QA and fixed: two uploads in the same second shared a file name (the loser's cleanup
  could delete the winner's file; names now get a random suffix); Stop while notes were being written got the
  process killed 20 s later (transcribe now prints a `Leaving:` line once all parts are queued, so the app treats
  it as leaving); `split()` copied the audio twice more (~460 MB per hour; now `einsum` on a view); ffmpeg errors
  were cut mid-word and named the app's copy; a closed window mid-upload printed a traceback; the Stop prompt said
  "leaves the call" for recordings and uploads.
- Gotcha: the room's mic is "You" even without a call: anyone talking near the laptop is transcribed.
- [x] **Speaker names for uploads** (2026-12-08): one voice embedding per part with the WeSpeaker ResNet34 ONNX model
  (`Wespeaker/wespeaker-voxceleb-resnet34-LM`, 26 MB, via onnx-asr 0.12's unexported `Manager().create_se`, so it
  runs on the same Microsoft-signed onnxruntime: Smart App Control is **On** here and would block sherpa-onnx or
  torch DLLs). `cluster()`: average-linkage on cosine similarity, `SAME_VOICE = 0.5`, "Speaker 1, 2..." in order
  of first appearance. Fails soft to "Speaker" (offline before the first download). **Rename** in the meeting's Talk
  time (`POST /api/rename {file, from, to}`): rewrites only `[mm:ss] **Name:**` lines, atomically; refused while the
  meeting is being written or its notes are; name 1-50 chars, no `*`/control chars; renaming onto an existing name
  merges. Notes keep the old name until regenerated (the UI says so).
  - Live: made-up two-voice TTS meeting (Zira/David, 6 turns, 7 parts): similarities 0.74-0.92 same voice,
    0.16-0.23 different; all 7 lines labelled right; upload to done in 12 s; voices step 4.1 s incl. model load,
    offline once cached. In the app: Rename → transcript, header, sidebar, talk card updated; bad name shows the
    error; Cancel restores; no overflow at 375 px. Tests: 31 pass (`cluster`, rename incl. merge/regex/409/CSRF).
  - **Real recording (2026-12-08):** AMI meeting ES2004a (CC BY 4.0, 17.5 min, 4 real people, ground truth from
    pyannote's AMI-diarization-setup RTTM), scored by speech time per part:
    - `SAME_VOICE = 0.5` (from TTS) found **28 speakers**, 67% right. Real voices are far less self-similar than
      TTS. Sweep: 0.2-0.25 → 5 speakers, 76%; 0.35 → 11; 0.6 → 46. **Now 0.25** (TTS pair still apart: 0.16-0.23).
    - Bug: `SILENCE_RMS = 300` (live-mic value) kept only **69%** of this quieter file's speech out of transcription.
      `split()` now sets "voice" per file: max(3 × 10th-pct level, 0.2 × 90th-pct), clipped to [50, 300] → **91%**
      (AMI 140, TTS 300, 95%-silent file 175, digital silence 50 = nothing). Tested on a faint tone and on hiss.
    - Ceiling: one label per 4-15 s part caps this meeting at 78% (people trade turns inside a part); shorter parts
      (1-8 s) raise the ceiling to 81-82% but noisier embeddings keep accuracy at 76-78%, and Whisper prefers long
      parts, so parts stay 4-15 s. Folding small clusters into big ones changed nothing (dropped).
    - Result: 5 found; 4 map to the 4 people (83/69/78/75% of each found speaker's time is that person), the 5th
      is a 9 s scrap. Speakers are now numbered by speech time (Speaker 1 talks most; the scrap is last), since
      numbering by first appearance opened the transcript with "Speaker 2". App upload → done in **90 s** for
      17.5 min (147 lines). Downloaded files and test meetings deleted.
  - Not tried: a second real meeting (one meeting calibrated the threshold), a 1 h file.
- [x] **Browser E2E QA (2026-12-09)**, in real Chrome with the file picker:
  - Upload OK: two-voice mp3 (7/7 lines and speakers right, notes, rename, merge by renaming to an existing
    name, regenerate notes uses the new name), same file 24 dB quieter (7/7), 3 min m4a stopped mid-way (26/30
    parts kept, copy deleted), mp4 with an accented name + auto-detect language. Refused cleanly: no file,
    .txt, corrupt mp3, video with no audio, a second job while busy, a name with `*`.
  - Bugs fixed: an empty file said "must be under 4 GB" (now "that file is empty"); a silent file loaded Whisper
    and left an empty "Untitled meeting" (now fails fast: "No speech found"); the empty live view said
    "Listening" for uploads and after the end; "a notetaker is already running" for any busy job (now names
    notetaker, recording or upload); a stale "busy" error stayed on the Record/Upload cards after the job ended.
  - Record OK: starts, loopback captured as Others, Stop saves, muted mic warned. With other audio playing
    nonstop (loopback median RMS ~1000 > 300) there are no pauses, so lines are cut every 15 s, mid-sentence.
    Not tested: "You" with a live voice (the laptop mic sent pure silence).

## Later (not now): hosting
Not needed for this prototype. The bot needs a full Chrome, ~1–2 GB RAM per meeting, so an AWS free-tier
`t2/t3.micro` (1 GB) is too small. Path if wanted: Docker image with Chrome + Xvfb on a small VM. A self-hosted
Jitsi server would also remove the moderator-login step.

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| meet.jit.si changes policy (bot checks, guest rules) | Bot can't join | Same code works on any Jitsi server; self-host later if needed |
| Jitsi's `APP` internals change | Audio or state detection breaks | Open source, so readable; all page access in one place; loud warning when no audio arrives |
| Whisper too slow for several speakers on CPU | Transcript lags | Lighter model, longer chunks; transcript catches up after the call |
| Free LLM limits shrink or change | Notes fail | Model and provider fallback; transcript always saved first |
| Hindi/Hinglish speech | Weaker transcript | `--lang hi` and `--model onnx-community/whisper-small` or `...whisper-large-v3-turbo` (tested 2026-12-05); `whisper-base` writes Urdu script |
| Privacy | Friends' talk goes to the LLM provider for notes | Tell friends; Groq for sensitive calls; documented in README |

## Conventions
- Tests: `.venv\Scripts\python test_actionmic.py`, which must pass before every commit.
- Python 3.12, venv in `.venv`. Dependencies: numpy, onnx-asr, PyAudioWPatch, playwright. New ones need a reason
  in the decision log.
- Secrets only in `.env` (gitignored). `meetings/` and `.bot-profile/` are gitignored.
- Always tell people in the meeting that it's being recorded. The bot's name says what it is.

## Decision log
- 2026-12-02: Scope changed from "local audio recorder" to "Recall-style local meeting bot". The existing recorder is
  kept as `record` and as the fallback.
- 2026-12-02: Hosted free LLM API instead of Ollama (laptop too weak). Default Gemini, fallback Groq/OpenRouter
  via one OpenAI-compatible client in stdlib `urllib`.
- 2026-12-02: Bot joins as a **guest**, no bot account (my choice).
- 2026-12-02: Playwright with installed Chrome (`channel="chrome"`), headed; no browser download.
- 2026-12-02: Notes go **above** the transcript in the same file; rerun replaces them, written atomically. If the
  chosen provider fails, the next model/provider with a key is tried automatically.
- 2026-12-02: Model fallback inside each provider, because the free tier's best Gemini model is often overloaded.
  `GEMINI_MODEL=a,b` in `.env` overrides the list.
- 2026-12-02: Google Meet dropped: Google's bot check refuses the Playwright-driven guest, and evading it is out
  of scope. **Switched to Jitsi Meet** (meet.jit.si), where the automated guest is accepted.
- 2026-12-02: Transcript from **per-participant audio + local Whisper** (names from Jitsi's participant list), not
  captions: works offline, needs no server feature, and reuses `Source` + `transcribe_worker`.
- 2026-12-02: App: stdlib server + vanilla JS UI, Chrome --app window; stop via stop-file.
- 2026-12-02: UI redesigned in an Apple style: system font, light-first with dark, inset grouped cards, segmented
  tabs, translucent sidebar.
- 2026-12-05: Bot Chrome runs with `--mute-audio`: it taps audio.js, never needs speakers, and with you on the same
  laptop its playback of the call was picked up by your mic (echo). Checked with a WebRTC loopback page: the tap gets
  the same audio (peak ~1.0) with and without the flag. Not tested: a full Jitsi call (room needs a logged-in
  moderator) and the speaker output itself.
- 2026-12-08: Google Meet/Zoom/Teams covered without a bot: **record this laptop** (existing `record`, now in the
  app) or **upload the recording**. Uploads decode with **ffmpeg** (an external program, not a pip dependency;
  `winget install Gyan.FFmpeg`) because the browser can't hand the server a decoded file without a 16 KB-capped JSON
  body, and ffmpeg reads every format Meet/Zoom produce.
- 2026-12-08: Uploads tell voices apart (WeSpeaker embeddings + clustering, no new pip package); real names come from
  the user renaming "Speaker N" in the app, since audio alone can't know names. Not pyannote/sherpa-onnx: unsigned
  native code that Smart App Control blocks, and pyannote needs torch and an HF token.
- 2026-12-05: Hindi test (made-up TTS sentence, `--lang hi`): `whisper-base` gives Urdu script with wrong words;
  `onnx-community/whisper-small` gives Devanagari, mostly right (a few mangled words); `onnx-community/whisper-large-v3-turbo`
  is near exact but a ~3 GB first download. Language Auto gave the same result as `hi` on this clip.

## Sources
- Jitsi, authentication on meet.jit.si: https://jitsi.org/blog/authentication-on-meet-jit-si/
- Moderator-only login on meet.jit.si (forum): https://discuss.privacyguides.net/t/jitsi-meet-no-longer-works-without-an-account-authentication/13779
- Jitsi handbook, advanced user guide (URL config): https://jitsi.github.io/handbook/docs/user-guide/user-guide-advanced
- Jitsi handbook, configuration: https://jitsi.github.io/handbook/docs/dev-guide/dev-guide-configuration
- Jitsi, new transcription architecture: https://jitsi.org/blog/a-new-architecture-for-transcription-and-more/
- Recall.ai, Google Meet bot from scratch: https://www.recall.ai/blog/how-i-built-an-in-house-google-meet-bot
- Groq rate limits: https://console.groq.com/docs/rate-limits
- Gemini API rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
- Free LLM API comparison (OpenRouter): https://openrouter.ai/blog/tutorials/free-llm-apis-compared/
