# poker-clipper

Reads a poker broadcast (YouTube URL or local file), OCRs the on-screen pot and
chip stacks, splits the stream into hands, scores them, and cuts the most
interesting hands into 2–3 minute clips (plus an optional `highlights.mp4`).

## Install (local machine)

```bash
# system tools
#   macOS:   brew install ffmpeg tesseract
#   Ubuntu:  sudo apt install ffmpeg tesseract-ocr
#   Windows: winget install ffmpeg UB-Mannheim.TesseractOCR
pip install -r requirements.txt
```

## Workflow

```bash
# 1. download
python -m clipper download "https://www.youtube.com/watch?v=MT8TFuD4PCY" --out-dir work/source

# 2. calibrate: grab a frame in the middle of a hand, look at it, write the ROIs
python -m clipper frame work/source/MT8TFuD4PCY.mp4 --at 3600 --out frame.png
cp profiles/template.yaml profiles/mybroadcast.yaml   # edit the [x, y, w, h] boxes
python -m clipper frame work/source/MT8TFuD4PCY.mp4 --at 3600 --profile profiles/mybroadcast.yaml --out check.png
#    -> check.png has the boxes drawn and the console prints what OCR read in each

# 3. try a 20-minute slice first, then the whole video
python -m clipper run work/source/MT8TFuD4PCY.mp4 --profile profiles/mybroadcast.yaml --start 3000 --end 4200 --out-dir work/test
python -m clipper run work/source/MT8TFuD4PCY.mp4 --profile profiles/mybroadcast.yaml --out-dir work/full --concat
```

Output in `--out-dir`:

| file | what |
|---|---|
| `timeline.jsonl` | one OCR sample per `sample_every` seconds: pot + each stack |
| `hands.json` | every detected hand with start/end, max pot, all-in, eliminations, score |
| `clips/hand_NN_*.mp4` | the top hands, 2–3 min each |
| `clips/clips.json` | which hand each clip contains and why it scored |
| `clips/highlights.mp4` | all clips joined (with `--concat`) |

Steps can also be run separately (`scan`, `hands`, `clip`), e.g. re-score with
different weights without re-running OCR:
`python -m clipper hands work/full/timeline.jsonl --profile p.yaml --out h.json && python -m clipper clip video.mp4 h.json --profile p.yaml`.

## How a hand is detected

* A hand = a stretch where the pot graphic is readable.
* A new hand starts when the pot disappears for `gap_s` seconds, or drops below
  `reset_ratio` × the current hand's biggest pot.
* **All-in**: a stack reads ~0, or a stack that was readable becomes unreadable
  (usually replaced by "ALL IN") for ≥3 samples while the pot is on screen.
* **Elimination**: a stack ends the hand at ~0.

Score = `pot` × pot-in-big-blinds + `all_in` + `elimination` × players +
`swing` × biggest stack change in BB. Set `big_blind` in the profile for the
current level; without it pots are compared to the session's median pot.

## Test without YouTube

```bash
python tests/make_synthetic.py synthetic.mp4
python -m clipper run synthetic.mp4 --profile tests/synthetic.yaml --out-dir work/synth --concat
```
