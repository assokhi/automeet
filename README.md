# automeet

Records a meeting from your own laptop and transcribes it offline.
No bot joins the call: it records your **mic** (`You`) and whatever your **speakers play** (`Others`),
so it works with Zoom, Google Meet, Teams, or anything else. Windows 10/11 only.

```
mic + speakers  ->  cut into phrases at pauses  ->  Whisper (offline, onnxruntime)  ->  meetings/<date>.md
```

## Setup (once)

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

The first run downloads the speech model (~150 MB for `whisper-base`).

## Use

```
.venv\Scripts\python automeet.py              # start, join your meeting, Ctrl+C when it ends
.venv\Scripts\python automeet.py --lang en    # fix the language (better than auto-detect)
```

Each line is saved to `meetings/<date>.md` as soon as it's transcribed, so a crash loses at most one phrase.
Wear headphones: on laptop speakers your mic also hears the other people, so their lines show up twice.

## Test

```
.venv\Scripts\python test_automeet.py
```

## Limits

- Speakers are only `You` vs `Others`, not individual names.
- `SILENCE_RMS` in `automeet.py` is the calibration knob: raise it if a noisy mic never pauses.
- Uses onnxruntime instead of faster-whisper because Windows Smart App Control blocks
  faster-whisper's unsigned `ctranslate2.dll`.
- Tell people in the meeting that you're recording it.

## Roadmap

- **v2:** AI summary (summary, decisions, action items) of each transcript via the Groq API.

## Credits

Loopback-device discovery adapted from [Ecoute](https://github.com/SevaSk/ecoute) (MIT, © 2023 SevaSk).
Speech recognition via [onnx-asr](https://pypi.org/project/onnx-asr/).
