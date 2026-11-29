"""Video I/O: download, probe, stream sampled frames, cut clips (ffmpeg / yt-dlp)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Iterator, Tuple

import numpy as np


def download(url: str, out_dir: Path, max_height: int = 720) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    tmpl = str(out_dir / "%(id)s.%(ext)s")
    cmd = [
        "yt-dlp", "-f", f"bv*[height<={max_height}]+ba/b[height<={max_height}]",
        "--merge-output-format", "mp4", "-o", tmpl, "--print", "after_move:filepath", url,
    ]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return Path(out.strip().splitlines()[-1])


def probe(path: Path) -> Tuple[int, int, float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    info = json.loads(out)
    s = info["streams"][0]
    return int(s["width"]), int(s["height"]), float(info["format"]["duration"])


def iter_frames(path: Path, every: float, start: float = 0.0,
                end: float | None = None) -> Iterator[Tuple[float, np.ndarray]]:
    """Yield (timestamp_seconds, BGR frame) every `every` seconds via an ffmpeg pipe."""
    w, h, dur = probe(path)
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start), "-i", str(path)]
    if end is not None:
        cmd += ["-t", str(end - start)]
    cmd += ["-vf", f"fps=1/{every}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    size = w * h * 3
    i = 0
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield start + i * every, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            i += 1
    finally:
        proc.stdout.close()
        proc.wait()


def grab_frame(path: Path, t: float) -> np.ndarray:
    for _, f in iter_frames(path, every=1.0, start=t, end=t + 1.0):
        return f
    raise RuntimeError(f"no frame at t={t}")


def cut(path: Path, start: float, end: float, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", str(path),
         "-t", f"{end - start:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-c:a", "aac", "-movflags", "+faststart", str(out)],
        check=True,
    )


def concat(clips: list[Path], out: Path) -> None:
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", str(lst), "-c", "copy", str(out)], check=True)
    lst.unlink()
