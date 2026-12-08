"""app: the actionmic app. A local page on http://127.0.0.1:8765 (this laptop only), opened as a Chrome app window,
that sends the notetaker bot, schedules it, shows the live transcript, notes and talk time, and answers questions.

The bot runs as its own process (`actionmic.py join ... --stop-file F`), logging to meetings/.bots/<time>.log; the app
reads that log for its state and asks it to leave by creating F. Recording this computer (`record`, for Google Meet,
Zoom, Teams) and transcribing an uploaded file (`transcribe`) run the same way, one job at a time. Stdlib only.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import library
import meetbot
import notes

HERE = Path(__file__).parent
STATIC = {"/": ("app.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
MAX_BODY = 16 * 1024
MAX_UPLOAD = 4 * 1024 ** 3  # a recording: 4 GB covers hours of video
MEDIA = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus", ".flac", ".wma", ".amr", ".mp4", ".m4v", ".mov", ".mkv",
         ".webm", ".avi", ".3gp"}
STOP_GRACE = 20           # seconds the bot gets to leave and save after a stop request, then it's terminated
LATE = 15 * 60            # a scheduled join this overdue (the app was closed) is skipped, not started late
LANG = re.compile(r"[a-z]{2,3}")
STATE_LINE = re.compile(r"\s*\[(loading|waiting_moderator|lobby|in_call|refused|ended)\]\s*(.*)")
LINE = re.compile(r"\[(\d+:\d{2})\]\s*\*\*([^*\n]+?):\*\*\s*(.*)")
WARN = ("[warn]", "[error]", "[notes skipped]", "Gave up", "Traceback")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def check_join(url, name, lang):
    """Clean, validated (room url, name, lang) or ValueError. Everything here ends up on a command line."""
    if not all(isinstance(v, str) for v in (url, name)):
        raise ValueError("url and name must be text")
    room = meetbot.jitsi_url(url, name).split("#")[0]  # also checks the name is 1-50 characters
    return room, name.strip(), check_lang(lang)


def check_lang(lang):
    if not isinstance(lang, str) or (lang and not LANG.fullmatch(lang)):
        raise ValueError("language must be empty (auto) or a 2-3 letter code like en")
    return lang


# --- The bot process (and the other jobs: record this computer, transcribe a file)

def lang_args(lang):
    return ((["--lang", lang] if lang else [])
            + (["--model", "onnx-community/whisper-small"] if lang == "hi" else []))  # base writes Hindi in Urdu script


def join_command(url, name, lang, stop_file):
    return [sys.executable, "-u", "actionmic.py", "join", url, "--name", name, "--stop-file", str(stop_file)] + lang_args(lang)


def local_command(cmd, lang, stop_file, file=None):
    """`record` (this computer's mic + speakers) or `transcribe FILE`. FILE is always a path the app made."""
    return ([sys.executable, "-u", "actionmic.py", cmd] + ([str(file)] if file else [])
            + ["--stop-file", str(stop_file)] + lang_args(lang))


def new_state(**kw):
    return {"status": "idle", "kind": "bot", "url": None, "name": None, "started": None, "transcript": None,
            "message": "", "log": [], "warnings": [], "exit_code": None, **kw}


def apply(st, line):
    """Update a bot state dict from one line of the bot's output."""
    st["log"] = (st["log"] + [line])[-50:]
    m = STATE_LINE.match(line)
    if m:
        st["message"] = m.group(2)
        if st["status"] != "leaving":  # a stop was requested: never go back to in_call
            st["status"] = {"loading": "starting", "refused": "leaving", "ended": "leaving"}.get(m.group(1), m.group(1))
    elif line.startswith("Transcribing to "):
        name = Path(line[16:].strip()).name
        if library.NAME.fullmatch(name):
            st["transcript"] = name
    elif line.startswith("Leaving"):
        st["status"], st["message"] = "leaving", line
    elif line.startswith(WARN):
        st["warnings"] = (st["warnings"] + [line])[-20:]


def finish(st, code):
    st["exit_code"], st["status"] = code, "done" if code == 0 else "failed"


class Busy(Exception):
    pass


class BotManager:
    """One bot at a time (it uses the single .bot-profile/ Chrome profile)."""

    def __init__(self, meetings_dir, command=join_command):
        self.dir, self.command = Path(meetings_dir), command
        self.lock, self.proc, self.stop_file, self.st = threading.Lock(), None, None, new_state()

    def busy(self):
        return self.st["status"] not in ("idle", "done", "failed")

    def state(self):
        with self.lock:
            return json.loads(json.dumps(self.st))

    def live_file(self):
        return self.st["transcript"] if self.busy() else None

    def start(self, url, name, lang=""):
        room, name, lang = check_join(url, name, lang)
        self._spawn(lambda stop: self.command(room, name, lang, stop), url=room, name=name)

    def record(self, lang=""):
        lang = check_lang(lang)
        self._spawn(lambda stop: local_command("record", lang, stop), kind="record", name="This computer")

    def transcribe(self, file, label, lang=""):
        lang = check_lang(lang)
        self._spawn(lambda stop: local_command("transcribe", lang, stop, file), cleanup=file,
                    kind="upload", name=label)

    def _spawn(self, command, cleanup=None, **state):
        with self.lock:
            if self.busy():
                raise Busy("already busy with a notetaker, recording or upload; stop it first")
            logs = self.dir / ".bots"
            logs.mkdir(parents=True, exist_ok=True)
            stamp = f"{datetime.now():%Y-%m-%d_%H%M%S}"
            log, self.stop_file = logs / f"{stamp}.log", logs / f"{stamp}.stop"
            self.stop_file.unlink(missing_ok=True)
            with log.open("wb") as out:
                self.proc = subprocess.Popen(
                    command(self.stop_file), cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},  # names in any language, not the console codepage
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.st = new_state(status="starting", started=time.time(), **state)
            threading.Thread(target=self._read, args=(self.proc, log, cleanup), daemon=True).start()

    def stop(self):
        with self.lock:
            if not self.busy() or self.proc is None:
                return False
            if self.st["status"] == "leaving":  # already on its way out (maybe writing notes): leave it be
                return True
            self.stop_file.touch()
            self.st["status"], self.st["message"] = "leaving", "Leaving: saving the transcript and writing notes."
            timer = threading.Timer(STOP_GRACE, self._kill_if_stuck, args=(self.proc, self.stop_file))
            timer.daemon = True
            timer.start()
            return True

    @staticmethod
    def _kill_if_stuck(proc, stop_file):
        # The bot deletes the stop file when it starts leaving; then it finishes the transcript and notes, which
        # can take minutes. Still there after STOP_GRACE = it never saw it (hung, or still loading): terminate.
        if proc.poll() is None and stop_file.exists():
            proc.terminate()

    def _line(self, line):
        with self.lock:
            apply(self.st, line)

    def _read(self, proc, log, cleanup=None):
        """Follow the log as the bot writes it; whole lines only."""
        buf = b""
        with log.open("rb") as f:
            while True:
                buf += f.readline()
                if buf.endswith(b"\n"):
                    self._line(buf.decode("utf-8", "replace").rstrip())
                    buf = b""
                elif proc.poll() is not None:
                    for line in (buf + f.read()).decode("utf-8", "replace").splitlines():
                        self._line(line.rstrip())
                    break
                else:
                    time.sleep(0.2)
        if cleanup:  # the app's own copy of an uploaded recording: the transcript is what's kept
            try:
                Path(cleanup).unlink(missing_ok=True)
            except OSError:
                pass
        with self.lock:
            finish(self.st, proc.returncode)


# --- Scheduled joins

class Scheduler:
    def __init__(self, path, bots, clock=time.time):
        self.path, self.bots, self.clock, self.lock = Path(path), bots, clock, threading.Lock()
        try:
            self.jobs = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.jobs = []

    def save(self):
        done = [j for j in self.jobs if j["status"] != "pending"]
        self.jobs = [j for j in self.jobs if j["status"] == "pending"] + done[-10:]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, url, name, lang, at):
        room, name, lang = check_join(url, name, lang)
        if at < self.clock() - 60:
            raise ValueError("that time has already passed")
        job = {"id": uuid.uuid4().hex[:12], "url": room, "name": name, "lang": lang, "at": at,
               "status": "pending", "reason": ""}
        with self.lock:
            self.jobs.append(job)
            self.save()
        return job

    def cancel(self, job_id):
        with self.lock:
            n = len(self.jobs)
            self.jobs = [j for j in self.jobs if not (j["id"] == job_id and j["status"] == "pending")]
            self.save()
            return len(self.jobs) < n

    def list(self):
        with self.lock:
            return sorted(self.jobs, key=lambda j: j["at"])

    def tick(self):
        now = self.clock()
        with self.lock:
            for j in [j for j in self.jobs if j["status"] == "pending" and j["at"] <= now]:
                if now - j["at"] > LATE:
                    j["status"], j["reason"] = "skipped", "the app was not running at that time"
                    continue
                try:
                    self.bots.start(j["url"], j["name"], j["lang"])
                    j["status"] = "started"
                except Busy:
                    j["status"], j["reason"] = "skipped", "another notetaker was already running"
                except (ValueError, OSError) as e:
                    j["status"], j["reason"] = "skipped", str(e)
            self.save()

    def run(self):
        while True:
            self.tick()
            time.sleep(5)


# --- Meeting data for the UI

def notes_of(text):
    """Structured notes from the ## Notes markdown notes.render() wrote, or None."""
    top = text.partition("## Transcript")[0]
    if "## Notes" not in top:
        return None
    md = top.partition("## Notes")[2]
    by = re.search(r"^_(.+)_$", md, re.M)
    sections = []
    for m in re.finditer(r"^### (.+?)\s*$(.*?)(?=^#|\Z)", md, re.M | re.S):
        items = [ln.strip()[2:].removeprefix("[ ] ") for ln in m.group(2).splitlines() if ln.strip().startswith("- ")]
        sections.append({"name": m.group(1), "items": [i for i in items if i != "none"]})
    return {"by": by.group(1) if by else "", "sections": sections}


def transcript_of(text):
    head, sep, body = text.partition("## Transcript")
    return [{"t": m.group(1), "speaker": m.group(2).strip(), "text": m.group(3).strip()}
            for m in map(LINE.fullmatch, (body if sep else text).splitlines()) if m]


def talk_time(lines):
    words = {}
    for ln in lines:
        words[ln["speaker"]] = words.get(ln["speaker"], 0) + len(ln["text"].split())
    total = sum(words.values()) or 1
    return [{"speaker": s, "words": w, "share": round(w / total, 3)} for s, w in sorted(words.items(), key=lambda x: -x[1])]


def find(dir, name):
    found = library.NAME.fullmatch(name) and next((m for m in library.load_meetings(dir) if m["file"] == name), None)
    if not found:
        raise ApiError(404, "no such meeting")
    return found


def meeting(srv, name):
    m = find(srv.dir, name)
    lines = transcript_of(m["text"])
    room = re.search(r"^Room: (\S+)$", m["text"], re.M)
    return {"file": m["file"], "date": m["date"], "title": m["title"], "summary": m["summary"],
            "participants": m["participants"], "room": room.group(1) if room else None,
            "notes": notes_of(m["text"]), "transcript": lines, "talk": talk_time(lines),
            "live": srv.bots.live_file() == m["file"]}


def state(srv):
    notes.load_env()
    live = srv.bots.live_file()
    # ponytail: re-reads every meeting file on each 1.5 s poll; cache by mtime if the library gets big.
    ms = [{"file": m["file"], "date": m["date"], "title": m["title"], "summary": m["summary"],
           "participants": m["participants"], "actions": len(m["actions"]), "has_notes": "## Notes" in m["text"],
           "live": m["file"] == live} for m in library.load_meetings(srv.dir)]
    keys = {p: bool(os.environ.get(cfg["key"])) for p, cfg in notes.PROVIDERS.items()}  # never the values
    with srv.lock:
        notes_job = dict(srv.notes_job)
    return {"bot": srv.bots.state(), "schedule": srv.schedule.list(), "keys": keys, "notes_job": notes_job,
            "meetings": ms}


SPEAKER = re.compile(r"[^*\x00-\x1f\x7f]{1,50}")  # a "**Name:**" line can't hold a "*" or a line break


def rename(srv, name, old, new):
    """Rename a speaker in a meeting's transcript lines ("Speaker 2" -> "Asha"). Renaming to a name already there
    merges the two. The notes keep the old name until they're regenerated."""
    m = find(srv.dir, name)
    if not (isinstance(old, str) and isinstance(new, str)):
        raise ApiError(400, "from and to must be text")
    new = new.strip()
    if not SPEAKER.fullmatch(new):
        raise ApiError(400, "a name is 1-50 characters, without * or line breaks")
    if srv.bots.live_file() == name:
        raise ApiError(409, "this meeting is still being written; rename once it's done")
    with srv.lock:
        if srv.notes_job.get("status") == "running" and srv.notes_job.get("file") == name:
            raise ApiError(409, "notes are being written for this meeting; try again in a minute")
        head, sep, body = m["text"].partition("## Transcript")
        body, n = re.subn(rf"^(\[\d+:\d{{2}}\]\s*\*\*){re.escape(old)}(:\*\*)",
                          lambda x: x.group(1) + new + x.group(2), body, flags=re.M)
        if not sep or not n:
            raise ApiError(404, "no one by that name speaks in this meeting")
        path = srv.dir / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(head + sep + body, encoding="utf-8")
        os.replace(tmp, path)  # atomic, like notes.write_notes
    return {"renamed": n}


def start_notes(srv, name):
    find(srv.dir, name)
    if srv.bots.live_file() == name:  # write_notes rewrites the whole file and would lose live transcript lines
        raise ApiError(409, "the notetaker is still writing this meeting; notes are written when it leaves")
    with srv.lock:
        if srv.notes_job.get("status") == "running":
            raise ApiError(409, "notes are already being written for another meeting")
        srv.notes_job = {"file": name, "status": "running", "error": ""}

    def work():
        try:
            notes.write_notes(srv.dir / name)
            result = {"status": "done"}
        except (notes.NotesError, OSError) as e:
            result = {"status": "failed", "error": str(e)}
        with srv.lock:
            srv.notes_job.update(result)

    threading.Thread(target=work, daemon=True).start()


def get(srv, path):
    if path == "/api/state":
        return state(srv)
    m = re.fullmatch(r"/api/meeting/(.+)", path)
    if m:
        return meeting(srv, m.group(1))
    raise ApiError(404, "not found")


def post(srv, path, body):
    if path == "/api/join":
        lang = body.get("lang") or ""
        if body.get("at"):
            try:
                at = datetime.fromisoformat(str(body["at"])).timestamp()  # datetime-local: local time
            except ValueError:
                raise ApiError(400, "join time must look like 2026-12-02T18:30") from None
            return {"scheduled": srv.schedule.add(body.get("url"), body.get("name"), lang, at)}
        srv.bots.start(body.get("url"), body.get("name"), lang)
        return {"started": True}
    if path == "/api/record":
        srv.bots.record(body.get("lang") or "")
        return {"started": True}
    if path == "/api/rename":
        return rename(srv, str(body.get("file")), body.get("from"), body.get("to"))
    if path == "/api/stop":
        if not srv.bots.stop():
            raise ApiError(409, "no notetaker is running")
        return {"stopping": True}
    if path == "/api/schedule/cancel":
        if not srv.schedule.cancel(str(body.get("id"))):
            raise ApiError(404, "no such scheduled join")
        return {"cancelled": True}
    if path == "/api/notes":
        start_notes(srv, str(body.get("file")))
        return {"started": True}
    if path == "/api/ask":
        q = body.get("question")
        if not isinstance(q, str) or not 1 <= len(q.strip()) <= 1000:
            raise ApiError(400, "ask a question of 1-1000 characters")
        try:
            return library.answer(q.strip(), srv.dir)
        except notes.NotesError as e:
            raise ApiError(502, str(e)) from None
    raise ApiError(404, "not found")


class Handler(BaseHTTPRequestHandler):
    def send(self, status, data, ctype):
        self.send_response(status)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def json(self, status, obj):
        self.send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

    def host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")  # blocks DNS rebinding

    def guard(self):
        if not self.host_ok():
            raise ApiError(403, "forbidden")

    def handle_api(self, fn):
        try:
            self.json(200, fn())
        except ApiError as e:
            self.json(e.status, {"error": str(e)})
        except Busy as e:
            self.json(409, {"error": str(e)})
        except ValueError as e:
            self.json(400, {"error": str(e)})

    def do_GET(self):
        path = self.path.partition("?")[0]  # never unquoted: a valid file name has nothing to unquote
        if path in STATIC and self.host_ok():
            fname, ctype = STATIC[path]
            return self.send(200, (HERE / fname).read_bytes(), ctype)
        self.handle_api(lambda: self.guard() or get(self.server, path))

    def upload(self, query):
        """POST /api/upload?name=meeting.mp3&lang=en, body = the file's bytes. Streamed to disk, never into memory."""
        self.close_connection = True  # a refused big body stays unread; never reuse this connection
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        q = urllib.parse.parse_qs(query)
        label = Path(q.get("name", [""])[0]).name.strip()[:100]
        ext = Path(label).suffix.lower()
        bots = self.server.bots
        try:
            self.guard()
            if self.headers.get("X-Actionmic") != "1" or \
                    self.headers.get("Content-Type", "").split(";")[0].strip() != "application/octet-stream":
                raise ApiError(403, "forbidden")
            if n <= 0:
                raise ApiError(400, "that file is empty")
            if n > MAX_UPLOAD:
                raise ApiError(413, "the recording must be under 4 GB")
            if ext not in MEDIA:
                raise ApiError(400, "pick an audio or video file (" + ", ".join(sorted(MEDIA)) + ")")
            lang = check_lang(q.get("lang", [""])[0])
            if bots.busy():  # checked before a long upload; start() checks again
                raise Busy("already busy with a notetaker, recording or upload; stop it first")
        except Exception:
            if 0 < n <= 1 << 20:  # small: read it, or Windows resets the socket and the answer is lost
                self.rfile.read(n)
            raise
        up = self.server.dir / ".uploads"
        up.mkdir(exist_ok=True)
        # Our name, unique even for two uploads in one second; the user's name never reaches a command line.
        dest = up / f"{datetime.now():%Y-%m-%d_%H%M%S}_{uuid.uuid4().hex[:8]}{ext}"
        try:
            with dest.open("wb") as f:
                left = n
                while left:
                    piece = self.rfile.read(min(left, 1 << 20))
                    if not piece:
                        raise ApiError(400, "the upload was cut off")
                    f.write(piece)
                    left -= len(piece)
            bots.transcribe(dest, label, lang)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return {"started": True}

    def do_POST(self):
        path, _, query = self.path.partition("?")
        if path == "/api/upload":
            try:
                return self.handle_api(lambda: self.upload(query))
            except ConnectionError:  # the window closed mid-upload: the file is already removed, nobody to answer
                return

        def run():
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad Content-Length") from None
            if not 0 <= n <= MAX_BODY:
                self.close_connection = True
                raise ApiError(413, "request too large")
            raw = self.rfile.read(n)  # read even when refusing: answering unread leaves Windows to reset the socket
            self.guard()
            # A custom header + JSON type can't be sent cross-site without a CORS preflight, which we never grant.
            if self.headers.get("X-Actionmic") != "1" or \
                    self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise ApiError(403, "forbidden")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                raise ApiError(400, "body must be JSON") from None
            if not isinstance(body, dict):
                raise ApiError(400, "body must be a JSON object")
            return post(self.server, self.path.partition("?")[0], body)
        self.handle_api(run)

    def log_message(self, fmt, *args):  # the UI polls every 1.5 s; keep the console for errors
        pass


def make_server(dir, port=8765, command=join_command, clock=time.time):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)  # loopback only: meetings are private
    srv.dir = Path(dir)
    srv.dir.mkdir(exist_ok=True)
    srv.lock, srv.notes_job = threading.Lock(), {}
    srv.bots = BotManager(srv.dir, command)
    srv.schedule = Scheduler(srv.dir / ".schedule.json", srv.bots, clock)
    return srv


def chrome():
    for base in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        p = Path(os.environ.get(base) or "/nonexistent") / "Google/Chrome/Application/chrome.exe"
        if p.exists():
            return str(p)
    return shutil.which("chrome")


def open_window(url):
    exe = chrome()
    if not exe:
        return webbrowser.open(url)
    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={HERE / '.app-profile'}", "--no-first-run",
                      "--no-default-browser-check"])


def run(dir, port=8765, window=True):
    srv = make_server(dir, port)
    threading.Thread(target=srv.schedule.run, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"actionmic app: {url}  (close this window or press Ctrl+C to quit)")
    if window:
        open_window(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        srv.server_close()
