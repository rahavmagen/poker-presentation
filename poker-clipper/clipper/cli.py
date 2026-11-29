"""poker-clipper: find interesting hands in a poker broadcast and cut highlight clips.

Steps (each is a subcommand, `run` does them all):
  download  -> fetch the YouTube video with yt-dlp
  frame     -> save a still (with the profile's ROIs drawn) to calibrate a profile
  scan      -> OCR pot/stack regions every N seconds  -> timeline.jsonl
  hands     -> split timeline into hands and score them -> hands.json
  clip      -> cut the top hands into 2-3 minute MP4 clips
"""
from __future__ import annotations

import argparse
import json
import os
import sys

# One thread per tesseract call; we parallelise across processes instead.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")
from multiprocessing import Pool
from pathlib import Path

import cv2
import yaml

from . import hands as H
from . import ocr, video

DEFAULTS = {
    "big_blind": None,
    "sample_every": 2.0,
    "overlay_check": None,
    "rois": {"pot": None, "stacks": {}},
    "segment": {"gap_s": 8.0, "reset_ratio": 0.35, "min_hand_s": 10.0},
    "scoring": {"pot": 1.0, "all_in": 40.0, "elimination": 60.0, "swing": 0.5},
    "clips": {"top": 10, "min_len": 120, "max_len": 180, "pre_pad": 25,
              "post_pad": 12, "min_score": 0},
}


def load_profile(path: str | None) -> dict:
    prof = json.loads(json.dumps(DEFAULTS))
    if path:
        user = yaml.safe_load(Path(path).read_text()) or {}
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(prof.get(k), dict):
                prof[k].update(v)
            else:
                prof[k] = v
    return prof


# ---------------------------------------------------------------- frame / calibrate
def cmd_frame(a):
    prof = load_profile(a.profile)
    raw = video.grab_frame(Path(a.video), a.at)
    img = raw.copy()
    hgt, wid = img.shape[:2]

    def box(roi, label, color):
        x, y, w, h = roi
        p0 = (int(x * wid), int(y * hgt))
        p1 = (int((x + w) * wid), int((y + h) * hgt))
        cv2.rectangle(img, p0, p1, color, 2)
        cv2.putText(img, label, (p0[0], max(p0[1] - 5, 12)), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, color, 1, cv2.LINE_AA)
        if label != "overlay":
            print(f"{label:>12}: {ocr.read_amount(raw, roi)}")

    if a.profile:
        r = prof["rois"]
        if r.get("pot"):
            box(r["pot"], "pot", (0, 255, 255))
        for name, roi in (r.get("stacks") or {}).items():
            box(roi, name, (0, 255, 0))
        if prof.get("overlay_check"):
            box(prof["overlay_check"], "overlay", (255, 0, 255))
    cv2.imwrite(a.out, img)
    print(f"saved {a.out} ({wid}x{hgt}) — ROIs are [x, y, w, h] as fractions of this size")


# ---------------------------------------------------------------- scan
def _scan_chunk(args):
    path, prof, start, end = args
    rows = []
    r = prof["rois"]
    for t, f in video.iter_frames(Path(path), prof["sample_every"], start, end):
        row = {"t": round(t, 2), "pot": None, "stacks": {}}
        if prof.get("overlay_check") and not ocr.region_present(f, prof["overlay_check"]):
            rows.append(row)
            continue
        if r.get("pot"):
            row["pot"] = ocr.read_amount(f, r["pot"])
        if row["pot"] is not None or not r.get("pot"):
            for name, roi in (r.get("stacks") or {}).items():
                row["stacks"][name] = ocr.read_amount(f, roi)
        rows.append(row)
    return rows


def scan(path: str, prof: dict, out: Path, workers: int, start=0.0, end=None) -> list[dict]:
    _, _, dur = video.probe(Path(path))
    end = min(end or dur, dur)
    step = prof["sample_every"]
    n = max(1, workers)
    span = max(step, -(-((end - start) / n) // step) * step)  # ceil to the sample grid
    chunks, s = [], start
    while s < end:
        chunks.append((path, prof, s, min(s + span, end)))
        s += span
    print(f"scanning {end - start:.0f}s every {step}s in {len(chunks)} chunk(s)…", file=sys.stderr)
    with Pool(n) as pool:
        parts = pool.map(_scan_chunk, chunks)
    rows = sorted((r for p in parts for r in p), key=lambda r: r["t"])
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))
    print(f"wrote {out} ({len(rows)} samples, "
          f"{sum(r['pot'] is not None for r in rows)} with a readable pot)", file=sys.stderr)
    return rows


def cmd_scan(a):
    scan(a.video, load_profile(a.profile), Path(a.out), a.workers, a.start, a.end)


# ---------------------------------------------------------------- hands
def find_hands(rows: list[dict], prof: dict, out: Path) -> list[H.Hand]:
    hs = H.segment(rows, **prof["segment"])
    H.score(hs, prof.get("big_blind"), prof["scoring"])
    out.write_text(json.dumps([h.to_dict() for h in hs], indent=1))
    print(f"found {len(hs)} hands -> {out}", file=sys.stderr)
    for h in sorted(hs, key=lambda x: x.score, reverse=True)[:15]:
        print(f"  {_ts(h.start)}–{_ts(h.end)}  score {h.score:7.1f}  "
              f"{'; '.join(h.reasons)}", file=sys.stderr)
    return hs


def cmd_hands(a):
    rows = [json.loads(l) for l in Path(a.timeline).read_text().splitlines() if l.strip()]
    find_hands(rows, load_profile(a.profile), Path(a.out))


# ---------------------------------------------------------------- clip
def make_clips(path: str, hs: list[H.Hand], prof: dict, out_dir: Path, do_concat: bool):
    _, _, dur = video.probe(Path(path))
    c = prof["clips"]
    wins = H.clip_windows(hs, dur, c["top"], c["min_len"], c["max_len"], c["pre_pad"],
                          c["post_pad"], c["min_score"])
    out_dir.mkdir(parents=True, exist_ok=True)
    made, summary = [], []
    for i, (h, s, e) in enumerate(wins, 1):
        name = out_dir / f"hand_{i:02d}_{_ts(s).replace(':', '-')}_score{int(h.score)}.mp4"
        print(f"cutting {name.name}  [{_ts(s)}–{_ts(e)}, {e - s:.0f}s]", file=sys.stderr)
        video.cut(Path(path), s, e, name)
        made.append(name)
        summary.append({"file": name.name, "clip_start": round(s, 1), "clip_end": round(e, 1),
                        **h.to_dict()})
    (out_dir / "clips.json").write_text(json.dumps(summary, indent=1))
    if do_concat and made:
        video.concat(made, out_dir / "highlights.mp4")
        print(f"wrote {out_dir / 'highlights.mp4'}", file=sys.stderr)
    return made


def cmd_clip(a):
    prof = load_profile(a.profile)
    raw = json.loads(Path(a.hands).read_text())
    hs = []
    for d in raw:
        d.pop("duration", None)
        hs.append(H.Hand(**d))
    make_clips(a.video, hs, prof, Path(a.out_dir), a.concat)


# ---------------------------------------------------------------- run / download
def cmd_download(a):
    print(video.download(a.url, Path(a.out_dir), a.max_height))


def cmd_run(a):
    prof = load_profile(a.profile)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    src = a.source
    if src.startswith("http"):
        src = str(video.download(src, out / "source", a.max_height))
    rows = scan(src, prof, out / "timeline.jsonl", a.workers, a.start, a.end)
    hs = find_hands(rows, prof, out / "hands.json")
    make_clips(src, hs, prof, out / "clips", a.concat)


def _ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def main(argv=None):
    p = argparse.ArgumentParser(prog="poker-clipper", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    cpu = os.cpu_count() or 2

    s = sub.add_parser("download"); s.add_argument("url")
    s.add_argument("--out-dir", default="work/source"); s.add_argument("--max-height", type=int, default=720)
    s.set_defaults(fn=cmd_download)

    s = sub.add_parser("frame"); s.add_argument("video"); s.add_argument("--at", type=float, default=60)
    s.add_argument("--profile"); s.add_argument("--out", default="frame.png"); s.set_defaults(fn=cmd_frame)

    s = sub.add_parser("scan"); s.add_argument("video"); s.add_argument("--profile", required=True)
    s.add_argument("--out", default="timeline.jsonl"); s.add_argument("--workers", type=int, default=cpu)
    s.add_argument("--start", type=float, default=0.0); s.add_argument("--end", type=float)
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("hands"); s.add_argument("timeline"); s.add_argument("--profile")
    s.add_argument("--out", default="hands.json"); s.set_defaults(fn=cmd_hands)

    s = sub.add_parser("clip"); s.add_argument("video"); s.add_argument("hands")
    s.add_argument("--profile"); s.add_argument("--out-dir", default="clips")
    s.add_argument("--concat", action="store_true"); s.set_defaults(fn=cmd_clip)

    s = sub.add_parser("run", help="download (if URL) + scan + hands + clip")
    s.add_argument("source", help="YouTube URL or local video file")
    s.add_argument("--profile", required=True); s.add_argument("--out-dir", default="work")
    s.add_argument("--workers", type=int, default=cpu); s.add_argument("--max-height", type=int, default=720)
    s.add_argument("--start", type=float, default=0.0); s.add_argument("--end", type=float)
    s.add_argument("--concat", action="store_true"); s.set_defaults(fn=cmd_run)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
