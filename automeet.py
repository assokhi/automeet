"""automeet: record a meeting from your own laptop (mic + speakers), transcribe locally.

No bot joins the call: it records what your mic hears ("You") and what your speakers play ("Others"),
so it works with Zoom, Google Meet, Teams, or anything else that makes sound. Windows only (WASAPI loopback).

Loopback device discovery adapted from Ecoute (MIT, (c) 2023 SevaSk): https://github.com/SevaSk/ecoute
"""
import argparse
import os
import queue
import re
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # harmless Windows cache warning on first download

RATE = 16000                       # whisper expects 16 kHz mono float32
SILENCE_RMS = 300                  # int16 RMS below this counts as quiet. Calibration knob: raise for a noisy mic.
MIN_CHUNK, MAX_CHUNK = 4.0, 15.0   # seconds: cut on a pause once past MIN, always cut at MAX
PAUSE = 0.6                        # seconds of quiet that count as a pause
MIN_SPEECH = 0.3                   # seconds above SILENCE_RMS a chunk needs before Whisper sees it (noise spikes don't count)
MAX_CHARS_PER_SEC = 25             # people say ~15 chars/s; much more means Whisper is looping
OUT_DIR = Path(__file__).parent / "meetings"
# Whisper's stock hallucinations on silence/noise (learned from video subtitles). Only dropped when the whole
# line is short, so a real sentence that happens to contain one survives.
HALLUCINATIONS = ("thanks for watching", "thank you for watching", "subtitles by", "please subscribe",
                  "like and subscribe", "izlediğiniz için teşekkürler", "ご視聴ありがとうございました",
                  "продолжение следует", "sous-titres", "untertitel")


def to_mono16k(raw: bytes, channels: int, rate: int) -> np.ndarray:
    a = np.frombuffer(raw, np.int16).astype(np.float32).reshape(-1, channels).mean(axis=1) / 32768
    if rate == RATE or len(a) == 0:
        return a
    n = int(len(a) * RATE / rate)
    # ponytail: linear resample, no anti-alias filter. Fine for speech; swap in soxr if accuracy suffers.
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)


def rms(raw: bytes) -> float:
    a = np.frombuffer(raw, np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if len(a) else 0.0


def clean(text: str) -> str:
    """Drop whisper's non-speech tags like [BLANK_AUDIO] or (music)."""
    return re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]|\([^)]*\)", "", text)).strip()


def plausible(text: str, seconds: float) -> bool:
    """False for Whisper hallucinations: stock outro phrases, repetition loops, more words than the audio allows."""
    t = text.casefold().replace("̇", "").strip(" .!?¡¿")  # Turkish "İ" casefolds to "i" + a combining dot
    if not t:
        return False
    if len(t) < 60 and any(p in t for p in HALLUCINATIONS):
        return False
    raw = text.encode()
    if len(raw) > 40 and len(raw) / len(zlib.compress(raw)) > 2.4:  # Whisper's own loop check: repeats compress well
        return False
    return len(text) <= MAX_CHARS_PER_SEC * max(seconds, 1.0)


class Source:
    """Buffers audio from one device and cuts it into phrase-sized chunks."""

    def __init__(self, name, dev):
        self.name, self.dev = name, dev
        self.channels, self.rate = dev["maxInputChannels"], int(dev["defaultSampleRate"])
        self.lock = threading.Lock()
        self.blocks, self.t0, self.t_loud, self.loud = [], None, 0.0, 0.0  # loud = seconds above SILENCE_RMS
        self.peak = 0  # loudest sample ever seen: stays ~0 if the device is muted

    def callback(self, data, frames, _time_info, _status):
        now = time.time()
        with self.lock:
            if self.t0 is None:
                self.t0 = now - frames / self.rate
            self.blocks.append(data)
            self.peak = max(self.peak, int(np.abs(np.frombuffer(data, np.int16).astype(np.int32)).max(initial=0)))
            if rms(data) >= SILENCE_RMS:
                self.t_loud = now
                self.loud += frames / self.rate
        return None, 0  # 0 == paContinue

    def cut(self, out: queue.Queue, force=False):
        now = time.time()
        with self.lock:
            if not self.blocks:
                return
            dur = sum(len(b) for b in self.blocks) / (2 * self.channels * self.rate)
            quiet = now - self.t_loud
            # Loopback delivers no blocks while nothing plays, so "quiet for 2s" also cuts short phrases.
            if not (force or dur >= MAX_CHUNK or (quiet >= PAUSE and dur >= MIN_CHUNK) or quiet >= 2.0):
                return
            raw, t0, loud = b"".join(self.blocks), self.t0, self.loud
            self.blocks, self.t0, self.loud = [], None, 0.0
        if loud >= MIN_SPEECH:  # silence or a lone noise spike: Whisper would only hallucinate on it
            out.put((t0, self.name, to_mono16k(raw, self.channels, self.rate)))


def find_devices(p, pyaudio):
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if not speakers["isLoopbackDevice"]:
        speakers = next((d for d in p.get_loopback_device_info_generator() if speakers["name"] in d["name"]), None)
    devices = {}
    if wasapi["defaultInputDevice"] >= 0:
        devices["You"] = p.get_device_info_by_index(wasapi["defaultInputDevice"])
    else:
        print("[warn] No microphone found; recording speakers only.")
    if speakers:
        devices["Others"] = speakers
    else:
        print("[warn] No loopback device for your speakers; recording mic only.")
    if not devices:
        raise SystemExit("No audio devices to record from.")
    return devices


def transcribe_worker(model, q, path, t_start, lang):
    with path.open("a", encoding="utf-8") as f:
        while (item := q.get()) is not None:
            t0, who, audio = item
            try:
                text = clean(model.recognize(audio, sample_rate=RATE, **({"language": lang} if lang else {})))
            except Exception as e:  # never let one bad chunk kill the meeting
                print(f"[error] transcription failed for a {who} chunk: {e}")
                continue
            if plausible(text, len(audio) / RATE):
                secs = int(max(0, t0 - t_start))
                line = f"[{secs // 60:02d}:{secs % 60:02d}] **{who}:** {text}"
                f.write(line + "\n\n")
                f.flush()  # written as we go: a crash loses at most one chunk
                try:
                    print(line)
                except UnicodeEncodeError:  # console codepage can't show it (e.g. Hindi): it's saved anyway
                    print(line.encode("ascii", "replace").decode())


def load_asr(model_name):
    import onnx_asr  # runs on onnxruntime (Microsoft-signed), so Windows Smart App Control allows it

    print(f"Loading speech model '{model_name}' (first run downloads it)...")
    return onnx_asr.load_model(model_name)


def start_transcript(model, lang, room=None):
    """Create meetings/<date>.md and start the Whisper worker. Feed it (t0, speaker, audio); put None to finish."""
    OUT_DIR.mkdir(exist_ok=True)
    started = datetime.now()
    path = OUT_DIR / f"{started:%Y-%m-%d_%H%M%S}.md"
    room_line = f"Room: {room}\n\n" if room else ""
    path.write_text(f"# Meeting {started:%Y-%m-%d %H:%M}\n\n{room_line}## Transcript\n\n", encoding="utf-8")
    q = queue.Queue()
    worker = threading.Thread(target=transcribe_worker, args=(model, q, path, started.timestamp(), lang))
    worker.start()
    return q, path, worker


def record(model_name, lang):
    import pyaudiowpatch as pyaudio

    q, path, worker = start_transcript(load_asr(model_name), lang)
    try:
        with pyaudio.PyAudio() as p:
            sources = [Source(n, d) for n, d in find_devices(p, pyaudio).items()]
            streams = [p.open(format=pyaudio.paInt16, channels=s.channels, rate=s.rate, input=True,
                              input_device_index=s.dev["index"], frames_per_buffer=int(s.rate * 0.1),
                              stream_callback=s.callback) for s in sources]
            for s in sources:
                print(f"  {s.name:6} <- {s.dev['name']}")
            print("Recording. Press Ctrl+C to stop.\n")
            t_rec, checked = time.time(), False
            try:
                while True:
                    time.sleep(0.1)
                    for s in sources:
                        s.cut(q)
                    if not checked and time.time() - t_rec > 10:
                        checked = True  # loopback is legitimately silent when nothing plays, so only check the mic
                        if any(s.name == "You" and s.peak <= 2 for s in sources):
                            print("[warn] Your mic is sending pure silence. Check the mic-mute key/LED on your "
                                  "laptop, or Settings > System > Sound > Input.")
            except KeyboardInterrupt:
                print("\nStopping, finishing the last chunks...")
            for st in streams:
                st.stop_stream()
                st.close()
            for s in sources:
                s.cut(q, force=True)
    finally:  # always release the worker, even if a device fails to open, so we never hang
        q.put(None)
        worker.join()
    print(f"Transcript saved: {path}")
    return path


def cli():
    ap = argparse.ArgumentParser(description="Record, transcribe and take AI notes of a meeting on this laptop.")
    ap.add_argument("command", nargs="?", default="record", choices=["record", "notes", "join", "serve", "ask", "app"],
                    help="record: record mic+speakers, then write notes (default). notes: (re)write notes for a file. "
                         "join: send the notetaker bot into a Jitsi room (meet.jit.si). "
                         "serve: browse meetings at http://127.0.0.1:8765. ask: ask a question about past meetings. "
                         "app: the automeet app window (send the bot, live transcript, notes, ask)")
    ap.add_argument("file", nargs="?", help="for 'notes': meeting file (default: newest in meetings/). "
                                            "for 'join': the room link, e.g. https://meet.jit.si/OurFridayCall. "
                                            "for 'ask': the question, in quotes")
    ap.add_argument("--name", default="Automeet Notetaker", help="for 'join': the bot's name in the call")
    ap.add_argument("--model", default="whisper-base",
                    help="onnx-asr model name (default whisper-base; nemo-parakeet-tdt-0.6b-v3 = better European langs)")
    ap.add_argument("--lang", default=None, help="language code, e.g. en or hi (default: auto-detect)")
    ap.add_argument("--stop-file", help="for 'join': leave the call (like Ctrl+C) when this file appears")
    ap.add_argument("--no-window", action="store_true", help="for 'app': only start the server, open no window")
    return ap


if __name__ == "__main__":
    args = cli().parse_args()

    if args.command == "app":
        import app
        try:
            app.run(OUT_DIR, window=not args.no_window)
        except OSError as e:  # port 8765 already in use: the app is probably open already
            raise SystemExit(f"[error] {e}")
        raise SystemExit(0)

    if args.command in ("serve", "ask"):
        import library
        try:
            library.serve(OUT_DIR) if args.command == "serve" else library.ask(args.file, OUT_DIR)
        except (library.notes.NotesError, OSError) as e:  # OSError: port 8765 already in use
            raise SystemExit(f"[error] {e}")
        raise SystemExit(0)

    if args.command == "join":
        import meetbot
        if not args.file:
            raise SystemExit("Usage: python automeet.py join https://meet.jit.si/YourRoomName")
        try:
            state, path = meetbot.join(args.file, args.name, args.model, args.lang, args.stop_file)
        except ValueError as e:
            raise SystemExit(f"[error] {e}")
        if not path:  # never got into the call: no transcript to take notes of
            raise SystemExit(1)

    import notes
    if args.command == "join":
        try:
            notes.write_notes(path)
        except notes.NotesError as e:  # the transcript is already saved; notes can be rerun later
            print(f"[notes skipped] {e}")
        raise SystemExit(0 if state in ("left", "ended") else 1)
    if args.command == "notes":
        path = args.file or max(OUT_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, default=None)
        if not path:
            raise SystemExit("No meeting files in meetings/.")
        try:
            notes.write_notes(path)
        except notes.NotesError as e:
            raise SystemExit(f"[error] {e}")
    else:
        path = record(args.model, args.lang)
        try:
            notes.write_notes(path)
        except notes.NotesError as e:  # the transcript is already saved; notes can be rerun later
            print(f"[notes skipped] {e}")
