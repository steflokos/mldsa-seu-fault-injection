"""The "was the flip seen" check: read the target's area before and after inject_at, with the clock stopped throughout.

Verdicts:
  SEEN        exactly the target bit changed
  SEEN+OTHER  the target bit changed, and other bits too (listed)
  ELSEWHERE   the target bit did not change, other bits did: the flip went somewhere else (an address-mapping problem)
  NOT_SEEN    nothing changed in the read area

The read area is wider than the target word: one LUT's 64 RAM bits and one block RAM's content are spread over several
minor frames, so a narrow read cannot tell "nothing happened" from "something happened next door" (the 14 Nov k3 test read
only the target word). So:
  ess / lutram                 readback_range over every frame of the target's column (same block type, row, column)
  bram                         never (host 3.5.0): SK-RAFT 1.0.5 and later mask block-RAM content readback, so a read
                               says nothing about the flip (campaign.py, Runner._repair)
  ff                           a full capture readback (the only way to read flip-flop values); only the target bit is
                               judged, because any two captures differ in ~34,000 bits, a different set every time
Nothing is read inside a running burst: at during timing the runner reads before and after the burst (campaign.py).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

SEEN, SEEN_OTHER, ELSEWHERE, NOT_SEEN = "SEEN", "SEEN+OTHER", "ELSEWHERE", "NOT_SEEN"
Bit = tuple[int, int, int]  # (far, word, bit)


@dataclass
class Observation:
    verdict: str
    before: Optional[int]          # the target bit before the flip (None if not in the read area)
    after: Optional[int]
    n_other: int
    other: list[Bit] = field(default_factory=list)  # first 16
    area: str = ""
    read_ms: float = 0.0

    def other_str(self) -> str:
        return " ".join(f"{f:#x}:{w}:{b}" for f, w, b in self.other)


def changed_bits(before: dict[int, list[int]], after: dict[int, list[int]],
                 noise: Optional[set[Bit]] = None) -> list[Bit]:
    out: list[Bit] = []
    for far, a in before.items():
        b = after.get(far)
        if b is None or a == b:
            continue
        for w, (x, y) in enumerate(zip(a, b)):
            d = x ^ y
            while d:
                low = d & -d
                bit = low.bit_length() - 1
                if not noise or (far, w, bit) not in noise:
                    out.append((far, w, bit))
                d ^= low
    return out


def judge(before: dict[int, list[int]], after: dict[int, list[int]], target: Bit,
          noise: Optional[set[Bit]] = None, area: str = "") -> Observation:
    far, word, bit = target
    tb = (before[far][word] >> bit) & 1 if far in before and word < len(before[far]) else None
    ta = (after[far][word] >> bit) & 1 if far in after and word < len(after[far]) else None
    changes = changed_bits(before, after, noise)
    # the target is judged by its own value, never through the noise mask (a target can be a noisy capture bit itself)
    hit = tb is not None and ta is not None and tb != ta
    others = [c for c in changes if c != target]
    if hit:
        v = SEEN_OTHER if others else SEEN
    else:
        v = ELSEWHERE if others else NOT_SEEN
    return Observation(v, tb, ta, len(others), others[:16], area)


class Observer:
    def __init__(self, skr, cfg: dict, log: Callable[[str], None] = print):
        self.skr = skr
        self.cfg = cfg["observer"]
        self.log = log

    def enabled_for(self, cls: str) -> bool:
        if not self.cfg.get("enabled", False):
            return False
        if cls == "bram":   # host 3.5.0: block-RAM content readback is masked by the server (SK-RAFT 1.0.5 and later)
            return False
        return cls != "ff" or bool(self.cfg.get("ff_capture", True))

    def read(self, cls: str, far: int) -> tuple[dict[int, list[int]], str]:
        """Read the area for this class (the clock must be stopped by the caller)."""
        if cls == "ff":
            return self.skr.read_all(capture=True), "capture"
        lo, hi = self.skr.column_window(far)
        return self.skr.read_range(lo, hi), f"{lo:#x}-{hi:#x}"

    def observe(self, cls: str, target: Bit, inject: Callable[[], None]) -> tuple[Observation, dict[int, list[int]]]:
        """Before, inject(), after: all inside the caller's freeze. Returns the observation and the 'before' area."""
        t = time.perf_counter()
        before, area = self.read(cls, target[0])
        inject()
        after, _ = self.read(cls, target[0])
        o = judge(before, after, target, None, area)
        if cls == "ff":
            # Capture noise: any two captures differ in ~34,000 bits, a different set every time (pilot of 2026-11-15:
            # 20,827 of 33,982 outside the mask of two earlier captures, so a mask of clean captures does not help). For
            # flip-flops only the target bit is judged; the other changes are counted (obs_n_other) but say nothing.
            o.verdict = SEEN if o.verdict in (SEEN, SEEN_OTHER) else NOT_SEEN
        o.read_ms = (time.perf_counter() - t) * 1e3
        return o, before

    def restored(self, cls: str, target: Bit, before: dict[int, list[int]]) -> tuple[Optional[bool], int]:
        """After a flip-back (clock stopped): is the target bit back to its value before the flip? Also returns how many
        other bits of the area differ from the first read (LUT-RAM / SRL data the design rewrote while it ran)."""
        if cls == "ff":
            return None, 0
        now, _ = self.read(cls, target[0])
        far, word, bit = target
        if far not in now or far not in before:
            return None, 0
        back = ((now[far][word] >> bit) & 1) == ((before[far][word] >> bit) & 1)
        return back, len([c for c in changed_bits(before, now) if c != target])
