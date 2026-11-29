"""Generate a fake 'poker broadcast' with a pot/stack overlay to test the pipeline.

Hands (start s, length s, final pot, note):
  small hands everywhere, one big pot at ~3:20, one all-in/elimination at ~7:40.
"""
import subprocess
import sys

import cv2
import numpy as np

W, H, FPS = 1280, 720, 5
out = sys.argv[1] if len(sys.argv) > 1 else "synthetic.mp4"

# (start, length, peak pot, stack changes {seat: delta at end})
HANDS = [
    (10, 40, 300_000, {"A": +150_000, "B": -150_000}),
    (60, 35, 250_000, {"A": -100_000, "B": +100_000}),
    (110, 50, 400_000, {"A": +200_000, "B": -200_000}),
    (180, 70, 4_800_000, {"A": -2_400_000, "B": +2_400_000}),   # big pot
    (270, 30, 200_000, {"A": +100_000, "B": -100_000}),
    (320, 45, 350_000, {"A": -150_000, "B": +150_000}),
    (390, 40, 300_000, {"A": +120_000, "B": -120_000}),
    (450, 60, None, "allin"),                                    # B busts
    (530, 30, 250_000, {"A": 0, "C": 0}),
]
DUR = 580
stacks = {"A": 5_000_000, "B": 5_000_000}


def fmt(v):
    return f"{int(v):,}"


proc = subprocess.Popen(
    ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
     "-r", str(FPS), "-i", "-", "-f", "lavfi", "-i", f"sine=f=220:d={DUR}",
     "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
     "-c:a", "aac", out], stdin=subprocess.PIPE)

rng = np.random.default_rng(0)
bg = (rng.random((H, W, 3)) * 60 + 30).astype(np.uint8)
bg = cv2.GaussianBlur(bg, (51, 51), 0)

for i in range(DUR * FPS):
    t = i / FPS
    f = bg.copy()
    cv2.ellipse(f, (W // 2, H // 2 - 40), (420, 200), 0, 0, 360, (40, 110, 40), -1)
    active = None
    for h in HANDS:
        if h[0] <= t < h[0] + h[1]:
            active = h
    if active:
        s, ln, peak, ch = active
        prog = (t - s) / ln
        if ch == "allin":
            peak = stacks["A"] + stacks["B"] if False else 2 * min(stacks.values())
        pot = 75_000 + (peak - 75_000) * min(1.0, prog * 1.3)
        cur = dict(stacks)
        if ch == "allin" and prog > 0.4:
            loser = min(stacks, key=stacks.get)
            cur[loser] = 0
            for k in cur:
                if k != loser:
                    cur[k] = stacks[k] - stacks[loser] if prog <= 0.85 else stacks[k] + stacks[loser]
        elif isinstance(ch, dict) and prog > 0.85:
            for k, d in ch.items():
                if k in cur:
                    cur[k] += d
        # overlay
        cv2.rectangle(f, (540, 600), (740, 650), (20, 20, 20), -1)
        cv2.putText(f, "POT", (550, 633), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
        cv2.putText(f, fmt(pot), (605, 635), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        for k, (x, y) in {"A": (60, 560), "B": (1040, 560)}.items():
            cv2.rectangle(f, (x, y), (x + 180, y + 70), (20, 20, 20), -1)
            cv2.putText(f, f"PLAYER {k}", (x + 10, y + 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1)
            cv2.putText(f, fmt(cur.get(k, 0)), (x + 10, y + 58), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        if t + 1 / FPS >= s + ln:   # commit stacks at hand end
            stacks.update({k: v for k, v in cur.items() if k in stacks})
    proc.stdin.write(f.tobytes())

proc.stdin.close()
proc.wait()
print("wrote", out)
