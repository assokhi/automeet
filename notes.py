"""notes: turn a meeting transcript into AI notes with a free OpenAI-compatible LLM API.

Providers: Gemini (default: best free notes, huge context), Groq (fast, small per-minute budget, so long
transcripts are split into parts and merged), OpenRouter (spare). Keys live in .env (see .env.example).
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ENV_FILE = Path(__file__).parent / ".env"

# budget = most transcript tokens sent in one request (estimated as chars / 4).
# Groq's free tier allows ~8k tokens/minute *including* the reply, so its parts stay small.
# models: tried in order; the free tier's best model is often overloaded (HTTP 503), the lighter one rarely.
PROVIDERS = {
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "key": "GEMINI_API_KEY", "models": ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
               "budget": 200_000, "extra": {"reasoning_effort": "low"}},
    "groq": {"url": "https://api.groq.com/openai/v1/chat/completions",
             "key": "GROQ_API_KEY", "models": ["openai/gpt-oss-120b", "openai/gpt-oss-20b"], "budget": 3_500,
             "extra": {"reasoning_effort": "low", "max_tokens": 3_000}},
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions",
                   "key": "OPENROUTER_API_KEY", "models": ["openai/gpt-oss-120b:free"], "budget": 20_000,
                   "extra": {}},
}

SYSTEM = """You write meeting notes from a transcript. Lines look like `[mm:ss] **Speaker:** text`.
The transcript comes from automatic captions, so it has recognition errors: fix obvious ones silently, never guess.
Use ONLY what the transcript says. Never invent names, dates, numbers, decisions or tasks.
Write in the main language of the transcript.
Reply with one JSON object with exactly these keys:
{"title": "short title for the meeting",
 "summary": "3-5 sentences: what the meeting was about and how it ended",
 "key_points": ["main things discussed"],
 "decisions": ["things that were agreed"],
 "action_items": [{"owner": "who will do it, or null", "task": "what", "due": "when, or null"}],
 "facts": ["dates, times, places, numbers, links, names worth remembering"],
 "open_questions": ["things left unanswered or undecided"],
 "highlights": [{"speaker": "name", "quote": "short memorable line, as said", "time": "mm:ss"}]}
Use an empty list when there is nothing for a key."""

MERGE = """These JSON objects are notes from consecutive parts of ONE meeting, in order.
Merge them into one JSON object with exactly the same keys: one title and one summary for the whole meeting,
combined lists with duplicates removed, and the best 3-6 highlights. Use only what the parts say."""


class NotesError(Exception):
    pass


def load_env(path=ENV_FILE):
    """Read KEY=value lines from .env into os.environ (real environment variables win)."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():  # -sig: Notepad may add a BOM
        k, sep, v = line.partition("=")
        if sep and k.strip() and not k.strip().startswith("#"):
            os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def candidates():
    """(provider, model) pairs to try in order: the chosen provider first, then any other with a key."""
    chosen = os.environ.get("NOTES_PROVIDER") or "gemini"
    if chosen not in PROVIDERS:
        raise NotesError(f"NOTES_PROVIDER={chosen!r} is not one of: {', '.join(PROVIDERS)}")
    pairs = []
    for p in [chosen] + [p for p in PROVIDERS if p != chosen]:
        if os.environ.get(PROVIDERS[p]["key"]):
            override = os.environ.get(f"{p.upper()}_MODEL")  # e.g. GEMINI_MODEL=a,b
            pairs += [(p, m.strip()) for m in (override.split(",") if override else PROVIDERS[p]["models"])]
    if not pairs:
        raise NotesError("no API key set: copy .env.example to .env and add a free key (see README)")
    return pairs


def chat(provider, model, messages):
    """One chat request; retries rate limits and server errors. Returns the reply text."""
    p = PROVIDERS[provider]
    body = {"model": model, "messages": messages,
            "response_format": {"type": "json_object"}, **p["extra"]}
    req = urllib.request.Request(p["url"], json.dumps(body).encode(), {
        "Authorization": f"Bearer {os.environ[p['key']]}", "Content-Type": "application/json",
        "User-Agent": "actionmic"})
    tries = 3  # ~15 s of retries, then the next model takes over
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = json.load(r)
            try:
                return data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError):
                raise NotesError(f"{provider}: unexpected reply: {str(data)[:300]}") from None
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code in (401, 403) or "API key" in detail:  # Gemini says 400 for a bad key
                raise NotesError(f"{provider}: key rejected (HTTP {e.code}); check {p['key']} in .env. {detail}") from None
            if (e.code != 429 and e.code < 500) or attempt == tries - 1:
                raise NotesError(f"{provider}: HTTP {e.code}: {detail}") from None
            try:
                wait = float(e.headers.get("retry-after", ""))
            except ValueError:
                wait = 5 * 2 ** attempt
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == tries - 1:
                raise NotesError(f"{provider}: network error: {e}") from None
            wait = 5 * 2 ** attempt
        wait = min(wait, 90)
        print(f"  {provider} is busy or rate-limited, retrying in {wait:.0f}s...")
        time.sleep(wait)


def parse_json(text):
    m = re.search(r"\{.*\}", text, re.S)  # tolerates ```json fences and chatter around the object
    if not m:
        raise ValueError("no JSON object in reply")
    data = json.loads(m.group())
    if not isinstance(data, dict):
        raise ValueError("reply is not a JSON object")
    return data


def ask_json(provider, model, system, user):
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for _ in range(2):
        text = chat(provider, model, msgs)
        try:
            return parse_json(text)
        except ValueError:
            msgs += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "That was not valid JSON. Reply with the JSON object only."}]
    raise NotesError(f"{provider}: model did not return valid JSON")


def chunk(lines, budget):
    """Group whole lines into parts of at most ~budget tokens (a single huge line gets its own part)."""
    parts, cur, size = [], [], 0
    for line in lines:
        n = len(line) // 4 + 1
        if cur and size + n > budget:
            parts.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += n
    if cur:
        parts.append("\n".join(cur))
    return parts


def make_notes(transcript, provider, model):
    parts = chunk([ln for ln in transcript.splitlines() if ln.strip()], PROVIDERS[provider]["budget"])
    if len(parts) == 1:
        return ask_json(provider, model, SYSTEM, parts[0])
    notes = []
    for i, part in enumerate(parts, 1):
        print(f"  part {i}/{len(parts)}...")
        notes.append(ask_json(provider, model, SYSTEM, f"(Part {i} of {len(parts)} of one meeting)\n\n{part}"))
    # ponytail: the merge request itself isn't split; fine up to ~3 h of talk on Groq. Merge pairwise if needed.
    return ask_json(provider, model, MERGE, json.dumps(notes, ensure_ascii=False))


def render(n, label):
    def items(key, fmt=str):
        return "\n".join(f"- {fmt(v)}" for v in n.get(key) or [] if v) or "- none"

    def action(a):
        if not isinstance(a, dict):
            return f"[ ] {a}"
        due = f" (due: {a['due']})" if a.get("due") else ""
        return f"[ ] **{a.get('owner') or 'unassigned'}:** {a.get('task', '')}{due}"

    def quote(h):
        if not isinstance(h, dict):
            return str(h)
        return f"\"{h.get('quote', '')}\" ({h.get('speaker') or '?'}, {h.get('time') or '?'})"

    return "\n\n".join([
        "## Notes",
        f"_AI notes by {label}, {datetime.now():%Y-%m-%d %H:%M}. They can be wrong: check the transcript below._",
        f"**{n.get('title') or 'Meeting'}**",
        n.get("summary") or "(no summary)",
        "### Key points\n\n" + items("key_points"),
        "### Decisions\n\n" + items("decisions"),
        "### Action items\n\n" + items("action_items", action),
        "### Details worth remembering\n\n" + items("facts"),
        "### Open questions\n\n" + items("open_questions"),
        "### Highlights\n\n" + items("highlights", quote),
    ])


def write_notes(path):
    """Add (or replace) a ## Notes section above the transcript in a meeting file. Returns the path."""
    load_env()
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition("## Transcript")
    if not sep:  # a bare transcript without our header
        head, body = "", "\n\n" + text
    if not body.strip():
        raise NotesError(f"{path.name} has no transcript lines yet")
    head = head.split("## Notes")[0].rstrip()  # drop notes from an earlier run
    for provider, model in candidates():
        print(f"Writing notes with {provider} ({model})...")
        try:
            notes = make_notes(body, provider, model)
            break
        except NotesError as e:
            print(f"[warn] {' '.join(str(e).split())[:200]}")  # one line: the app shows only the first
    else:
        raise NotesError("every provider failed; the transcript is unchanged. Rerun: python actionmic.py notes")
    out = f"{head}\n\n{render(notes, f'{provider}/{model}')}\n\n## Transcript{body}".lstrip()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(out, encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash mid-write never corrupts the transcript
    print(f"Notes written: {path}")
    return path
