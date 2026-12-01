"""Run: python test_automeet.py  (no audio hardware, network or browser needed)"""
import os
import queue
import tempfile
from pathlib import Path

import numpy as np

import automeet as am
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
        assert url.startswith("https://meet.jit.si/Our_Call-7#userInfo.displayName=%22Automeet%20Notetaker%22&"), link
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


if __name__ == "__main__":
    for t in (test_resample, test_cut, test_clean, test_load_env, test_chunk, test_render,
              test_bad_json_retries_once, test_map_reduce, test_write_notes_twice, test_jitsi_url, test_classify, test_speakers):
        t()
        print("ok", t.__name__)
