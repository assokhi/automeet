"""meetbot: a notetaker bot that joins a Google Meet as a guest, from this laptop.

Drives the installed Google Chrome with Playwright in its own visible window and its own profile (.bot-profile/),
so it never touches your normal browser. It joins muted with the camera off and a silent fake mic.
"""
import re
import time
import wave
from pathlib import Path

PROFILE = Path(__file__).parent / ".bot-profile"
BOT_NAME = "Automeet Notetaker"
PREJOIN_TIMEOUT = 60   # seconds to reach the "Ask to join" button
ADMIT_TIMEOUT = 300    # seconds to wait for the host to let the bot in

# --- Everything that depends on Meet's page is here. Meet's class names are obfuscated and change, so we match
# --- visible text and ARIA labels. The UI is forced to English (--lang=en-US) so these phrases are stable.
REFUSED = ("you can't join this video call", "denied your request", "you've been removed", "removed you from",
           "no one responded to your request")
WAITING = ("asking to be let in", "wait until a meeting host", "let you in soon", "someone will let you in")
ENDED = ("you left the meeting", "the call has ended", "return to home screen")
PREJOIN = ("ask to join", "join now", "what's your name")
NAME_BOX = re.compile(r"name", re.I)                                   # textbox "Your name"
JOIN_BUTTON = re.compile(r"^\s*(ask to join|join now|join anyway)\s*$", re.I)
LEAVE_BUTTON = re.compile(r"leave call", re.I)
MUTE_BUTTONS = (re.compile(r"turn off microphone", re.I), re.compile(r"turn off camera", re.I))
DISMISS_BUTTONS = re.compile(r"^\s*(got it|dismiss)\s*$", re.I)


def meet_url(link: str) -> str:
    """Accept a Meet link or bare code (abc-defg-hij); refuse anything else (it goes straight into a browser)."""
    m = re.fullmatch(r"\s*(?:https?://)?(?:meet\.google\.com/)?([a-z]{3}-[a-z]{4}-[a-z]{3})(?:[/?#]\S*)?\s*", link, re.I)
    if not m:
        raise ValueError(f"not a Google Meet link: {link!r} (expected https://meet.google.com/abc-defg-hij)")
    return f"https://meet.google.com/{m.group(1).lower()}"


def classify(text: str, leave_button: bool) -> str:
    """Where is the bot? in_call | refused | waiting | ended | prejoin | loading."""
    if leave_button:
        return "in_call"
    t = text.lower().replace("’", "'")  # Meet mixes curly and straight apostrophes
    for state, phrases in (("refused", REFUSED), ("waiting", WAITING), ("ended", ENDED), ("prejoin", PREJOIN)):
        if any(p in t for p in phrases):
            return state
    return "loading"


def silent_wav(path: Path) -> Path:
    """1 s of silence; Chrome loops it as the bot's fake microphone, so it can never make a sound."""
    if not path.exists():
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(bytes(32000))
    return path


def visible(locator) -> bool:
    try:
        return locator.first.is_visible()
    except Exception:  # page navigating or element gone: treat as not there
        return False


def state_of(page) -> str:
    try:
        text = page.inner_text("body", timeout=5000)
    except Exception:
        text = ""
    return classify(text, visible(page.get_by_role("button", name=LEAVE_BUTTON)))


def enter(page, name: str) -> str:
    """Fill the name, mute, ask to join, wait for the host. Returns the final state."""
    asked, start, last = False, time.time(), None
    while True:
        state = state_of(page)
        if state != last:
            print(f"  [{state}]")
            last = state
        if state in ("in_call", "refused", "ended"):
            return state
        for b in page.get_by_role("button", name=DISMISS_BUTTONS).all():
            if visible(b):
                b.click()
        if not asked and state in ("prejoin", "loading"):
            box = page.get_by_role("textbox", name=NAME_BOX)
            if visible(box) and box.first.input_value() != name:
                box.first.fill(name)
            for label in MUTE_BUTTONS:
                btn = page.get_by_role("button", name=label)
                if visible(btn):
                    btn.first.click()
            join = page.get_by_role("button", name=JOIN_BUTTON)
            if visible(join):
                join.first.click()
                asked, start = True, time.time()
                print(f"Asked to join as '{name}'. Admit it in your Meet window.")
        waited = time.time() - start
        if (not asked and waited > PREJOIN_TIMEOUT) or (asked and waited > ADMIT_TIMEOUT):
            return "timed_out"
        page.wait_for_timeout(1000)


def leave(page):
    try:
        btn = page.get_by_role("button", name=LEAVE_BUTTON)
        if visible(btn):
            btn.first.click()
            page.wait_for_timeout(1500)
    except Exception:
        pass  # window already closed or the browser driver was stopped by Ctrl+C


def join(link: str, name: str = BOT_NAME) -> str:
    """Join the meeting and stay until it ends, the bot is removed, or Ctrl+C. Returns how it finished."""
    from playwright.sync_api import sync_playwright

    url = meet_url(link)
    PROFILE.mkdir(exist_ok=True)
    args = ["--lang=en-US", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={silent_wav(PROFILE / 'silence.wav')}"]
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE, channel="chrome", headless=False,
                                                   locale="en-US", args=args)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            print(f"Opening {url} ...")
            page.goto(url)
            state = enter(page, name)
            if state != "in_call":
                print({"refused": "Meet refused the bot: wrong link, the host denied it, or this meeting blocks guests.",
                       "timed_out": "Gave up: nobody admitted the bot in time (or Meet's page changed).",
                       "ended": "The meeting had already ended."}.get(state, state))
                return state
            print("In the call. Press Ctrl+C to make the bot leave.")
            while state not in ("ended", "refused"):  # Meet hides its controls when idle, so no Leave button != gone
                page.wait_for_timeout(2000)
                state = state_of(page)
            print("The meeting ended or the bot was removed.")
            return state
        except KeyboardInterrupt:
            print("\nLeaving...")
            return "left"
        finally:
            leave(page)
            try:
                ctx.close()
            except Exception:
                pass
