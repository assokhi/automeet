"""meetbot: a notetaker bot that joins a Jitsi Meet room (meet.jit.si) as a guest, from this laptop.

Drives the installed Google Chrome with Playwright in its own visible window and its own profile (.bot-profile/),
so it never touches your normal browser. It joins muted, camera off, with a silent fake mic.
"""
import base64
import json
import re
import time
import urllib.parse
import wave
from pathlib import Path

from automeet import Source, load_asr, start_transcript

HERE = Path(__file__).parent
PROFILE = HERE / ".bot-profile"
BOT_NAME = "Automeet Notetaker"
JOIN_TIMEOUT = 600        # seconds to wait for a moderator / lobby admission before giving up
MAX_MINUTES = 180         # hard cap on time in a call
ALONE_SECONDS = 120       # leave after being the only one in the room this long
NO_AUDIO_WARN = 60        # warn if others are present but no audio has arrived after this long

# --- Everything that depends on Jitsi's page lives here (and in audio.js). The UI is forced to English.
JOINED_JS = "() => !!(window.APP && APP.conference && APP.conference.isJoined && APP.conference.isJoined())"
HANGUP_JS = "() => window.APP && APP.conference && APP.conference.hangup && APP.conference.hangup(false)"
OTHERS_JS = "() => (window.APP && APP.conference && APP.conference.listMembers) ? APP.conference.listMembers().length : -1"
REFUSED = ("rejected by a moderator", "join request was rejected", "kicked you out", "removed from the meeting",
           "you have been kicked", "removed you from")
WAITING_MODERATOR = ("no moderators have yet arrived", "waiting for the host")
LOBBY = ("as soon as someone accepts your request", "you are in the lobby", "asking to join meeting")
ENDED = ("thank you for using", "you have left the meeting", "call terminated", "meeting has been terminated",
         "the meeting has ended")
LEAVE_BUTTON = re.compile(r"leave the meeting", re.I)
URL_CONFIG = {  # read by Jitsi from the part after '#': skip the device screen, join muted
    "config.prejoinConfig.enabled": "false",
    "config.startWithAudioMuted": "true",
    "config.startWithVideoMuted": "true",
}


def jitsi_url(link: str, name: str = BOT_NAME) -> str:
    """Accept a meet.jit.si link or bare room name; refuse anything else (it goes straight into a browser)."""
    m = re.fullmatch(r"\s*(?:(?:https://)?meet\.jit\.si/)?([A-Za-z0-9_-]{3,100})/?(?:[?#]\S*)?\s*", link)
    if not m:
        raise ValueError(f"not a meet.jit.si room: {link!r} (expected https://meet.jit.si/YourRoomName)")
    if not 1 <= len(name.strip()) <= 50:
        raise ValueError("bot name must be 1-50 characters")
    cfg = {"userInfo.displayName": json.dumps(name.strip()), **URL_CONFIG}
    return f"https://meet.jit.si/{m.group(1)}#" + "&".join(f"{k}={urllib.parse.quote(v)}" for k, v in cfg.items())


def classify(text: str, joined: bool, url_ok: bool = True) -> str:
    """Where is the bot? in_call | refused | waiting_moderator | lobby | ended | loading."""
    if joined:
        return "in_call"
    t = text.lower().replace("’", "'")
    if any(p in t for p in REFUSED):  # before 'ended': a kicked bot also sees end-of-call text
        return "refused"
    if not url_ok:  # Jitsi navigates away from the room after hangup / kick
        return "ended"
    for state, phrases in (("waiting_moderator", WAITING_MODERATOR), ("lobby", LOBBY), ("ended", ENDED)):
        if any(p in t for p in phrases):
            return state
    return "loading"


class Speakers:
    """Routes PCM from audio.js to one automeet.Source per participant, so every line gets its speaker's name."""

    def __init__(self):
        self.by_id, self.last_audio = {}, None

    def on_audio(self, pid, name, b64):
        data = base64.b64decode(b64)
        src = self.by_id.get(pid)
        if src is None:
            src = self.by_id[pid] = Source(name, {"maxInputChannels": 1, "defaultSampleRate": 16000})
        if name and name != "Unknown":  # follow renames, but keep the last real name after someone has left
            src.name = name
        src.callback(data, len(data) // 2, None, None)
        self.last_audio = time.time()

    def cut(self, q, force=False):
        for s in list(self.by_id.values()):
            s.cut(q, force=force)


def silent_wav(path: Path) -> Path:
    """1 s of silence; Chrome loops it as the bot's fake microphone, so it can never make a sound."""
    if not path.exists():
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(bytes(32000))
    return path


def state_of(page, room: str) -> str:
    try:
        joined = bool(page.evaluate(JOINED_JS))
        text = page.inner_text("body", timeout=5000)
    except Exception:  # navigating, or page closed
        joined, text = False, ""
    return classify(text, joined, url_ok=f"/{room.lower()}" in page.url.lower())


def leave(page):
    try:
        page.evaluate(HANGUP_JS)
        page.wait_for_timeout(1500)
    except Exception:
        try:
            page.get_by_role("button", name=LEAVE_BUTTON).first.click(timeout=2000)
        except Exception:
            pass  # window already closed, or the browser driver was stopped by Ctrl+C


MESSAGES = {
    "waiting_moderator": "Waiting for the host: open the room in your browser and log in as moderator.",
    "lobby": "In the lobby: admit 'Automeet Notetaker' from your Jitsi window.",
    "in_call": "In the call. Press Ctrl+C to make the bot leave.",
    "refused": "The bot was refused or removed by a moderator.",
    "ended": "The meeting ended or the bot left.",
    "timed_out": "Gave up: nobody let the bot in within 10 minutes.",
}


def stop_requested(stop_file) -> bool:
    """The app asks the bot to leave by creating this file (Windows can't send Ctrl+C to a child reliably)."""
    if not stop_file or not Path(stop_file).exists():
        return False
    Path(stop_file).unlink(missing_ok=True)
    return True


def join(link: str, name: str = BOT_NAME, model_name: str = "whisper-base", lang=None, stop_file=None):
    """Join the room, transcribe each participant until the meeting ends, the bot is removed, it's alone for
    ALONE_SECONDS, Ctrl+C, or stop_file appears. Returns (how it finished, transcript path or None if it never got in)."""
    from playwright.sync_api import sync_playwright

    url = jitsi_url(link, name)
    room = url.split("meet.jit.si/")[1].split("#")[0]
    model = load_asr(model_name)  # before the browser opens: the first run downloads it
    audio_js = (HERE / "audio.js").read_text(encoding="utf-8")
    speakers, q, path, worker = Speakers(), None, None, None
    PROFILE.mkdir(exist_ok=True)
    args = ["--lang=en-US", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            f"--use-file-for-fake-audio-capture={silent_wav(PROFILE / 'silence.wav')}"]
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, channel="chrome", headless=False,
                                                   locale="en-US", args=args)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.expose_function("onAudio", speakers.on_audio)
        state, last, start, joined_at, alone_since, warned = "loading", None, time.time(), None, None, False
        try:
            print(f"Opening https://meet.jit.si/{room} as '{name}' ...")
            page.goto(url)
            while True:
                if stop_requested(stop_file):
                    print("Leaving: stopped from the app.")
                    return "left", path
                state = state_of(page, room)
                if state != last:
                    print(f"  [{state}] {MESSAGES.get(state, '')}")
                    last = state
                if state in ("refused", "ended"):
                    return state, path
                now = time.time()
                if state == "in_call":
                    if joined_at is None:
                        joined_at = now
                        q, path, worker = start_transcript(model, lang, room=f"https://meet.jit.si/{room}")
                        print(f"Transcribing to {path}")
                    speakers.cut(q)
                    try:
                        page.evaluate(audio_js)  # no-op once running; restarts the tap if Jitsi reloaded the page
                        others = page.evaluate(OTHERS_JS)
                    except Exception:  # page navigating (e.g. kicked): the next state check will tell
                        others = -1
                    alone_since = (alone_since or now) if others == 0 else None
                    if alone_since and now - alone_since > ALONE_SECONDS:
                        print(f"Leaving: alone in the room for {ALONE_SECONDS // 60} minutes.")
                        return "ended", path
                    if not warned and others > 0 and speakers.last_audio is None and now - joined_at > NO_AUDIO_WARN:
                        warned = True
                        print("[warn] Others are in the room but no audio has reached the bot. Jitsi's page may "
                              "have changed (see audio.js), or everyone is muted.")
                    if now - joined_at > MAX_MINUTES * 60:
                        print(f"Leaving: {MAX_MINUTES}-minute limit reached.")
                        return "ended", path
                elif joined_at is None and now - start > JOIN_TIMEOUT:
                    print(MESSAGES["timed_out"])
                    return "timed_out", path
                page.wait_for_timeout(1000)
        except KeyboardInterrupt:
            print("\nLeaving...")
            return "left", path
        finally:
            if state not in ("refused", "ended"):
                leave(page)
            try:
                ctx.close()
            except Exception:
                pass
            if q is not None:  # transcribe what's left, then stop the worker
                speakers.cut(q, force=True)
                q.put(None)
                worker.join()
                print(f"Transcript saved: {path}")
