# automeet: build plan

> **Source of truth for this project.** Every Claude session and agent reads this before working.
> Update the **Status** table and the phase checkboxes when you finish something; add to the
> **Decision log** when a choice changes. Last updated: 2026-12-02.

## Goal

A **Recall.ai-style meeting notetaker that runs entirely on my laptop**. Prototype only: no server, no cost.

```
python automeet.py join https://meet.google.com/abc-defg-hij
```

1. A bot opens its own Chrome window and joins the Google Meet **as a guest** ("Automeet Notetaker").
   I admit it like any other guest.
2. It turns on Meet's built-in captions and saves **who said what, with real names**, to
   `meetings/<date>.md` as the meeting goes.
3. When the meeting ends it writes **AI notes**: summary, key points, decisions, action items (with owner),
   dates/numbers/links mentioned, open questions.
4. Everything stays on the laptop except the one call to a free LLM API for the notes.

Not in scope now: Zoom/Teams, hosting, multiple simultaneous meetings, a public API.

## Status

| Phase | What | Status |
|---|---|---|
| 0 | Foundation: git, .gitignore, PLAN.md, CLAUDE.md | done 2026-12-02 |
| 1 | Notes engine (LLM notes from any transcript) | done 2026-12-02 (live-tested on Gemini) |
| 2 | Meet bot joins as guest (spike) | **blocked 2026-12-02**: Google refuses automated guests; choosing a route (see Phase 2) |
| 3 | Live caption transcript with speaker names | not started |
| 4 | Meeting lifecycle: auto-leave, auto-notes | not started |
| 5 | "Impressive" layer: library page, live notes, ask-your-meetings | not started |
| 6 | Polish: README, demo, architecture diagram | not started |

Do phases in order. Each phase ends with its **Done when** checks passing and a commit.

## Architecture

```mermaid
flowchart LR
  U[me: python automeet.py join URL] --> B[meetbot.py<br/>Playwright + installed Chrome<br/>guest join]
  B -->|captions.js MutationObserver<br/>block id, speaker, text| C[CaptionLog<br/>dedupe + finalize]
  C -->|append line by line| T[(meetings/date.md<br/>transcript)]
  T --> N[notes.py<br/>free LLM API]
  N -->|append ## Notes| T
  R[automeet.py record<br/>existing mic+speaker+Whisper] -. fallback .-> T
```

Files (keep it to these; add a file only when a phase says so):

| File | Role |
|---|---|
| `automeet.py` | CLI entry: `record` (existing local audio recorder), `join <url>`, `notes <file>` |
| `meetbot.py` | Playwright bot: launch Chrome, guest join, captions, lifecycle |
| `captions.js` | Injected into the Meet page: watches the caption area, reports `(blockKey, speaker, text)` |
| `notes.py` | Transcript to notes via an OpenAI-compatible chat API (stdlib `urllib`, no SDK) |
| `test_automeet.py` | All tests, runnable with `.venv\Scripts\python test_automeet.py` (no network, no audio, no browser) |
| `.env` (gitignored) / `.env.example` | API keys and provider choice |

Rule: all logic worth testing lives in **Python** (dedupe, chunking, rendering). `captions.js` only reports raw
DOM state, so it stays tiny and the tricky part is unit-testable.

## Research summary (2026-12-02)

### Free LLM for the notes (replacing Ollama)

Ollama on this laptop (no strong GPU) is slow and its notes are weaker. Free hosted APIs are better and cost $0:

| Provider | Free? | Strong free models | Limits (free) | Fit for a 1 h meeting (~12–15k tokens) |
|---|---|---|---|---|
| **Google Gemini API** (AI Studio) | Yes, Google account, no card | Gemini Flash family (check exact IDs in AI Studio) | Per project, shown in AI Studio; tens to hundreds of requests/day | **Best:** huge context window, so one call handles the whole transcript. Caveat: free-tier prompts **may be used to improve Google products**. |
| **Groq** | Yes, no card | `openai/gpt-oss-120b`, `openai/gpt-oss-20b` | ~30 RPM, 1,000 RPD, **8k tokens/min**, 200k tokens/day | Very fast, but the 8k TPM cap **rejects a 15k request**. Needs chunking: summarize chunks, then merge. |
| **OpenRouter** | Yes, no card | `openai/gpt-oss-120b:free`, `meta-llama/llama-3.3-70b-instruct:free` | 20 RPM, **50 requests/day** | Good backup. |
| Cerebras | No: trial needs a card, credits expire in 30 days | | | Skip. |

All three usable options expose an **OpenAI-compatible** `/chat/completions` endpoint, so one ~40-line client
covers all of them; switching is a `.env` change.

**Decision:** default `gemini` (best notes, single call). `groq` as the fallback and the more private option, with
automatic chunking when the transcript exceeds its token budget. `openrouter` supported by the same code.
Limits change often. Phase 1 step 1 verifies the current model IDs and limits on each console before coding.

### Google Meet bot

Studied: Recall.ai's blog "How to build a Google Meet bot from scratch", MeetMind/Meetingassisant, meeto, MeetProxy,
NousResearch hermes-agent `google_meet` plugin. The common pattern:

- **Playwright drives a headed (visible) Chrome.** Meet often blocks headless browsers. We use the **installed
  Google Chrome** (`channel="chrome"`), so no browser download is needed.
- **Read Meet's own live captions** instead of processing audio. Google already runs speech recognition, and the
  caption DOM carries the **speaker's name**. Zero CPU cost, real names for free.
- Join flow: mic off, camera off, dismiss "Got it" popups, type the guest name, click **Ask to join**, then wait to
  be admitted. Admitted = a `button[aria-label*="Leave call"]` appears.
- Captions: press `c` or click the captions button. Caption area is an `aria-live` region; speaker badge is a
  separate element inside each caption block. **Class names are obfuscated and change**, so select by ARIA
  role/label first and keep every selector in one place at the top of `captions.js`/`meetbot.py`.
- **Meet revises captions after showing them** ("My name is." becomes "Hello, Datta. My name is."). So: give each
  caption block a stable key, keep overwriting its text, and only **finalize** a line when the block disappears
  or goes quiet.
- Inject the JS as a source string (via `page.add_init_script(path=...)`) and call back into Python with
  `page.expose_function("onCaption", ...)`.
- Guest joining works for **personal** Meets (a meeting I create with my own Google account). Company Workspace
  meetings often block guests. Some reports say signed-out bots get redirected away; Phase 2 is a spike to
  confirm guest join works here before building on it.

## Phases

### Phase 0: Foundation (done)
- [x] `git init`, `.gitignore` (excludes `.venv/`, `meetings/`, `.env`, `.bot-profile/`), initial commit.
- [x] `PLAN.md` (this file) and `CLAUDE.md` pointing here.

### Phase 1: Notes engine
Goal: `python automeet.py notes meetings/<file>.md` appends a `## Notes` section. Works on transcripts from the
existing recorder today, so it is useful before the bot exists.

1. **Verify providers (manual, me):** create a free Gemini key at aistudio.google.com and a Groq key at
   console.groq.com. Note the current free model IDs and token/min limits. Put the keys in `.env` (copy
   `.env.example`). Claude never types or stores keys.
2. `.env.example`: `NOTES_PROVIDER=gemini`, `GEMINI_API_KEY=`, `GROQ_API_KEY=`, `OPENROUTER_API_KEY=`, optional
   `NOTES_MODEL=`. Load `.env` with a few lines of stdlib (no python-dotenv).
3. `notes.py`:
   - `PROVIDERS` dict: base URL, default model, input token budget per call.
     Gemini `https://generativelanguage.googleapis.com/v1beta/openai/`, Groq `https://api.groq.com/openai/v1`,
     OpenRouter `https://openrouter.ai/api/v1`. Verify each URL in step 1.
   - `chat(messages)`: one `urllib` POST to `/chat/completions`. Retry with backoff on 429/5xx, and respect
     `retry-after`. Clear error message on 401 (bad key).
   - `make_notes(transcript)`: if it fits the budget (estimate tokens as chars/4), one call. Else split on line
     boundaries into chunks, extract notes per chunk, then one merge call.
   - Prompt asks for **JSON** with: `summary`, `key_points[]`, `decisions[]`,
     `action_items[{owner, task, due}]`, `facts[]` (dates, numbers, links, names), `open_questions[]`,
     `highlights[]` (memorable quotes). `render(notes)` turns the JSON into markdown. If the JSON is invalid, ask
     once more, then fall back to plain text.
   - Never invent: the prompt says "only from the transcript; say 'none' when empty".
4. Wire into `automeet.py`: `notes` subcommand. Also run it automatically at the end of `record` when a key is set.
5. Tests (fake `chat`, no network): chunking keeps every line and respects the budget; `render` shows every
   section and handles empty ones; `.env` parsing; an over-budget transcript triggers map then merge.

**Done when:** tests pass; on a real transcript in `meetings/` the notes are correct and nothing is invented;
switching `NOTES_PROVIDER=groq` also works (chunked).

Progress (2026-12-02):
- [x] `notes.py`, `.env.example`, `notes` subcommand, auto-notes after `record`, 6 new tests (9/9 pass).
- [x] Endpoints verified live with a fake key: Gemini answers HTTP 400 "Please pass a valid API key" (so the URL
  is right), Groq answers 401 "Invalid API Key". Both give a clear "check your key" message.
- [x] Default models: `gemini-3.8-flash` (stable per Google's model list), `openai/gpt-oss-120b` (Groq),
  `openai/gpt-oss-120b:free` (OpenRouter). Override with `GEMINI_MODEL=` etc. in `.env`.
- [x] Live test with a real Gemini key on a made-up 2-minute friends' call (Goa trip): dates, prices, link, budget,
  next meeting, 4 action items with correct owners and due date, open questions. Nothing invented. Missed one
  implied task (Kabir to recalculate each person's share), so the lite model is slightly less thorough.
- [x] Found live: `gemini-3.8-flash` often returns HTTP 503 "high demand" on the free tier. Fix: each provider has a
  model list (Gemini: `gemini-3.8-flash` then `gemini-3.5-flash-lite`; Groq: `gpt-oss-120b` then `gpt-oss-20b`),
  3 tries (~15 s) per model, then the next model. Live result: fell back after ~15 s, notes done in 31 s.
- Invalid JSON is retried once, then that model fails and the next is tried. No plain-text fallback: the
  transcript is always kept and `notes` can be rerun.
- Groq key not added yet, so Groq's split-into-parts path is only covered by tests, not live.

### Phase 2: Bot joins as a guest (spike)
Goal: `python automeet.py join <url>` puts "Automeet Notetaker" into my Meet and keeps it there until Ctrl+C.

1. Add `playwright` to `requirements.txt` and `pip install`. **No** `playwright install`: we use the installed Chrome.
   Check that Windows Smart App Control allows Playwright's bundled `node.exe` driver. If it blocks it, record
   that in the decision log and look at alternatives before going further.
2. `meetbot.py`: `launch_persistent_context(".bot-profile", channel="chrome", headless=False, args=[...])` with
   `--use-fake-ui-for-media-stream` and `--use-fake-device-for-media-stream` (auto-allow permissions with
   silent fake devices, so the bot never transmits real audio or video). Permissions granted for
   `https://meet.google.com`.
3. Join steps, each with a timeout and a clear printed state:
   `opening → prejoin → asking to join → waiting for host → in call` or `denied` / `timed out` / `blocked`.
   - Turn mic and camera off (`button[aria-label*="Turn off microphone"]`, `...camera`), dismiss `Got it`.
   - Fill the name input (look up by role/placeholder "Your name"), click `Ask to join`.
   - Admitted = `button[aria-label*="Leave call"]` visible. Denied = page text like "You can't join this call"
     or "denied" / "removed". Give up after 5 min unadmitted.
4. Ctrl+C clicks Leave call, then closes Chrome.
5. **Manual test:** create a Meet with my personal account, run the bot, admit it, check it appears with its name,
   leave.

Spike result (2026-12-02):
- [x] Playwright 1.65.2 installed; Smart App Control allows its driver; it drives installed Chrome 158.
- [x] `meetbot.py` + `join` subcommand: link validation (only real Meet links/codes reach the browser), state
  machine (`classify`), silent fake mic, auto-mute, leave on Ctrl+C. Tests: 11/11 pass.
- [x] **Guest join is refused.** Same personal-account meeting, same moment:
  plain Chrome, signed out, not automated → "Continue as guest" ("System info will be sent to confirm you're not
  a bot"); Playwright-driven Chrome → "You can't join this video call". So the meeting allows guests, and Google's
  bot check rejects the automated browser. A made-up code shows the same page, so `refused` can't tell them apart.
- Not done: hiding automation from Google's bot check. That's deliberately evading a platform's anti-bot control,
  so it's out of scope.
- Routes left: (a) signed-in bot account, signed in by hand in a normal Chrome window with the bot's profile,
  then reused by the bot (Recall's approach; still needs testing); (b) Chrome extension that reads captions in MY
  own Meet tab: no bot participant, no bot check, no extra account.

**Done when:** the bot reliably joins and leaves 3 times in a row. **If guest join is blocked:** fallback is a
persistent profile that I sign into once myself, by hand, with a spare Google account (`.bot-profile/` keeps the
login). Log the outcome in the decision log.

### Phase 3: Live caption transcript
Goal: during the call, lines like `[03:12] **Rahul:** let's meet Friday at 6` appear in the terminal and in
`meetings/<date>.md`.

1. `captions.js` (injected with `add_init_script`): find the caption region (`[aria-live]` / role region labelled
   captions), `MutationObserver` on `childList, characterData, subtree`. For each caption block, report
   `onCaption(blockKey, speaker, text)`, with the key assigned once per block element (e.g. a `WeakMap` counter).
   Strip icon ligatures and button text ("arrow_downward", "Jump to bottom"). All selectors in one `SEL` object
   at the top.
2. `meetbot.py`: turn captions on (click the captions button, or press `c` as fallback), then confirm the region
   exists. Retry if Meet turned them off.
3. `CaptionLog` (Python, in `meetbot.py`): `update(key, speaker, text, now)` keeps the latest text per key;
   `flush(now)` finalizes blocks that disappeared or were quiet for over 3 s, and splits a block when the speaker
   changes. Finalized lines get the `[mm:ss]` time of the block's **first** appearance and are appended and
   `flush()`ed to the file immediately (crash-safe, like the recorder).
4. Set the caption language to match the meeting (Meet supports English, Hindi and more). Add `--lang` passthrough
   if Meet exposes it reliably; otherwise document "set it in the bot window once".
5. Tests: fake event sequences covering growing text, revised text (prefix changes), two speakers alternating,
   a block vanishing, no duplicate lines, correct timestamps.

**Done when:** a 5-min call with a friend gives a transcript with correct names, no duplicated or half lines,
and nothing lost when talking over each other.

### Phase 4: Lifecycle
1. Auto-leave when the bot is the only participant for 2 min, or when Meet shows it was removed or the meeting
   ended. Hard cap: 3 h.
2. After leaving: run Phase 1 notes on the transcript automatically and print the path.
3. Robustness: if captions stop (DOM changed), print a loud warning within 30 s instead of failing silently. On
   any crash, the transcript so far is already on disk; `notes` can be rerun by hand.
4. The meeting file header gets the Meet code, start/end time and participant names (from the People panel or the
   speakers seen).

**Done when:** I join, talk, everyone leaves, and notes appear with no keypress.

### Phase 5: Make it impressive (pick in this order; stop when it's good enough)
1. **Live notes:** every 5 min the bot writes a rolling "so far" summary into the file (one LLM call on the new
   lines only; skip if no key).
2. **Meeting library page:** `python automeet.py serve` uses stdlib `http.server` to show `localhost:8765` with a
   list of meetings: date, participants, summary, and action items across all meetings. One HTML page, no
   framework.
3. **Ask your meetings:** `python automeet.py ask "what did Rahul promise?"` sends the relevant transcripts and
   notes to the LLM and answers with meeting date and timestamp citations. Gemini's large context lets it take
   many meetings at once, with no vector database needed.
4. Optional **audio backup**: run the existing local recorder at the same time, for meetings where captions fail.

### Phase 6: Polish and demo
- Rewrite README: what it is, a 30-second GIF, setup in 4 commands, architecture diagram (the mermaid above),
  limits, privacy and consent.
- A **fake** sample meeting in `examples/` (made up, never a real call) to show the output format.
- All tests pass with one command, and a fresh clone runs following the README.

## Later (not now): hosting
Not needed for this prototype. If it's wanted later: the bot needs a full Chrome, about 1–2 GB RAM per meeting,
so an AWS free-tier `t2/t3.micro` (1 GB) is too small and would be unreliable. The path then: Docker image with
Chrome + Xvfb (virtual display), run on a small paid VM or a free-credit cloud, and trigger it from a calendar.

## Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Meet blocks guest or automated joins | Phase 2 fails | Headed real Chrome, persistent profile; fallback: profile signed in by hand with a spare account |
| Meet changes its DOM | Captions stop | Selectors in one place, ARIA first, loud warning when no captions for 30 s, audio fallback |
| Free LLM limits shrink or change | Notes fail | Provider switch in `.env`; chunking; retry/backoff; transcript is always saved first |
| Smart App Control blocks Playwright's `node.exe` | Bot can't start | Check first in Phase 2 step 1, before writing bot code |
| Caption language mismatch (Hindi/Hinglish) | Bad transcript | Set caption language; audio + Whisper fallback |
| Privacy | Friends' talk sent to Google on the free tier | Tell friends; use Groq for sensitive calls; documented in README |

## Conventions
- Tests: `.venv\Scripts\python test_automeet.py`, which must pass before every commit.
- Python 3.12, venv in `.venv`. New dependencies need a reason in the decision log (current: numpy, onnx-asr,
  PyAudioWPatch; planned: playwright).
- Secrets only in `.env` (gitignored). `meetings/` is gitignored, since transcripts are private.
- Always tell people in the meeting that it's being recorded. The bot's name says what it is.

## Decision log
- 2026-12-02: Scope changed from "local audio recorder" to "Recall-style local Meet bot". The existing recorder is
  kept as `record` and as the fallback.
- 2026-12-02: Hosted free LLM API instead of Ollama (laptop too weak). Default Gemini, fallback Groq/OpenRouter
  via one OpenAI-compatible client in stdlib `urllib`.
- 2026-12-02: Bot joins as a **guest** (my choice). Signed-in spare profile only if the guest spike fails.
- 2026-12-02: Transcript from **Meet captions** (names for free, no CPU), not from audio.
- 2026-12-02: Playwright with installed Chrome (`channel="chrome"`), headed; no browser download.
- 2026-12-02: Notes go **above** the transcript in the same file (read notes first); rerun replaces them, written
  atomically. If the chosen provider fails, the next one with a key is tried automatically.
- 2026-12-02: Guest join failed: Google's bot check refuses the Playwright-driven Chrome (plain Chrome gets
  "Continue as guest"). We won't build bot-check evasion. Next route pending my choice (signed-in bot account or
  caption-reading Chrome extension).
- 2026-12-02: Model fallback inside each provider (best model, then a lighter one), because the free tier's
  best Gemini model is often overloaded. `GEMINI_MODEL=a,b` in `.env` overrides the list.

## Sources
- Recall.ai, How to build a Google Meet bot from scratch: https://www.recall.ai/blog/how-i-built-an-in-house-google-meet-bot
- MeetMind (Meet caption bot): https://github.com/nakulbjain/Meetingassisant
- meeto (Playwright meet bot, guest mode): https://github.com/ResearchifyLabs/meeto
- MeetProxy (guest join notes): https://github.com/mahi13singh2004/Meetproxy
- Groq rate limits: https://console.groq.com/docs/rate-limits
- Gemini API rate limits: https://ai.google.dev/gemini-api/docs/rate-limits
- Cerebras rate limits: https://inference-docs.cerebras.ai/support/rate-limits
- Free LLM API comparison (OpenRouter): https://openrouter.ai/blog/tutorials/free-llm-apis-compared/
