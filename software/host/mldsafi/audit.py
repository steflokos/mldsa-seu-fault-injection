"""The clean-state audit: no unrepaired configuration flip may carry over from one fault to the next (the independence
that the sample-size formula assumes, sampling.py).

golden()  after programming: read every configuration frame (block type 0) with the clock stopped, run a clean burst,
          read again. The bits that differ between the two reads change by themselves (dynamic content) and are masked.
check()   every campaign.audit_every faults: read again and compare with the golden, outside the masks.
restore() write the golden frames back where they differ (the "frame" rung of the recovery ladder, for the whole device).

Masked as well: every state bit the logic-location file lists (flip-flop and block-RAM output latches, LUT-RAM and SRL
bits). Their frame bits hold whatever the last capture or state injection left there (a flip-flop fault is not repaired by
design: the state moves on), so they are state, not configuration. Block-RAM content frames (block type 1) are never
compared or written: the design changes them.
"""
from __future__ import annotations

import time
from array import array
from typing import Callable, Optional

from .observer import Bit

FRAME_WORDS = 123


def config_frames(frames: dict) -> dict:
    return {f: w for f, w in frames.items() if (f >> 23) & 7 == 0}


def state_mask(ll) -> dict[int, array]:
    """FAR -> 123 mask words of every flip-flop / latch and LUT-RAM bit of the .ll (targets.LL)."""
    out: dict[int, array] = {}
    for arrs in (ll.ff, ll.lutram):
        fars, fos = arrs[0], arrs[1]
        for i in range(len(fars)):
            m = out.get(fars[i])
            if m is None:
                m = out[fars[i]] = array("I", [0] * FRAME_WORDS)
            fo = fos[i]
            m[fo >> 5] |= 1 << (fo & 31)
    return out


def diff_bits(golden: dict, now: dict, masks: tuple[dict, ...] = ()) -> list[Bit]:
    out: list[Bit] = []
    for far, a in golden.items():
        b = now.get(far)
        if b is None or a == b:
            continue
        ms = [m.get(far) for m in masks]
        for w, (x, y) in enumerate(zip(a, b)):
            d = x ^ y
            for m in ms:
                if m is not None:
                    d &= ~m[w]
            while d:
                low = d & -d
                out.append((far, w, low.bit_length() - 1))
                d ^= low
    return out


class Audit:
    def __init__(self, skr, log: Callable[[str], None] = print, mask: Optional[dict] = None):
        self.skr = skr
        self.log = log
        self.mask = mask or {}                  # state bits (state_mask)
        self.golden_frames: Optional[dict] = None
        self.noise: dict[int, array] = {}       # bits that changed between the two golden reads
        self.read_s = 0.0

    def read(self) -> dict:
        t = time.perf_counter()
        with self.skr.frozen():
            fr = config_frames(self.skr.read_all(capture=False))
        self.read_s = time.perf_counter() - t
        return fr

    def golden(self, between: Optional[Callable[[], None]] = None) -> int:
        a = self.read()
        if between is not None:
            between()
        b = self.read()
        noise: dict[int, array] = {}
        for far, w, bit in diff_bits(a, b, (self.mask,)):
            noise.setdefault(far, array("I", [0] * FRAME_WORDS))[w] |= 1 << bit
        self.noise = noise
        self.golden_frames = a
        n = sum(bin(x).count("1") for m in noise.values() for x in m)
        self.log(f"audit: golden of {len(a):,} configuration frames ({self.read_s:.1f} s per read); "
                 f"{sum(bin(x).count('1') for m in self.mask.values() for x in m):,} state bits and {n:,} bits that "
                 f"change by themselves are masked")
        return n

    def check(self) -> list[Bit]:
        if self.golden_frames is None:
            raise RuntimeError("audit: no golden read")
        return diff_bits(self.golden_frames, self.read(), (self.mask, self.noise))

    def restore(self, diff: list[Bit]) -> list[Bit]:
        """Write the golden frames back where they differ; returns what still differs afterwards."""
        fars = sorted({f for f, _, _ in diff})
        with self.skr.frozen():
            for far in fars:
                self.skr.write_frame(far, list(self.golden_frames[far]))
        return self.check()
