"""Turn an OCR timeline into hands, score them, and choose clip windows."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Hand:
    start: float
    end: float
    max_pot: float
    stacks_start: dict = field(default_factory=dict)
    stacks_end: dict = field(default_factory=dict)
    all_in: bool = False
    eliminated: list = field(default_factory=list)
    max_swing: float = 0.0          # biggest single-player stack change (chips)
    score: float = 0.0
    reasons: list = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        d = asdict(self)
        d["duration"] = round(self.duration, 1)
        return d


def clean_series(values: list[Optional[float]], spike: float = 8.0) -> list[Optional[float]]:
    """Median-of-3 smoothing that ignores None and kills single-frame OCR spikes."""
    out: list[Optional[float]] = []
    n = len(values)
    for i, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        neigh = [values[j] for j in (i - 1, i + 1) if 0 <= j < n and values[j] is not None]
        if len(neigh) == 2:
            med = statistics.median([v, *neigh])
            ref = statistics.median(neigh)
            if ref > 0 and (v > ref * spike or v < ref / spike):
                v = ref
            else:
                v = med
        out.append(v)
    return out


def _robust(vals: list[float]) -> Optional[float]:
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def _longest_none(vals: list) -> int:
    best = cur = 0
    for v in vals:
        cur = cur + 1 if v is None else 0
        best = max(best, cur)
    return best


def segment(timeline: list[dict], gap_s: float = 8.0, reset_ratio: float = 0.35,
            min_hand_s: float = 10.0) -> list[Hand]:
    """
    A hand is a run of frames where the pot graphic is readable. A new hand starts
    after the pot is missing for `gap_s` seconds, or when the pot collapses to
    below `reset_ratio` of the current hand's max (blinds posted for next hand).
    """
    ts = [r["t"] for r in timeline]
    pots = clean_series([r.get("pot") for r in timeline])
    names = sorted({k for r in timeline for k in (r.get("stacks") or {})})
    stacks = {n: clean_series([(r.get("stacks") or {}).get(n) for r in timeline]) for n in names}

    runs: list[tuple[int, int]] = []
    cur_start = None
    cur_max = 0.0
    last_seen = None
    for i, (t, p) in enumerate(zip(ts, pots)):
        if p is None or p <= 0:
            continue
        new = cur_start is None or (t - ts[last_seen]) > gap_s or (
            cur_max > 0 and p < cur_max * reset_ratio)
        if new:
            if cur_start is not None:
                runs.append((cur_start, last_seen))
            cur_start, cur_max = i, p
        cur_max = max(cur_max, p)
        last_seen = i
    if cur_start is not None:
        runs.append((cur_start, last_seen))

    hands: list[Hand] = []
    for a, b in runs:
        if ts[b] - ts[a] < min_hand_s:
            continue
        h = Hand(start=ts[a], end=ts[b], max_pot=max(p for p in pots[a:b + 1] if p))
        k = max(1, min(3, (b - a + 1) // 4))  # frames to average at each end
        for n in names:
            s0 = _robust(stacks[n][a:a + k])
            s1 = _robust(stacks[n][b - k + 1:b + 1])
            if s0 is not None:
                h.stacks_start[n] = s0
            if s1 is not None:
                h.stacks_end[n] = s1
            if s0 and s1 is not None:
                h.max_swing = max(h.max_swing, abs(s1 - s0))
                if s1 <= s0 * 0.02:
                    h.eliminated.append(n)
            seg = stacks[n][a:b + 1]
            vals = [v for v in seg if v is not None]
            if s0 and vals and min(vals) <= s0 * 0.02:
                h.all_in = True
            # Stack readable at the start, then unreadable for a stretch while the
            # pot is still on screen: broadcasts usually swap it for "ALL IN".
            if s0 and _longest_none(seg[k:]) >= 3:
                h.all_in = True
        hands.append(h)
    return hands


def score(hands: list[Hand], big_blind: Optional[float], w: dict) -> None:
    """Score in-place. Weights come from the profile's `scoring` section."""
    if not hands:
        return
    if big_blind:
        unit, unit_name = big_blind, "BB"
    else:  # no blind level known: normalise by the median pot of the session
        unit, unit_name = max(statistics.median(h.max_pot for h in hands), 1.0), "x median pot"
    for h in hands:
        pot_u = h.max_pot / unit
        s = w.get("pot", 1.0) * pot_u
        h.reasons.append(f"pot {pot_u:.1f} {unit_name}")
        if h.all_in:
            s += w.get("all_in", 40.0)
            h.reasons.append("all-in")
        if h.eliminated:
            s += w.get("elimination", 60.0) * len(h.eliminated)
            h.reasons.append("eliminated: " + ", ".join(h.eliminated))
        if h.max_swing:
            sw = h.max_swing / unit
            s += w.get("swing", 0.5) * sw
        h.score = round(s, 2)


def clip_windows(hands: list[Hand], video_len: float, top: int, min_len: float,
                 max_len: float, pre_pad: float, post_pad: float,
                 min_score: float = 0.0) -> list[tuple[Hand, float, float]]:
    """Pick the best non-overlapping hands and give each a [start, end] window."""
    chosen: list[tuple[Hand, float, float]] = []
    for h in sorted(hands, key=lambda x: x.score, reverse=True):
        if len(chosen) >= top or h.score < min_score:
            break
        s, e = h.start - pre_pad, h.end + post_pad
        if e - s < min_len:
            extra = (min_len - (e - s)) / 2
            s, e = s - extra, e + extra
        if e - s > max_len:   # keep the climax: trim from the front
            s = e - max_len
        s, e = max(0.0, s), min(video_len, e)
        if any(s < ce and e > cs for _, cs, ce in chosen):
            continue
        chosen.append((h, s, e))
    return sorted(chosen, key=lambda c: c[1])
