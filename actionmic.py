"""actionmic: record a meeting from your own laptop (mic + speakers), transcribe locally.

No bot joins the call: it records what your mic hears ("You") and what your speakers play ("Others"),
so it works with Zoom, Google Meet, Teams, or anything else that makes sound. Windows only (WASAPI loopback).

Loopback device discovery adapted from Ecoute (MIT, (c) 2023 SevaSk): https://github.com/SevaSk/ecoute
"""
import argparse
import os
import queue
import re
import subprocess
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
VOICE_MODEL = "Wespeaker/wespeaker-voxceleb-resnet34-LM"  # 26 MB ONNX voice-embedding model, run by onnx-asr
SAME_VOICE = 0.25                  # cosine similarity above which parts are one person. Calibration knob: on a real
                                   # 4-person meeting (AMI ES2004a) 0.5 found 28 people, 0.25 found 5 (76% of speech
                                   # time right); two TTS voices score 0.16-0.23 apart. Raise it if two people merge.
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


def start_transcript(model, lang, room=None, t_start=None):
    """Create meetings/<date>.md and start the Whisper worker. Feed it (t0, speaker, audio); put None to finish.
    t0 is a clock time, or seconds into the recording when t_start=0."""
    OUT_DIR.mkdir(exist_ok=True)
    started = datetime.now()
    path = OUT_DIR / f"{started:%Y-%m-%d_%H%M%S}.md"
    room_line = f"Room: {room}\n\n" if room else ""
    path.write_text(f"# Meeting {started:%Y-%m-%d %H:%M}\n\n{room_line}## Transcript\n\n", encoding="utf-8")
    q = queue.Queue()
    worker = threading.Thread(target=transcribe_worker, args=(model, q, path, started.timestamp() if t_start is None else t_start, lang))
    worker.start()
    return q, path, worker


def stop_requested(stop_file) -> bool:
    """The app asks a job to stop by creating this file (Windows can't send Ctrl+C to a child reliably)."""
    if not stop_file or not Path(stop_file).exists():
        return False
    Path(stop_file).unlink(missing_ok=True)
    print("Leaving: stopped from the app.")
    return True


def decode(file) -> np.ndarray:
    """Any audio or video file -> 16 kHz mono float32, via ffmpeg."""
    src = Path(file).resolve()  # absolute, so a name starting with "-" can't pass as an ffmpeg option
    if not src.is_file():
        raise SystemExit(f"[error] No such file: {file}")
    try:
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", str(RATE),
                            "-f", "s16le", "-"], capture_output=True)
    except FileNotFoundError:
        raise SystemExit("[error] ffmpeg is needed to read recordings: winget install Gyan.FFmpeg, then reopen "
                         "the terminal or app.") from None
    if r.returncode or not r.stdout:
        why = ("it has no audio track" if not r.stdout and (r.returncode == 0 or b"any stream" in r.stderr)
               else (r.stderr.decode(errors="replace").strip().splitlines() or ["unknown"])[-1])
        raise SystemExit(f"[error] Could not read the audio in this file: {why[-200:]}")
    # ponytail: whole file in memory (~230 MB per hour). Stream ffmpeg's output in pieces if 3 h+ files matter.
    return np.frombuffer(r.stdout, np.int16).astype(np.float32) / 32768


def split(audio: np.ndarray):
    """Cut a whole recording into (start seconds, chunk) the way Source cuts live audio: at a pause once past
    MIN_CHUNK, always at MAX_CHUNK. Chunks with under MIN_SPEECH of voice are dropped."""
    f = RATE // 10  # 0.1 s frames
    n = len(audio) // f
    frames = audio[:n * f].reshape(n, f)  # a view: einsum squares and sums without copying hours of audio
    level = np.sqrt(np.einsum("ij,ij->i", frames, frames) / f) * 32768
    # A recording is often far quieter than a live mic (AMI: 300 kept only 69% of the speech, this 91%), so voice is
    # what's loud for this file: well above its noise floor, or a fifth of its loud level, within [50, SILENCE_RMS].
    quiet = np.clip(max(3 * np.percentile(level, 10), 0.2 * np.percentile(level, 90)), 50, SILENCE_RMS) if n else 0
    loud = level >= quiet
    cuts, start, quiet = [], 0, 0
    for i in range(n):
        quiet = 0 if loud[i] else quiet + 1
        dur = (i + 1 - start) / 10
        if dur >= MAX_CHUNK or (dur >= MIN_CHUNK and quiet >= PAUSE * 10):
            cuts.append((start, i + 1))
            start = i + 1
    cuts.append((start, None))  # the rest, including any part-frame at the end
    out = []
    for s, e in cuts:
        if loud[s:e].sum() / 10 >= MIN_SPEECH:
            s += int(np.argmax(loud[s:e]))  # start at the first voice: right timestamp, no lead-in silence for Whisper
            out.append((s / 10, audio[s * f:e * f if e else None]))
    return out


def cluster(embs, threshold=SAME_VOICE, weights=None) -> list[int]:
    """Average-linkage clustering of voice embeddings on cosine similarity. Returns a speaker number (1, 2, ...)
    per row: 1 has the most weight (e.g. seconds of speech), ties in order of first appearance."""
    if len(embs) == 0:
        return []
    e = np.asarray(embs, np.float64)
    e = e / np.maximum(np.linalg.norm(e, axis=1, keepdims=True), 1e-9)
    sim, size, group = e @ e.T, np.ones(len(e)), np.arange(len(e))
    np.fill_diagonal(sim, -np.inf)
    while len(e) > 1:
        i, j = np.unravel_index(np.argmax(sim), sim.shape)
        if sim[i, j] < threshold:
            break
        # merge cluster j into i; the new row is the size-weighted mean (= average linkage)
        sim[i] = (sim[i] * size[i] + sim[j] * size[j]) / (size[i] + size[j])
        sim[:, i], sim[i, i] = sim[i], -np.inf
        sim[j], sim[:, j] = -np.inf, -np.inf
        size[i] += size[j]
        group[group == j] = i
    w = np.ones(len(e)) if weights is None else np.asarray(weights, np.float64)
    first = {}
    for g in group:
        first.setdefault(g, len(first))
    total = {g: w[group == g].sum() for g in first}
    rank = {g: n for n, g in enumerate(sorted(first, key=lambda g: (-total[g], first[g])), 1)}
    return [rank[g] for g in group]


def voices(chunks) -> list[str]:
    """ "Speaker 1", "Speaker 2", ... per chunk, by who it sounds like. One voice embedding per chunk.
    ponytail: a chunk where two people talk goes to one of them (chunks are cut at pauses, so turns usually split);
    onnx-asr's pyannote segmentation model could cut at speaker changes if that matters."""
    from onnx_asr.loader import Manager  # not exported by onnx-asr 0.12 yet; same signed onnxruntime as Whisper

    print("Telling voices apart (first run downloads a 26 MB voice model)...")
    se = Manager().create_se(VOICE_MODEL)
    # Numbered by speech time: Speaker 1 talks most, and a stray scrap of noise ends up last, not first.
    ids = cluster(np.stack([se.embedding(a) for _, a in chunks]), weights=[len(a) for _, a in chunks])
    return [f"Speaker {n}" for n in ids]


def transcribe_file(file, model_name, lang, stop_file=None):
    """Transcribe a recording (any format ffmpeg reads). It's one mixed track, so voices are told apart by sound:
    lines say "Speaker 1", "Speaker 2"...; the app renames them to real names."""
    audio = decode(file)  # before loading the model: a bad file fails fast
    chunks = split(audio)
    if not chunks:  # don't load Whisper or save an empty meeting
        raise SystemExit(f"[error] No speech found in this recording ({len(audio) / RATE / 60:.1f} min): it's silent "
                         "or too quiet.")
    print(f"  [in_call] {len(audio) / RATE / 60:.1f} min of audio, {len(chunks)} parts with speech.")
    try:
        who = voices(chunks)
        print(f"Found {len(set(who))} voice(s).")
    except Exception as e:  # offline or a failed download: still transcribe, just without telling voices apart
        print(f"[warn] Could not tell voices apart, every line is 'Speaker': {e}")
        who = ["Speaker"] * len(chunks)
    q, path, worker = start_transcript(load_asr(model_name), lang, t_start=0)
    print(f"Transcribing to {path}")
    try:
        for (t0, a), name in zip(chunks, who):
            if stop_requested(stop_file):
                break
            q.put((t0, name, a))
            while q.qsize() > 1:  # feed as Whisper goes, so a stop takes effect within one part
                time.sleep(0.1)
        else:  # tells the app we're past stopping: a Stop now would kill us mid-notes
            print("Leaving: transcribed, finishing the last part and writing notes.")
    finally:
        q.put(None)
        worker.join()
    print(f"Transcript saved: {path}")
    return path


def record(model_name, lang, stop_file=None):
    import pyaudiowpatch as pyaudio

    q, path, worker = start_transcript(load_asr(model_name), lang)
    print(f"Transcribing to {path}")
    try:
        with pyaudio.PyAudio() as p:
            sources = [Source(n, d) for n, d in find_devices(p, pyaudio).items()]
            streams = [p.open(format=pyaudio.paInt16, channels=s.channels, rate=s.rate, input=True,
                              input_device_index=s.dev["index"], frames_per_buffer=int(s.rate * 0.1),
                              stream_callback=s.callback) for s in sources]
            for s in sources:
                print(f"  {s.name:6} <- {s.dev['name']}")
            print("  [in_call] Recording this computer: your mic is You, your speakers are Others. Ctrl+C stops.\n")
            t_rec, checked = time.time(), False
            try:
                while True:
                    time.sleep(0.1)
                    if stop_requested(stop_file):
                        break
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
    ap.add_argument("command", nargs="?", default="record", choices=["record", "notes", "join", "transcribe", "serve", "ask", "app"],
                    help="record: record mic+speakers (any call app: Google Meet, Zoom, Teams), then write notes "
                         "(default). transcribe: transcribe a recording file, then write notes. "
                         "notes: (re)write notes for a file. "
                         "join: send the notetaker bot into a Jitsi room (meet.jit.si). "
                         "serve: browse meetings at http://127.0.0.1:8765. ask: ask a question about past meetings. "
                         "app: the actionmic app window (send the bot, live transcript, notes, ask)")
    ap.add_argument("file", nargs="?", help="for 'notes': meeting file (default: newest in meetings/). "
                                            "for 'join': the room link, e.g. https://meet.jit.si/OurFridayCall. "
                                            "for 'transcribe': the recording (mp3, m4a, wav, mp4, ...). "
                                            "for 'ask': the question, in quotes")
    ap.add_argument("--name", default="Actionmic Notetaker", help="for 'join': the bot's name in the call")
    ap.add_argument("--model", default="whisper-base",
                    help="onnx-asr model name (default whisper-base; nemo-parakeet-tdt-0.6b-v3 = better European langs)")
    ap.add_argument("--lang", default=None, help="language code, e.g. en or hi (default: auto-detect)")
    ap.add_argument("--stop-file", help="for 'join', 'record', 'transcribe': stop (like Ctrl+C) when this file appears")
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
            raise SystemExit("Usage: python actionmic.py join https://meet.jit.si/YourRoomName")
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
        if args.command == "transcribe":
            if not args.file:
                raise SystemExit("Usage: python actionmic.py transcribe path\\to\\meeting.mp3")
            path = transcribe_file(args.file, args.model, args.lang, args.stop_file)
        else:
            path = record(args.model, args.lang, args.stop_file)
        try:
            notes.write_notes(path)
        except notes.NotesError as e:  # the transcript is already saved; notes can be rerun later
            print(f"[notes skipped] {e}")
