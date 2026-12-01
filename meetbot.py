"""meetbot: a notetaker bot that joins a Jitsi Meet room (meet.jit.si) as a guest, from this laptop.

Drives the installed Google Chrome with Playwright in its own visible window and its own profile (.bot-profile/),
so it never touches your normal browser. It joins muted, camera off, with a silent fake mic.
"""
import json
import re
import time
import urllib.parse
import wave
from pathlib import Path

PROFILE = Path(__file__).parent / ".bot-profile"
BOT_NAME = "Automeet Notetaker"
JOIN_TIMEOUT = 600        # seconds to wait for a moderator / lobby admission before giving up
MAX_MINUTES = 180         # hard cap on time in a call

# --- Everything that depends on Jitsi's page lives here. The UI is forced to English (--lang=en-US).
JOINED_JS = "() => !!(window.APP && APP.conference && APP.conference.isJoined && APP.conference.isJoined())"
HANGUP_JS = "() => window.APP && APP.conference && APP.conference.hangup && APP.conference.hangup(false)"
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


def join(link: str, name: str = BOT_NAME) -> str:
    """Join the room and stay until it ends, the bot is removed, or Ctrl+C. Returns how it finished."""
    from playwright.sync_api import sync_playwright

    url = jitsi_url(link, name)
    room = url.split("meet.jit.si/")[1].split("#")[0]
    PROFILE.mkdir(exist_ok=True)
    args = ["--lang=en-US", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={silent_wav(PROFILE / 'silence.wav')}"]
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, channel="chrome", headless=False,
                                                   locale="en-US", args=args)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        state, last, start, joined_at = "loading", None, time.time(), None
        try:
            print(f"Opening https://meet.jit.si/{room} as '{name}' ...")
            page.goto(url)
            while True:
                state = state_of(page, room)
                if state != last:
                    print(f"  [{state}] {MESSAGES.get(state, '')}")
                    last = state
                if state in ("refused", "ended"):
                    return state
                if state == "in_call":
                    joined_at = joined_at or time.time()
                    if time.time() - joined_at > MAX_MINUTES * 60:
                        print(f"Leaving: {MAX_MINUTES}-minute limit reached.")
                        return "ended"
                elif joined_at is None and time.time() - start > JOIN_TIMEOUT:
                    print(MESSAGES["timed_out"])
                    return "timed_out"
                page.wait_for_timeout(1000)
        except KeyboardInterrupt:
            print("\nLeaving...")
            return "left"
        finally:
            if state not in ("refused", "ended"):
                leave(page)
            try:
                ctx.close()
            except Exception:
                pass
