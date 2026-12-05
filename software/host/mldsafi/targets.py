"""Fault targets: the populations of the accelerator per class, and seeded, distinct draws from them.

The four classes (the accelerator only); they partition the injected bits, no bit is in two classes:
  ess      essential configuration bits of the region (the server's essential-bit masks, or the .ebd), minus the state-bit
           positions of the .ll (flip-flops, latches, LUT-RAM): the .ebd marks every one of them essential (board probe,
           2026-11-19), and they belong to ff and lutram. The same bits the clean-state audit masks. Also minus the
           middle words of each frame (MID_WORDS: frame ECC and clock row), which SK-RAFT does not count as essential.
  ff       the design's flip-flops (slices): block-RAM output latches (RAMB sites) and the registers the FI build adds
           (hold, enable and DO_REG-conversion registers: instrumentation_ffs.tsv, and nets with "bram_hold") are left
           out and counted                                                       } the .ll file (Vivado logic-location
  lutram   LUT-RAM and shift-register bits                                        } file), inside the region
  bram     block-RAM content                                                      }
.ll bit lines:
    Bit <offset> <far> <frame offset> <SLR> <n> Block=SLICE_X21Y0 Latch=DQ Net=<net>        (flip-flop)
    Bit ...                                     Block=SLICE_X1Y4 Ram=A:54                    (LUT RAM)
    Bit ...                                     Block=RAMB18_X2Y4 RAM=B:BIT0 / RAM=B:PARBIT0 (BRAM content)
    Bit ...                                     Block=RAMB18_X2Y4 Latch=DOAL0 Net=.../zetas81_U/bram_hold_raw_902
  word = frame offset // 32, bit = frame offset % 32 (confirmed on the board, 2026-11). The BRAM output-latch lines name
  each block RAM's cell.
Region: a frame belongs to the injection region when its (row, column) is covered by the target pblock (pblock_by_clause
of mldsa_accel_fi, the complement of the SoC's clock region). Block-RAM content frames (block type 1) are numbered by their
own columns, so a block RAM's content is placed by the frame of its output latch (block type 0) instead.
Accelerator only: the SoC region is exclusive, so the region holds the accelerator's cells. On top of that, flip-flops and
block RAMs carry names, and any whose net or cell is not under the accelerator's hierarchy (skraft.accel_hier) is dropped
and counted (expected 0; a floorplan change would show here). LUT-RAM and configuration bits carry no names: the region
alone decides.
Every population is compared with the server's bit_count(class, pblock) before anything is drawn (the count before the
exclusions above, which is what the server counts: raw_count).
"""
from __future__ import annotations

import bisect
import hashlib
import pickle
import random
import time
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from .sampling import draw_indices, sub_seed
from .skr import far_fields

FRAME_WORDS = 123  # UltraScale
# The three middle words of a frame: the frame ECC (word 60 and the low half of 61, after prjxray's ecc.cc; the .ebd marks
# none of them) and the clock row of the clock region (the rest). SK-RAFT's essential-bit count leaves all three out
# (reproduced to the bit, 2026-11-20); its manual gives no reason. ess follows it: 22,483 essential bits of the region.
MID_WORDS = (60, 61, 62)


@dataclass
class Target:
    id: int
    cls: str
    far: int
    word: int
    bit: int
    site: str = ""
    info: str = ""
    timing: str = ""      # idle | during; "" = the run's timing (plans written before per-class timing)
    pair: int = -1        # timing "both": the id shared by the idle and the during target of one draw
    observe: int = -1     # 1 / 0: observer on / off for this target; -1 = the observer's default for the class
    pos: int = -1         # position in the class's seeded stream (top-up continues after the largest)

    def key(self) -> tuple[int, int, int]:
        return self.far, self.word, self.bit


class LL:
    """Compact index of the .ll: per class parallel arrays, plus site and net name tables."""

    def __init__(self):
        self.sites: list[str] = []
        self._site_idx: dict[str, int] = {}
        self.nets: list[str] = []
        # ff: far, frame offset, site, net index
        self.ff = (array("I"), array("H"), array("I"), array("I"))
        # lutram: far, frame offset, site, ram letter+bit as text index into self.nets
        self.lutram = (array("I"), array("H"), array("I"), array("I"))
        # bram content: far, frame offset, site, bit index (| 0x80000000 for PARBIT)
        self.bram = (array("I"), array("H"), array("I"), array("I"))
        self.bram_cell: dict[str, str] = {}       # BRAM site -> cell (from its latch nets)
        self.bram_latch_far: dict[str, int] = {}  # BRAM site -> a block-type-0 frame of its output latches

    def site(self, name: str) -> int:
        i = self._site_idx.get(name)
        if i is None:
            i = self._site_idx[name] = len(self.sites)
            self.sites.append(name)
        return i

    @classmethod
    def parse(cls, path: Path, log: Callable[[str], None] = print) -> "LL":
        ll = cls()
        t = time.time()
        n = 0
        ram_names: dict[str, int] = {}
        with open(path, "r", encoding="ascii", errors="replace", buffering=1 << 22) as f:
            for line in f:
                if not line.startswith("Bit"):
                    continue
                tk = line.split()
                far, fo = int(tk[2], 16), int(tk[3])
                block = latch = net = ram = ""
                for kv in tk[6:]:
                    if kv.startswith("Block="):
                        block = kv[6:]
                    elif kv.startswith("Latch="):
                        latch = kv[6:]
                    elif kv.startswith("Net="):
                        net = kv[4:]
                    elif kv.startswith("Ram=") or kv.startswith("RAM="):
                        ram = kv[4:]
                n += 1
                if latch:
                    s = ll.site(block)
                    a = ll.ff
                    a[0].append(far); a[1].append(fo); a[2].append(s); a[3].append(len(ll.nets))
                    ll.nets.append(net)
                    if block.startswith("RAMB") and block not in ll.bram_cell:
                        ll.bram_cell[block] = net.rsplit("/", 1)[0]
                        ll.bram_latch_far[block] = far
                elif ram and block.startswith("SLICE"):
                    a = ll.lutram
                    if ram not in ram_names:
                        ram_names[ram] = len(ll.nets)
                        ll.nets.append(ram)
                    a[0].append(far); a[1].append(fo); a[2].append(ll.site(block)); a[3].append(ram_names[ram])
                elif ram and block.startswith("RAMB"):
                    a = ll.bram
                    _, _, b = ram.partition(":")
                    v = int(b[6:]) | 0x80000000 if b.startswith("PARBIT") else int(b[3:]) if b.startswith("BIT") else 0x7FFFFFFF
                    a[0].append(far); a[1].append(fo); a[2].append(ll.site(block)); a[3].append(v)
                if n % 2_000_000 == 0:
                    log(f"  .ll: {n:,} bit lines ({time.time() - t:.0f} s)")
        log(f"  .ll parsed: {n:,} bit lines in {time.time() - t:.0f} s: ff {len(ll.ff[0]):,}, lutram {len(ll.lutram[0]):,}, "
            f"bram {len(ll.bram[0]):,}, block RAMs named {len(ll.bram_cell)}")
        return ll

    @classmethod
    def load(cls, path: Path, cache_dir: Path, log: Callable[[str], None] = print) -> "LL":
        """Parse once, then reuse the pickle keyed by the first MB + size + mtime of the .ll (a full hash takes ~3 s)."""
        st = path.stat()
        with open(path, "rb") as f:
            head = f.read(1 << 20)
        key = hashlib.sha256(head + f"{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:16]
        cache = Path(cache_dir) / f"ll_{key}.pickle"
        if cache.exists():
            with open(cache, "rb") as f:
                ll = pickle.load(f)
            log(f"  .ll index from cache {cache.name}")
            return ll
        ll = cls.parse(path, log)
        cache.parent.mkdir(parents=True, exist_ok=True)
        with open(cache, "wb") as f:
            pickle.dump(ll, f, protocol=pickle.HIGHEST_PROTOCOL)
        return ll


EBD_PAD_WORDS = 10  # all-zero words between the 8 header lines and frame 0


def ebd_masks(path: Path, far_list: list[int], log: Callable[[str], None] = print) -> dict[int, array]:
    """Essential-bit masks from the Vivado .ebd: FAR -> 123 mask words.

    The server's essential_frames() returns frames without a set bit (seen 2026-11-10 with 1.0.0 and 2026-11-15 with 1.0.1),
    so the host reads the .ebd itself, with the layout checked on the board on 2026-11-10 (old frames.py): 8 header lines,
    10 pad words, then frames of 123 words; frame i of the .ebd is far_list()[i]; bit k of a word (read as a binary number)
    is bit k of the frame word that inject_at addresses. The server's list repeats a few addresses (a leading dummy frame,
    two pad frames at the end of each row); the entries of one address are OR-ed (only the real one carries bits).
    """
    t = time.time()
    words = array("I")
    with open(path, "r", encoding="ascii", errors="replace", buffering=1 << 22) as f:
        for line in f:
            s = line.strip()
            if len(s) == 32 and not s.strip("01"):
                words.append(int(s, 2))
    n, rest = divmod(len(words) - EBD_PAD_WORDS, FRAME_WORDS)
    if n <= 0 or rest or n > len(far_list):
        raise ValueError(f".ebd: {len(words):,} words do not make whole {FRAME_WORDS}-word frames after {EBD_PAD_WORDS} "
                         f"pad words, or there are more frames ({n}) than frame addresses ({len(far_list)})")
    out: dict[int, array] = {}
    conflicts = 0
    for i in range(n):
        base = EBD_PAD_WORDS + i * FRAME_WORDS
        fr = words[base: base + FRAME_WORDS]
        if not any(fr):
            continue
        far = far_list[i]
        if far in out:
            conflicts += 1
            out[far] = array("I", [a | b for a, b in zip(out[far], fr)])
        else:
            out[far] = array("I", fr)
    log(f"  .ebd: {n:,} frames, {len(out):,} with essential bits, {sum(bin(w).count('1') for w in words):,} bits "
        f"({time.time() - t:.0f} s){f'; {conflicts} repeated addresses carried bits' if conflicts else ''}")
    return out


def region_columns(region_fars: Iterable[int]) -> set[tuple[int, int]]:
    """(row, column) of the configuration (block type 0) frames of the region."""
    return {far_fields(f)[1:3] for f in region_fars if far_fields(f)[0] == 0}


def _in_region(far: int, cols: set[tuple[int, int]]) -> bool:
    return far_fields(far)[1:3] in cols


class Populations:
    """Index lists of every class of the accelerator, built from the .ll, the essential masks and the region frames."""

    def __init__(self, ll: LL, region_fars: set[int], ess_masks: Optional[dict] = None,
                 log: Callable[[str], None] = print, accel: str = "",
                 instrumentation: Optional[set[tuple[str, str]]] = None):
        """instrumentation: (site, Q net) of the flip-flops the hold pass and the DO_REG conversion added
        (instrumentation_ffs.tsv of scripts/check_doreg_routed.tcl); they exist only in the FI build and are left out of
        ff (review item B01, 2026-12-01). None: only the hold pass's nets named bram_hold are left out (enable registers),
        the rule up to host 3.3.0."""
        self.ll = ll
        self.cols = region_columns(region_fars)
        self.log = log
        # left out of the drawn populations: "ff" / "bram" = named bits in the region that are not the accelerator's
        self.excluded = {"ff": 0, "bram": 0, "ff_bram_latch": 0, "ff_instrumentation": 0, "ff_hold_pass": 0,
                         "ess_lutram": 0, "ess_ff": 0, "ess_mid_words": 0}
        a = ll.ff
        ff = [i for i in range(len(a[0])) if _in_region(a[0][i], self.cols)]
        accel_ff = [i for i in ff if not accel or accel in ll.nets[a[3][i]]]
        self.excluded["ff"] = len(ff) - len(accel_ff)
        self.ff_slice = [i for i in accel_ff if ll.sites[a[2][i]].startswith("SLICE")]
        design = self.ff_slice
        if instrumentation:
            design = [i for i in design if (ll.sites[a[2][i]], ll.nets[a[3][i]]) not in instrumentation]
        self.excluded["ff_instrumentation"] = len(self.ff_slice) - len(design)
        self.ff = [i for i in design if "bram_hold" not in ll.nets[a[3][i]]]
        self.excluded["ff_bram_latch"] = len(accel_ff) - len(self.ff_slice)
        self.excluded["ff_hold_pass"] = len(design) - len(self.ff)
        self.raw = {"ff": len(accel_ff)}       # what the server counts (Q8): every latch of the accelerator
        a = ll.lutram
        self.lutram = [i for i in range(len(a[0])) if _in_region(a[0][i], self.cols)]
        bram_sites_in = {s for s, f in ll.bram_latch_far.items() if _in_region(f, self.cols)}
        bram_sites = {s for s in bram_sites_in if not accel or accel in ll.bram_cell.get(s, "")}
        a = ll.bram
        self.bram = [i for i in range(len(a[0])) if ll.sites[a[2][i]] in bram_sites]
        self.excluded["bram"] = sum(1 for i in range(len(a[0])) if ll.sites[a[2][i]] in bram_sites_in - bram_sites)
        for cls in ("ff", "bram"):
            if self.excluded[cls]:
                log(f"  {cls}: {self.excluded[cls]:,} bits in the region are not under the accelerator ({accel!r}): "
                    f"left out")
        if self.excluded["ff_bram_latch"] or self.excluded["ff_hold_pass"] or self.excluded["ff_instrumentation"]:
            log(f"  ff: {len(self.ff):,} design flip-flops; left out {self.excluded['ff_bram_latch']:,} block-RAM output "
                f"latches, {self.excluded['ff_instrumentation']:,} registers of the hold pass and the DO_REG conversion "
                f"(instrumentation list) and {self.excluded['ff_hold_pass']:,} more named bram_hold")
        # essential bits of the region's configuration frames, minus the state-bit positions of the .ll (copies: the
        # caller's masks stay as they were); then cumulative counts for the draw
        self.ess_fars: list[int] = []
        self.ess_cum: list[int] = []
        self.ess_masks = {}
        self.raw["ess"] = 0
        if ess_masks:
            region = {far: array("I", m) for far, m in ess_masks.items()
                      if far_fields(far)[0] == 0 and _in_region(far, self.cols)}
            self.raw["ess"] = sum(bin(w).count("1") for m in region.values() for w in m)
            for key, arr in (("ess_ff", ll.ff), ("ess_lutram", ll.lutram)):
                fars, offs = arr[0], arr[1]
                removed = 0
                for i in range(len(fars)):
                    m = region.get(fars[i])
                    if m is not None:
                        w, b = offs[i] >> 5, offs[i] & 31
                        if m[w] >> b & 1:
                            m[w] &= ~(1 << b) & 0xFFFFFFFF
                            removed += 1
                self.excluded[key] = removed
            mid = 0
            for m in region.values():
                for w in MID_WORDS:
                    if m[w]:
                        mid += bin(m[w]).count("1")
                        m[w] = 0
            self.excluded["ess_mid_words"] = mid
            total = 0
            for far in sorted(region):
                c = sum(bin(w).count("1") for w in region[far])
                if c:
                    total += c
                    self.ess_fars.append(far)
                    self.ess_cum.append(total)
                    self.ess_masks[far] = region[far]
            log(f"  ess: {total:,} essential bits; left out {self.excluded['ess_lutram']:,} LUT-RAM and "
                f"{self.excluded['ess_ff']:,} flip-flop positions (they are lutram and ff) and "
                f"{self.excluded['ess_mid_words']:,} bits of the middle words {MID_WORDS[0]}-{MID_WORDS[-1]} "
                f"(not counted by SK-RAFT)")

    def count(self, cls: str) -> int:
        """The population that is drawn from."""
        return {"ff": len(self.ff), "lutram": len(self.lutram), "bram": len(self.bram),
                "ess": self.ess_cum[-1] if self.ess_cum else 0}[cls]

    def raw_count(self, cls: str) -> int:
        """The population as the server counts it (bit_count, Q8): before the exclusions of ess and ff."""
        return self.raw.get(cls, self.count(cls))

    def _target(self, cls: str, k: int, tid: int) -> Target:
        ll = self.ll
        if cls in ("ff", "lutram", "bram"):
            arr = {"ff": ll.ff, "lutram": ll.lutram, "bram": ll.bram}[cls]
            idx = {"ff": self.ff, "lutram": self.lutram, "bram": self.bram}[cls][k]
            far, fo, site = arr[0][idx], arr[1][idx], ll.sites[arr[2][idx]]
            if cls == "ff":
                info = ll.nets[arr[3][idx]]
            elif cls == "lutram":
                info = "Ram=" + ll.nets[arr[3][idx]]
            else:
                v = arr[3][idx]
                info = (f"PARBIT{v & 0x7FFFFFFF}" if v & 0x80000000 else f"BIT{v}") + " " + ll.bram_cell.get(site, "")
            return Target(tid, cls, far, fo // 32, fo % 32, site, info)
        if cls == "ess":
            j = bisect.bisect_right(self.ess_cum, k)
            far = self.ess_fars[j]
            r = k - (self.ess_cum[j - 1] if j else 0)
            for w, m in enumerate(self.ess_masks[far]):
                c = bin(m).count("1")
                if r < c:
                    for b in range(32):
                        if m >> b & 1:
                            if r == 0:
                                return Target(tid, cls, far, w, b)
                            r -= 1
                r -= c
            raise AssertionError("essential-bit index out of range")
        raise ValueError(f"unknown class {cls!r} (ess, ff, lutram, bram)")

    def draw(self, spec: dict, seed: int, start_id: int = 0, order: str = "shuffle") -> list[Target]:
        """spec: class -> count | "all" | {n, timing, observe}. Distinct draws per class, each class from its own sub-seed
        (sampling.sub_seed(seed, class)), prefix-stable (sampling.stream). timing "both" gives two targets per draw."""
        out: list[Target] = []
        tid = start_id
        for cls, amount in spec.items():
            s = amount if isinstance(amount, dict) else {"n": amount}
            n_pop = self.count(cls)
            if n_pop == 0:
                self.log(f"  {cls}: empty population, skipped")
                continue
            k = n_pop if s["n"] == "all" else min(int(s["n"]), n_pop)
            got, tid = self.draw_class(cls, s, seed, 0, k, tid)
            out += got
        if order == "shuffle":
            random.Random(sub_seed(seed, "order")).shuffle(out)
        return out

    def draw_class(self, cls: str, s: dict, seed: int, start: int, end: int, start_id: int) -> tuple[list[Target], int]:
        """Stream positions start..end-1 of one class as targets (start > 0: a top-up). Returns (targets, next id)."""
        idx = draw_indices(self.count(cls), end, sub_seed(seed, cls), start)
        timing = s.get("timing", "")
        obs = s.get("observe", None)
        out, tid = [], start_id
        for j, p in enumerate(idx):
            pos = start + j
            if obs is None:
                o = -1
            elif isinstance(obs, bool):
                o = int(obs)
            else:  # a fraction: decided per stream position, so a resumed or topped-up plan decides the same way
                o = int(random.Random(sub_seed(seed, cls, "observe", pos)).random() < obs)
            timings = ("idle", "during") if timing == "both" else (timing,)
            pair = tid if timing == "both" else -1
            for tm in timings:
                t = self._target(cls, p, tid)
                t.timing, t.pair, t.observe, t.pos = tm, pair, o, pos
                out.append(t)
                tid += 1
        return out, tid
