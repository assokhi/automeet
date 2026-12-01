"""Run: python test_automeet.py  (no audio hardware needed)"""
import queue

import numpy as np

import automeet as am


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


if __name__ == "__main__":
    for t in (test_resample, test_cut, test_clean):
        t()
        print("ok", t.__name__)
