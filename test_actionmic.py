"""Run: python test_actionmic.py  (no audio hardware, network or browser needed)"""
import contextlib
import io
import json
import os
import queue
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

import app
import actionmic as am
import library
import meetbot
import notes


def test_resample():
    stereo48k = np.full(48000 * 2, 16384, np.int16).tobytes()  # 1 s of stereo at 48 kHz, value 0.5
    out = am.to_mono16k(stereo48k, channels=2, rate=48000)
    assert len(out) == 16000 and out.dtype == np.float32 and np.allclose(out, 0.5)


def test_cut():
    src = am.Source("You", {"maxInputChannels": 1, "defaultSampleRate": 16000})
    q, loud, quiet = queue.Queue(), np.full(1600, 5000, np.int16).tobytes(), bytes(3200)
    for _ in range(10):                      # 1 s of speech, then cut immediately: too short, no pause yet
        src.callback(loud, 1600, None, None)
    src.cut(q)
    assert q.empty() and src.peak == 5000
    src.t_loud -= 3                          # pretend 3 s passed in silence -> short phrase gets cut
    src.cut(q)
    t0, who, audio = q.get_nowait()
    assert who == "You" and len(audio) == 16000
    for _ in range(50):                      # 5 s of pure silence -> dropped, never transcribed
        src.callback(quiet, 1600, None, None)
    src.cut(q, force=True)
    assert q.empty() and not src.blocks


def test_clean():
    assert am.clean("[BLANK_AUDIO]") == ""
    assert am.clean(" (upbeat music) Hello  [Music] team ") == "Hello team"


FAKE_TRANSCRIPT = "\n".join(f"[{i // 60:02d}:{i % 60:02d}] **{'Asha' if i % 2 else 'Ben'}:** line {i} about the picnic"
                            for i in range(40))  # made-up meeting, never real content
FAKE_REPLY = ('```json\n{"title": "Picnic plan", "summary": "They planned a picnic.", "decisions": ["Go Saturday"],'
              ' "action_items": [{"owner": "Asha", "task": "book the park", "due": "Friday"}, {"task": "bring food"}],'
              ' "highlights": [{"speaker": "Ben", "quote": "Bring the guitar!", "time": "00:07"}]}\n```')


def with_fake_chat(replies, budget=10_000):
    """Point notes at a fake 'test' provider whose chat() returns replies in order and records prompts."""
    sent = []
    notes.PROVIDERS["test"] = {"key": "TEST_KEY", "models": ["busy", "fake"], "budget": budget, "extra": {}}
    os.environ.update(TEST_KEY="x", NOTES_PROVIDER="test")
    it = iter(replies)

    def fake_chat(provider, model, messages):
        if model == "busy":  # first model is always overloaded: write_notes must fall back to the next
            raise notes.NotesError("HTTP 503: high demand")
        sent.append(messages[-1]["content"])
        return next(it)

    notes.chat = fake_chat
    return sent


def test_load_env():
    with tempfile.TemporaryDirectory() as d:
        env = Path(d) / ".env"
        env.write_text("﻿# comment\nAM_TEST_A = 'one'\nAM_TEST_B=\nAM_TEST_C=\"x=y\"\n", encoding="utf-8")
        os.environ["AM_TEST_A"] = "real env wins"
        notes.load_env(env)
        assert os.environ["AM_TEST_A"] == "real env wins"
        assert os.environ["AM_TEST_B"] == "" and os.environ["AM_TEST_C"] == "x=y"


def test_chunk():
    lines = FAKE_TRANSCRIPT.splitlines()
    parts = notes.chunk(lines, budget=50)
    assert len(parts) > 1 and "\n".join(parts).splitlines() == lines        # nothing lost, order kept
    assert all(len(p) // 4 <= 50 + 20 for p in parts)
    assert notes.chunk(lines, budget=10_000) == [FAKE_TRANSCRIPT]


def test_render():
    md = notes.render(notes.parse_json(FAKE_REPLY), "test/fake")
    assert "**Picnic plan**" in md and "- Go Saturday" in md
    assert "- [ ] **Asha:** book the park (due: Friday)" in md and "- [ ] **unassigned:** bring food" in md
    assert '"Bring the guitar!" (Ben, 00:07)' in md
    assert md.count("- none") == 3                                          # key_points, facts, open_questions


def test_bad_json_retries_once():
    sent = with_fake_chat(["sorry, here you go:", FAKE_REPLY])
    assert notes.make_notes(FAKE_TRANSCRIPT, "test", "fake")["title"] == "Picnic plan"
    assert "not valid JSON" in sent[1]


def test_map_reduce():
    sent = with_fake_chat([FAKE_REPLY] * 10, budget=100)
    notes.make_notes(FAKE_TRANSCRIPT, "test", "fake")
    n = len(notes.chunk(FAKE_TRANSCRIPT.splitlines(), 100))
    assert n > 1 and len(sent) == n + 1 and sent[0].startswith(f"(Part 1 of {n}")
    assert '"Picnic plan"' in sent[-1]                                       # merge call gets the part notes


def test_write_notes_twice():
    with_fake_chat([FAKE_REPLY, FAKE_REPLY.replace("Picnic plan", "Picnic v2")])
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "m.md"
        f.write_text(f"# Meeting 2026-12-02 10:00\n\n## Transcript\n\n{FAKE_TRANSCRIPT}\n\n", encoding="utf-8")
        notes.write_notes(f)
        notes.write_notes(f)                                                 # rerun replaces, never stacks
        out = f.read_text(encoding="utf-8")
        assert out.startswith("# Meeting") and out.count("## Notes") == 1 and "Picnic v2" in out
        assert "test/fake" in out                                            # fell back past the busy model
        assert out.index("## Notes") < out.index("## Transcript") and out.endswith(FAKE_TRANSCRIPT + "\n\n")


def test_jitsi_url():
    for link in ("https://meet.jit.si/Our_Call-7", "meet.jit.si/Our_Call-7", "Our_Call-7",
                 " https://meet.jit.si/Our_Call-7#config.foo=1 ", "https://meet.jit.si/Our_Call-7?x=1"):
        url = meetbot.jitsi_url(link)
        assert url.startswith("https://meet.jit.si/Our_Call-7#userInfo.displayName=%22Actionmic%20Notetaker%22&"), link
        assert "config.startWithAudioMuted=true" in url and "config.foo" not in url and "x=1" not in url
    assert "%22Rahul%27s%20bot%22" in meetbot.jitsi_url("room1", "Rahul's bot")    # name is quoted, not injected
    for bad in ("https://evil.com/room1", "http://meet.jit.si/room1", "ab", "meet.jit.si/a/b", "room1 --flag",
                "javascript:alert(1)", "https://meet.jit.si.evil.com/room1"):
        try:
            meetbot.jitsi_url(bad)
            raise AssertionError(f"accepted {bad!r}")
        except ValueError:
            pass
    try:
        meetbot.jitsi_url("room1", "x" * 51)
        raise AssertionError("accepted a 51-character name")
    except ValueError:
        pass


def test_classify():
    c = meetbot.classify
    assert c("anything", joined=True) == "in_call"
    assert c("Asking to join meeting…\nThe conference has not yet started because no moderators have yet arrived.",
             False) == "waiting_moderator"                                                  # text from the live probe
    assert c("Asking to join meeting…\nYou'll join as soon as someone accepts your request", False) == "lobby"
    assert c("Your join request was rejected by a moderator.", False) == "refused"
    assert c("Ouch! Rahul kicked you out of the meeting", False, url_ok=False) == "refused"   # not 'ended'
    assert c("Start meeting", False, url_ok=False) == "ended"                                # navigated away
    assert c("", False) == "loading"


def test_plausible():
    p = am.plausible
    for junk in ("Thanks for watching!", "İzlediğiniz için teşekkürler.", "In " * 300, "R" * 400, "", " . "):
        assert not p(junk, 5.0), junk[:30]                                # the real hallucinations from a live test
    assert p("Let's meet Saturday at 6, I'll book the table and Ben brings the cake.", 5.0)
    assert p("Thanks for watching the kids on Saturday, Ben, that really helped us a lot.", 5.0)  # long: kept
    assert not p("one two three " * 10, 2.0)                               # far too many words for 2 s of audio
    src, q = am.Source("Asha", {"maxInputChannels": 1, "defaultSampleRate": 16000}), queue.Queue()
    src.callback(np.full(1600, 5000, np.int16).tobytes(), 1600, None, None)   # one 0.1 s noise spike...
    for _ in range(30):
        src.callback(bytes(3200), 1600, None, None)                           # ...in 3 s of silence
    src.cut(q, force=True)
    assert q.empty()                                                       # never reaches Whisper


def test_speakers():
    import base64
    sp, q = meetbot.Speakers(), queue.Queue()
    loud = base64.b64encode(np.full(8192, 5000, np.int16).tobytes()).decode()
    quiet = base64.b64encode(bytes(8192 * 2)).decode()
    for _ in range(2):                                   # ~1 s each from two people, as audio.js sends it
        sp.on_audio("p1", "Asha", loud)
        sp.on_audio("p2", "Ben", quiet)
    sp.on_audio("p1", "Asha K", loud)                    # renamed mid-call: next lines use the new name
    sp.on_audio("p1", "Unknown", loud)                   # her last audio after Jitsi forgot her: keep the name
    sp.cut(q, force=True)
    t0, who, audio = q.get_nowait()
    assert who == "Asha K" and len(audio) == 4 * 8192 and q.empty()   # Ben only sent silence: nothing queued
    assert set(sp.by_id) == {"p1", "p2"} and sp.last_audio is not None


# made-up meetings, never real content. Newest first: D (empty file), C (notes, no tasks), B (no notes), A (full)
LIB = {
    "2026-11-30_180000.md": "# Meeting 2026-11-30 18:00\n\n## Notes\n\n_AI notes by test/fake, 2026-11-30 19:00._\n\n"
                            "**Picnic plan**\n\nThey planned a picnic in the park.\n\n### Key points\n\n- Saturday\n\n"
                            "### Action items\n\n- [ ] **Asha:** book the park (due: Friday)\n"
                            "- [ ] **Ben:** bring <script>alert(1)</script>\n\n### Open questions\n\n- none\n\n"
                            "## Transcript\n\n[00:02] **Ben:** shall we go Saturday?\n\n"
                            "[00:05] **Asha:** yes, I'll book the park <script>alert(1)</script>\n\n"
                            "[00:09] **Ben:** great\n\n" + "[00:12] **Asha:** more picnic talk\n\n" * 20,
    "2026-12-01_090000.md": "# Meeting 2026-12-01 09:00\n\n## Transcript\n\n[00:01] **Chen:** testing\n\n"
                            "[00:03] **Dev:** hi\n\n[00:04] **Chen:** bye\n\n",
    "2026-12-02_100000.md": "# Meeting 2026-12-02 10:00\n\n## Notes\n\n**Quick sync**\n\n### Key points\n\n- none\n\n"
                            "### Action items\n\n- none\n\n## Transcript\n\n",
    "2026-12-02_120000.md": "",
    "notes.md": "# not a meeting file name, never listed or served\n",
}
A, B, C, D = sorted(f for f in LIB if f != "notes.md")


def fake_library(d):
    for name, text in LIB.items():
        (Path(d) / name).write_text(text, encoding="utf-8")
    return d


def test_load_meetings():
    with tempfile.TemporaryDirectory() as d:
        ms = library.load_meetings(fake_library(d))
    assert [m["file"] for m in ms] == [D, C, B, A]                          # newest first, notes.md ignored
    d_, c, b, a = ms
    assert a["date"] == "2026-11-30 18:00" and a["title"] == "Picnic plan"
    assert a["summary"] == "They planned a picnic in the park." and a["participants"] == ["Ben", "Asha"]
    assert a["actions"] == ["**Asha:** book the park (due: Friday)", "**Ben:** bring <script>alert(1)</script>"]
    assert b["title"] == "Untitled meeting" and b["summary"] == "" and b["participants"] == ["Chen", "Dev"]
    assert b["actions"] == [] and c["actions"] == [] and c["title"] == "Quick sync" and c["summary"] == ""
    assert d_["date"] == "2026-12-02 12:00" and d_["title"] == "Untitled meeting" and d_["participants"] == []


def test_library_html():
    with tempfile.TemporaryDirectory() as d:
        fake_library(d)
        pages = [library.route("/", d), library.route(f"/m/{A}", d), library.route(f"/m/{A}?x=1", d)]
    for status, body in pages:
        assert status == 200 and "<script>" not in body and "&lt;script&gt;alert(1)&lt;/script&gt;" in body
        assert '<html lang="en">' in body and "<main>" in body and "http" not in body.split("<main>")[0]
    index, meeting = pages[0][1], pages[1][1]
    assert index.index(D) < index.index(A) and "Open action items across all meetings" in index
    assert "<strong>Asha:</strong> book the park (due: Friday)" in index and "Chen, Dev" in index
    assert "<h1>Meeting 2026-11-30 18:00</h1>" in meeting and "<em>AI notes by test/fake, 2026-11-30 19:00.</em>" in meeting
    assert '<input type="checkbox" disabled> <strong>Asha:</strong> book the park' in meeting
    assert "<p>[00:02] <strong>Ben:</strong> shall we go Saturday?</p>" in meeting


def test_library_rejects_bad_paths():
    with tempfile.TemporaryDirectory() as d:
        fake_library(d)
        for bad in ("/m/../x.md", "/m/..%2Fx.md", "/m/..%2F..%2Fx.md", "/m/%2e%2e/x.md", "/m/notes.md",
                    "/m/2099-01-01_000000.md", f"/m/{A}/", f"/m/{A}%00", "/m/", "/x", "//evil.com/"):
            assert library.route(bad, d)[0] == 404, bad


def test_library_server():
    with tempfile.TemporaryDirectory() as d:
        srv = library.server(fake_library(d), port=0)                       # ephemeral port, 127.0.0.1 only
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            host, port = srv.server_address
            assert host == "127.0.0.1"
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/m/{A}", timeout=5) as r:
                assert r.status == 200 and "Picnic plan" in r.read().decode()
            for path, host_header in ((f"/m/..%2F{A}", None), ("/", "evil.example:80")):  # 404; DNS rebinding
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host_header} if host_header else {})
                try:
                    urllib.request.urlopen(req, timeout=5)
                    raise AssertionError(f"served {path}")
                except urllib.error.HTTPError as e:
                    assert e.code == (403 if host_header else 404)
        finally:
            srv.shutdown()
            srv.server_close()


def test_ask():
    with tempfile.TemporaryDirectory() as d:
        ms = library.load_meetings(fake_library(d))
        budget = 1000 + 150                                                 # room for D, C, B but not the long A
        ctx = library.context(ms, budget)
        assert len(ctx) // 4 <= budget - 1000 and A not in ctx
        assert ctx.index(f"=== {D} (2026-12-02 12:00) ===") < ctx.index(f"=== {C}") < ctx.index(f"=== {B}")
        sent = with_fake_chat(['{"answer": "Asha will book the park.", "citations": [{"meeting": "%s", '
                               '"time": "00:05", "quote": "I\'ll book the park"}, {"meeting": "%s", "time": null, '
                               '"quote": "hi"}]}' % (A, B)], budget=budget)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            reply = library.ask("what did Asha promise?", d)                 # "busy" model fails, "fake" answers
        assert reply["answer"] == "Asha will book the park." and "[warn]" in out.getvalue()
        assert sent == [f"{ctx}\n\nQuestion: what did Asha promise?"]
        assert f'- {A} [00:05] "I\'ll book the park"' in out.getvalue() and f'- {B} "hi"' in out.getvalue()
    with tempfile.TemporaryDirectory() as d:
        try:
            library.ask("anything?", d)
            raise AssertionError("asked with no meetings")
        except notes.NotesError as e:
            assert "no meetings" in str(e)


# --- app.py. A fake bot: says it's in the call, then waits for the stop file like meetbot.join does.
FAKE_BOT = """import os, sys, time
print('  [loading] ')
print('  [in_call] In the call.')
print('Transcribing to ' + os.path.join('meetings', '2026-12-02_100000.md'))
print('[00:01] **Asha:** hello')
end = time.time() + 30
while not os.path.exists(sys.argv[1]) and time.time() < end:
    time.sleep(0.05)
os.remove(sys.argv[1])
print('Leaving: stopped from the app.')
"""


def fake_command(url, name, lang, stop_file):
    return [sys.executable, "-u", "-c", FAKE_BOT, str(stop_file)]


def wait_for(cond, secs=20):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


GOOD = {"X-Actionmic": "1", "Content-Type": "application/json"}


def call(port, path, body=None, headers=GOOD):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers if data else {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


@contextlib.contextmanager
def app_server(d):
    srv = app.make_server(d, port=0, command=fake_command)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield srv, srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_app_csrf():
    with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
        assert call(port, "/api/stop", {}, {"Content-Type": "application/json"})[0] == 403            # no header
        assert call(port, "/api/stop", {}, {"X-Actionmic": "1", "Content-Type": "text/plain"})[0] == 403
        assert call(port, "/api/stop", {}, {**GOOD, "Host": "evil.example"})[0] == 403          # DNS rebinding
        assert call(port, "/api/stop", {})[0] == 409                                              # allowed; no bot
        status, body = call(port, "/api/join", {"url": "https://evil.com/x", "name": "Bot", "lang": ""})
        assert status == 400 and "meet.jit.si" in body
        assert call(port, "/api/join", {"url": "room1", "name": "Bot", "lang": "en; rm"})[0] == 400


def test_app_bad_files():
    with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
        for bad in ("notes.md", "..%2Fx.md", "../x.md", "2099-01-01_000000.md", f"{A}%00", ""):
            assert call(port, f"/api/meeting/{bad}")[0] == 404, bad
            assert call(port, "/api/notes", {"file": bad})[0] == 404, bad
        status, body = call(port, f"/api/meeting/{A}")
        m = json.loads(body)
        assert status == 200 and m["title"] == "Picnic plan" and not m["live"]
        assert m["transcript"][0] == {"t": "00:02", "speaker": "Ben", "text": "shall we go Saturday?"}
        assert m["talk"][0]["speaker"] == "Asha" and abs(sum(t["share"] for t in m["talk"]) - 1) < 0.01
        sections = {s["name"]: s["items"] for s in m["notes"]["sections"]}
        assert sections["Action items"][0] == "**Asha:** book the park (due: Friday)"
        assert sections["Open questions"] == [] and m["notes"]["by"].startswith("AI notes by test/fake")
        status, page = call(port, "/")
        assert status == 200 and 'lang="en"' in page and '<script src="/app.js"' in page


def test_app_hides_key_values():
    secret = "fake-key-9f3a7c1e5d"
    old = os.environ.get("GEMINI_API_KEY")
    os.environ["GEMINI_API_KEY"] = secret
    try:
        with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
            status, body = call(port, "/api/state")
        assert status == 200 and secret not in body and json.loads(body)["keys"]["gemini"] is True
    finally:
        os.environ.pop("GEMINI_API_KEY") if old is None else os.environ.update(GEMINI_API_KEY=old)


def test_bot_log_parsing():
    st = app.new_state(status="starting")
    seen = []
    for line in ["Loading speech model 'whisper-base' (first run downloads it)...", "  [loading] ",
                 "  [waiting_moderator] Waiting for the host: open the room...", "  [lobby] In the lobby: admit...",
                 "  [in_call] In the call. Press Ctrl+C to make the bot leave.",
                 r"Transcribing to D:\x\meetings\2026-12-02_100000.md", "[00:03] **Asha:** [warn] made-up line",
                 "[warn] Others are in the room but no audio has reached the bot.", "  [ended] The meeting ended.",
                 r"Transcript saved: D:\x\meetings\2026-12-02_100000.md", "[notes skipped] no API key set"]:
        app.apply(st, line)
        seen.append(st["status"])
    assert seen == ["starting", "starting", "waiting_moderator", "lobby"] + ["in_call"] * 4 + ["leaving"] * 3
    assert st["transcript"] == "2026-12-02_100000.md" and st["message"] == "The meeting ended."
    assert st["warnings"] == ["[warn] Others are in the room but no audio has reached the bot.",
                              "[notes skipped] no API key set"]                       # not the transcript line
    app.apply(st, "Transcribing to C:\\evil\\..\\notes.md")
    assert st["transcript"] == "2026-12-02_100000.md"                                 # odd names ignored
    app.finish(st, 0)
    assert st["status"] == "done" and st["exit_code"] == 0
    st = app.new_state(status="starting")
    for line in ["  [in_call] x", "  [refused] removed", "Leaving: should not matter"]:
        app.apply(st, line)
    app.finish(st, 1)
    assert st["status"] == "failed" and len(st["log"]) == 3
    st = app.new_state(log=[str(i) for i in range(50)])
    app.apply(st, "new")
    assert len(st["log"]) == 50 and st["log"][-1] == "new"


def test_bot_start_stop():
    with tempfile.TemporaryDirectory() as d:
        bots = app.BotManager(d, command=fake_command)
        assert not bots.stop()                                                        # nothing to stop
        bots.start("https://meet.jit.si/Our_Call-7", "Actionmic Notetaker", "en")
        try:
            bots.start("room2", "Bot")
            raise AssertionError("started a second bot")
        except app.Busy:
            pass
        wait_for(lambda: bots.state()["status"] == "in_call")
        st = bots.state()
        assert st["url"] == "https://meet.jit.si/Our_Call-7" and st["transcript"] == "2026-12-02_100000.md"
        assert bots.live_file() == "2026-12-02_100000.md"
        stop_file = bots.stop_file
        assert bots.stop() and stop_file.exists() and bots.state()["status"] == "leaving"
        wait_for(lambda: bots.state()["status"] == "done")
        st = bots.state()
        assert st["exit_code"] == 0 and not stop_file.exists() and bots.live_file() is None
        assert st["log"][-1] == "Leaving: stopped from the app." and st["message"] == st["log"][-1]
        assert len(list((Path(d) / ".bots").glob("*.log"))) == 1


class FakeBots:
    def __init__(self):
        self.started, self.busy = [], False

    def start(self, url, name, lang=""):
        if self.busy:
            raise app.Busy("busy")
        self.started.append((url, name, lang))


def test_scheduler():
    now = [1_800_000_000.0]
    with tempfile.TemporaryDirectory() as d:
        path, bots = Path(d) / ".schedule.json", FakeBots()
        s = app.Scheduler(path, bots, clock=lambda: now[0])
        a = s.add("meet.jit.si/Friday_Call", "Bot", "hi", now[0] + 60)
        b = s.add("room22", "Bot", "", now[0] + 120)
        c = s.add("room33", "Bot", "", now[0] + 180)
        for bad in (("https://evil.com/x", "Bot", "", now[0] + 60), ("room1", "Bot", "", now[0] - 3600)):
            try:
                s.add(*bad)
                raise AssertionError(f"scheduled {bad}")
            except ValueError:
                pass
        s.tick()
        assert bots.started == []
        now[0] += 61
        s.tick()
        assert bots.started == [("https://meet.jit.si/Friday_Call", "Bot", "hi")]
        bots.busy, now[0] = True, now[0] + 60
        s.tick()                                                                    # b is due but a bot is running
        assert s.cancel(c["id"]) and not s.cancel(c["id"]) and not s.cancel(a["id"])  # only pending jobs cancel
        jobs = {j["id"]: j for j in app.Scheduler(path, bots).list()}               # reloaded from disk
        assert jobs[a["id"]]["status"] == "started" and c["id"] not in jobs
        assert jobs[b["id"]]["status"] == "skipped" and "already running" in jobs[b["id"]]["reason"]
        late = s.add("room44", "Bot", "", now[0])
        now[0] += app.LATE + 1                                                      # app was closed at that time
        bots.busy = False
        s.tick()
        assert len(bots.started) == 1 and "not running" in {j["id"]: j for j in s.list()}[late["id"]]["reason"]


def test_notes_refused_while_live():
    with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
        srv.bots.st = app.new_state(status="in_call", transcript=A)               # a bot is writing A
        status, body = call(port, "/api/notes", {"file": A})
        assert status == 409 and "still writing" in body and srv.notes_job == {}
        assert json.loads(call(port, f"/api/meeting/{A}")[1])["live"] is True
        state = json.loads(call(port, "/api/state")[1])
        assert [m["file"] for m in state["meetings"] if m["live"]] == [A]


def test_stop_file():
    args = am.cli().parse_args(["join", "room1", "--stop-file", "x.stop", "--lang", "en"])
    assert args.stop_file == "x.stop" and args.lang == "en" and am.cli().parse_args(["app"]).command == "app"
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "bot.stop"
        assert not meetbot.stop_requested(None) and not meetbot.stop_requested(f)
        f.touch()
        assert meetbot.stop_requested(f) and not f.exists() and not meetbot.stop_requested(f)


def test_split():
    sec = lambda n, loud: np.sin(np.arange(int(n * 16000)) / 3) * 0.1 if loud else np.zeros(int(n * 16000))
    audio = np.concatenate([sec(2, 0), sec(5, 1), sec(1, 0), sec(20, 1), sec(3, 0)]).astype(np.float32)
    chunks = am.split(audio)
    # cut 0.6 s into the first pause; the 20 s phrase at MAX_CHUNK, then at its pause; silent tail dropped.
    # Each chunk starts at its first voice, so timestamps are when people spoke.
    assert [t for t, _ in chunks] == [2.0, 8.0, 22.6]
    assert [len(a) / 16000 for _, a in chunks] == [5.6, 14.6, 6.0]
    assert am.split(np.zeros(16000 * 30, np.float32)) == [] and am.split(np.zeros(0, np.float32)) == []
    assert len(am.split(sec(1.05, 1).astype(np.float32))[0][1]) == 16800       # the part-frame at the end is kept
    faint = (np.concatenate([sec(3, 0), sec(5, 1), sec(3, 0)]) * 0.05).astype(np.float32)  # RMS ~116, under 300
    assert [t for t, _ in am.split(faint)] == [3.0]                             # a quiet recording still has speech
    hiss = np.random.default_rng(1).normal(0, 60 / 32768, 16000 * 60).astype(np.float32)  # a minute of room noise
    assert am.split(hiss) == []                                                # ...but noise alone isn't speech


def test_decode():
    import shutil
    import wave
    if not shutil.which("ffmpeg"):
        return print("skip test_decode: ffmpeg not installed")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "-call.wav"                                                  # a name that looks like an option
        with wave.open(str(f), "wb") as w:
            w.setnchannels(2), w.setsampwidth(2), w.setframerate(44100)
            w.writeframes(np.full(44100 * 2, 8192, np.int16).tobytes())           # 1 s stereo, value 0.25
        a = am.decode(f)
        assert abs(len(a) - 16000) < 100 and abs(float(np.median(a)) - 0.25) < 0.01
        (Path(d) / "junk.mp3").write_bytes(b"not audio")
        for bad in ("junk.mp3", "missing.mp3"):
            try:
                am.decode(Path(d) / bad)
                raise AssertionError("decoded junk")
            except SystemExit as e:
                assert str(e).startswith("[error]")
        with wave.open(str(Path(d) / "quiet.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
            w.writeframes(bytes(16000 * 2 * 20))                                  # 20 s of silence
        try:
            am.transcribe_file(Path(d) / "quiet.wav", "no-model-needed", "en")
            raise AssertionError("transcribed silence")
        except SystemExit as e:                                                    # fails before loading Whisper
            assert str(e).startswith("[error] No speech found")


FAKE_JOB = """import os, sys, time
print('  [in_call] 1.0 min of audio, 3 parts with speech.')
print('Transcribing to ' + os.path.join('meetings', '2026-12-02_110000.md'))
print('[00:01] **Speaker:** hello')
stop = sys.argv[sys.argv.index('--stop-file') + 1]
end = time.time() + 30
while not os.path.exists(stop) and time.time() < end:
    time.sleep(0.05)
os.remove(stop)
print('Leaving: stopped from the app.')
"""


def upload(port, name, data=b"ID3fake", headers=None):
    q = urllib.parse.urlencode({"name": name, "lang": "en"})
    h = headers or {"X-Actionmic": "1", "Content-Type": "application/octet-stream"}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/upload?{q}", data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_app_upload_and_record():
    seen, real = [], app.local_command
    app.local_command = lambda *a: seen.append(a) or [sys.executable, "-u", "-c", FAKE_JOB, *real(*a)[3:]]
    try:
        with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
            assert upload(port, "call.mp3", headers=GOOD)[0] == 403                    # JSON type: not an upload
            assert upload(port, "call.mp3", headers={"Content-Type": "application/octet-stream"})[0] == 403
            assert upload(port, "notes.exe")[0] == 400 and upload(port, "call.mp3", b"") == (400, '{"error": "that file is empty"}')
            assert not seen
            status, _ = upload(port, "..\\..\\Team call.MP3", b"x" * 3_000_000)          # 3 MB, streamed
            assert status == 200
            cmd, lang, stop, file = seen[-1]
            assert cmd == "transcribe" and lang == "en" and file.parent.name == ".uploads" and file.suffix == ".mp3"
            assert file.stat().st_size == 3_000_000 and "Team" not in str(file)       # our name, never the user's
            wait_for(lambda: srv.bots.state()["status"] == "in_call")
            st = srv.bots.state()
            assert st["kind"] == "upload" and st["name"] == "Team call.MP3" and st["transcript"] == "2026-12-02_110000.md"
            assert upload(port, "other.wav")[0] == 409                                # one job at a time
            assert call(port, "/api/stop", {})[0] == 200
            wait_for(lambda: srv.bots.state()["status"] == "done")
            assert not file.exists()                                                  # the app's copy is removed

            assert call(port, "/api/record", {"lang": "e n"})[0] == 400
            assert call(port, "/api/record", {"lang": "hi"})[0] == 200
            assert seen[-1][:2] == ("record", "hi") and srv.bots.state()["kind"] == "record"
            wait_for(lambda: srv.bots.state()["status"] == "in_call")
            srv.bots.stop()
            wait_for(lambda: srv.bots.state()["status"] == "done")
    finally:
        app.local_command = real
    cmd = real("transcribe", "hi", "x.stop", Path("u/1.mp3"))
    assert cmd[3:] == ["transcribe", str(Path("u/1.mp3")), "--stop-file", "x.stop", "--lang", "hi",
                       "--model", "onnx-community/whisper-small"]
    args = am.cli().parse_args(cmd[3:])
    assert args.command == "transcribe" and args.file == str(Path("u/1.mp3")) and args.stop_file == "x.stop"


def test_cluster():
    rng = np.random.default_rng(7)
    voices = rng.normal(size=(3, 256))                                   # three made-up "people"
    who = [2, 0, 2, 1, 0, 0, 2, 1]
    embs = voices[who] + rng.normal(scale=0.3, size=(len(who), 256))     # each part = its person + noise
    assert am.cluster(embs) == [1, 2, 1, 3, 2, 2, 1, 3]                  # most parts first; ties by first appearance
    assert am.cluster(embs, weights=[1, 1, 1, 9, 1, 1, 1, 9]) == [2, 3, 2, 1, 3, 3, 2, 1]   # most speech = Speaker 1
    assert am.cluster(embs, threshold=1.1) == list(range(1, 9))          # nothing is that similar: all apart
    assert am.cluster(embs, threshold=-1.1) == [1] * 8                   # everything merges
    assert am.cluster(np.zeros((0, 256))) == [] and am.cluster(embs[:1]) == [1]


def test_rename():
    with tempfile.TemporaryDirectory() as d, app_server(fake_library(d)) as (srv, port):
        before = (Path(d) / A).read_text(encoding="utf-8")
        status, body = call(port, "/api/rename", {"file": A, "from": "Asha", "to": "  Asha K.  "})
        assert status == 200 and json.loads(body)["renamed"] == 21
        after = (Path(d) / A).read_text(encoding="utf-8")
        assert after.count("**Asha K.:**") == 21 and "- [ ] **Asha:** book the park" in after    # notes untouched
        assert after.replace("**Asha K.:**", "**Asha:**") == before.replace("- [ ] **Asha:**", "- [ ] **Asha:**")
        assert {t["speaker"] for t in json.loads(call(port, f"/api/meeting/{A}")[1])["talk"]} == {"Ben", "Asha K."}
        assert call(port, "/api/rename", {"file": A, "from": "Ben", "to": "Asha K."})[0] == 200    # merge two
        assert [t["speaker"] for t in json.loads(call(port, f"/api/meeting/{A}")[1])["talk"]] == ["Asha K."]
        for bad in ("", "  ", "A*B", "two\nlines", "x" * 51, 5):
            assert call(port, "/api/rename", {"file": A, "from": "Asha K.", "to": bad})[0] == 400, bad
        assert call(port, "/api/rename", {"file": A, "from": "Asha K", "to": "Z"})[0] == 404       # exact names only
        assert call(port, "/api/rename", {"file": A, "from": ".*", "to": "Z"})[0] == 404           # not a regex
        assert call(port, "/api/rename", {"file": "../x.md", "from": "a", "to": "b"})[0] == 404
        assert call(port, "/api/rename", {"file": A, "from": "Asha K.", "to": "Z"}, headers={})[0] == 403
        srv.bots.st = app.new_state(status="in_call", transcript=B)
        assert call(port, "/api/rename", {"file": B, "from": "Chen", "to": "Z"})[0] == 409         # still being written
        srv.bots.st = app.new_state()
        assert call(port, "/api/rename", {"file": B, "from": "Chen", "to": "Chen (host)"})[0] == 200
        assert "[00:04] **Chen (host):** bye" in (Path(d) / B).read_text(encoding="utf-8")
        assert not list(Path(d).glob("*.tmp"))


if __name__ == "__main__":
    for t in (test_resample, test_cut, test_clean, test_load_env, test_chunk, test_render,
              test_bad_json_retries_once, test_map_reduce, test_write_notes_twice, test_jitsi_url, test_classify,
              test_plausible, test_speakers, test_load_meetings, test_library_html, test_library_rejects_bad_paths,
              test_library_server, test_ask, test_app_csrf, test_app_bad_files, test_app_hides_key_values,
              test_bot_log_parsing, test_bot_start_stop, test_scheduler, test_notes_refused_while_live,
              test_stop_file, test_split, test_decode, test_app_upload_and_record,
              test_cluster, test_rename):
        t()
        print("ok", t.__name__)
