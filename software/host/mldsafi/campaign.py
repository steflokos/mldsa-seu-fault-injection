"""The rig (board + SK-RAFT session) and the campaign loop: plan, run, resume, repair, recover.

Per fault (README.md):
  idle    freeze | [observer reads] inject_at [observer reads] | thaw | main burst (fault in place)
  during  [freeze, observer reads, thaw] | BURST, wait d ~ U(window) x burst length | freeze | inject_at | thaw | report |
          [freeze, observer reads, thaw]: ess and lutram are read before and after the burst, never inside it;
          bram (a build with every block-RAM port held) only injects inside the burst
then the repair by class (ess: flip back, checked by readback; bram: one blind flip-back, host 3.5.0: the server masks
block-RAM content readback; ff: none), a short post-check burst, the recovery ladder (reset -> frame restore ->
reprogram) if the board is not clean, and for lutram a blind flip-back after the post-check (recovery.lutram_flipback).
One results.csv row per fault, appended and fsynced; a run resumes from the rows it finds (plan minus done ids).

campaign.injection = "double_flip" (host 3.3.0) is the in-burst flip-flop control: inject_at twice on the same bit in the
same stop, so the design's state is unchanged and only the effect of the injection itself remains (thesis Ch5,
limitations).
"""
from __future__ import annotations

import csv
import ctypes
import hashlib
import json
import os
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import config as C
from . import ref
from .audit import Audit, state_mask
from .board import (BF_CAPTURE, BF_STRICT, OP_S, RF_ABORTED, Board, BoardError, BurstReport, merge_reports,
                    segments_layout)
from .classify import classify, in_rates
from .link import Link, LinkError
from .observer import Observer, judge
from .pool import Pool, PoolError
from .sampling import resolve, sub_seed
from .skr import GateError, Skr
from .state import CampaignState, replace_file
from .targets import LL, Populations, Target, ebd_masks

RESULT_FIELDS = [
    "id", "cls", "far", "word", "bit", "site", "info", "attempt", "timing", "outcome", "pattern", "kinds", "notes",
    "n_ops", "n_fail", "first_fail", "last_fail", "flags", "obs", "obs_before", "obs_after", "obs_n_other", "obs_other",
    "restored", "restore_other", "persisted", "repair", "recovery", "boot", "sig_verifies", "d_ms", "burst_ms", "t_gate_ms", "t_inject_ms",
    "t_obs_ms", "t_main_ms", "t_total_ms", "temp_c", "error", "ts", "campaign", "pair",
    "inputs",   # the pool set of the fault: "k<key>:<m>.<m>.<m>.<m>" (DESIGN.md, D4); empty without a pool
    # recovery.reset_before_fault (DESIGN.md, D11): how the fault's start went ("reset", "reset x2", "reset+program";
    # empty when off) and how long it took (reset, inputs, check burst). Added in host 3.2.0: a folder started earlier
    # keeps its header (Store.append), so these columns are simply absent there.
    "pre", "t_pre_ms",
    # campaign.injection (host 3.3.0): "flip" (a fault) or "double_flip" (the control: flipped and flipped back in one stop)
    "injection",
    # host 3.5.3, during timing: how a late stop was seen ("before": the report was there before the stop; "freeze": it
    # arrived while the clock was stopped; empty: inside the burst) and the burst length this fault's inputs take
    # (golden cycles, ms), against which d_ms places the stop
    "late", "burst_pred_ms",
]
PLAN_FIELDS = ["id", "cls", "far", "word", "bit", "site", "info", "timing", "pair", "observe", "pos"]

# Classes whose flip survives a firmware reset: a configuration bit, and block-RAM content the design does not rewrite
# (a ROM entry). Their flip is undone before the reset, also after a hang or a crash (DESIGN.md, D8). Block RAM was left
# out until 2026-11-20: a twiddle-ROM flip that hung a sign then needed a reprogram (2026-11-20_1841_idle_all, #186629).
KEEPS_FLIP = ("ess", "bram")


def input_ident(t: Target) -> str:
    """What a fault's pool draw is keyed on (DESIGN.md, D4): the target itself, so the twin campaigns (idle_all,
    during_all; the same seed) give the same bit the same inputs."""
    return f"{t.cls}:{t.far}:{t.word}:{t.bit}"


class StopRun(Exception):
    """Stop cleanly (STOP file, limit, recovery exhausted); the run is resumable."""


class RecoveryFailed(Exception):
    pass


def _keep_awake(on: bool) -> None:
    if sys.platform == "win32":
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------------------------------
class Rig:
    """The board behind one object: UART link + firmware, SK-RAFT session, vectors, observer."""

    def __init__(self, cfg: dict, log: Callable[[str], None] = print, link: Optional[Link] = None,
                 skr: Optional[Skr] = None):
        self.cfg = cfg
        self.log = log
        self.boot_lines: list[str] = []
        b = cfg["board"]
        self.link = link or Link(b["port"], b["baud"], b["timeout_s"], on_line=self._line)
        if link is not None and link.parser.on_line is None:
            link.parser.on_line = self._line
        self.board = Board(self.link)
        self.skr = skr
        self.observer: Optional[Observer] = None
        w = cfg["workload"]
        # the input pool (DESIGN.md, D3 / D4): every fault loads its own key and vectors; without one, 4 fixed vectors
        self.pool: Optional[Pool] = None
        self.cur_set: Optional[tuple] = None   # (key, messages) of the pool set on the board; None = not known
        self.gk = ""                           # the pool's golden-run key (firmware build | design id), set by prepare()
        self._cal: Optional[tuple] = None      # (burst lengths, predicted cycles) of the set prepare() measured
        if w.get("pool"):
            self.pool = Pool.load(C.path(cfg, "workload", "pool"))
            if self.pool.shape[1] < int(w["vectors"]):
                raise PoolError(f"the pool has {self.pool.shape[1]} vectors per key, workload.vectors = {w['vectors']}")
            ms = tuple(range(int(w["vectors"])))
            self.keys, self.vectors = self.pool.vector_set(0, ms)
            self.cur_set = (0, ms)
        else:
            self.keys, self.vectors = ref.build_vectors(w["vector_seed"], w["vectors"])
        self.vec_mask = Board.vec_mask(len(self.vectors))
        # the main workload: one interleaved burst (config.workload_segments returns it as a one-element list)
        self.segments = C.workload_segments(cfg)
        self.layout = segments_layout(self.segments, self.vec_mask)
        self.op_mask = 0                      # every kind of the workload: the post-check burst runs them all
        for _, m in self.segments:
            self.op_mask |= m
        self.flags = BF_CAPTURE | (BF_STRICT if w.get("strict") else 0)
        # calibrated length of each burst of the main workload (s), measured by prepare(); until then ~1.5 ms per op
        self.seg_s = [r * len(self.vectors) * bin(m).count("1") * 0.0015 for r, m in self.segments]
        self.burst_s = sum(self.seg_s)        # the whole main workload
        self.prepared = False

    def _line(self, s: str) -> None:
        self.boot_lines.append(s)
        if s.startswith(("BOOT,", "MLDSA-FW3")):
            self.log(f"  board: {s}")

    # -- SK-RAFT -------------------------------------------------------------------------------------------------------
    def design_paths(self) -> dict:
        """The four design files; they also make the design fingerprint (design_fingerprint)."""
        return {k: C.path(self.cfg, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}

    def open_skraft(self, program: bool = True) -> None:
        for k, p in self.design_paths().items():
            if not p.exists():
                raise FileNotFoundError(f"skraft.{k}: {p}")
        self.skr = Skr(self.cfg, self.design_paths(), self.log)
        self.skr.connect()
        if program:
            since = self.link.parser.n_lines
            self.link.flush_input()
            self.skr.program()
            boot = self.board.wait_boot(3.0, since)
            self.log(f"after programming: {boot.line if boot else 'no boot line (was the clock started?)'}")
        self.observer = Observer(self.skr, self.cfg, self.log)

    # -- the board -----------------------------------------------------------------------------------------------------
    def prepare(self) -> dict:
        """Golden check of every vector with single SIGN / VERIFY, learn ret and the reject code, load everything."""
        h = self.board.hello()
        if (h.pk_bytes, h.sk_bytes, h.sig_bytes) != (ref.PK_BYTES, ref.SK_BYTES, ref.SIG_BYTES):
            raise BoardError(f"firmware sizes {h.pk_bytes}/{h.sk_bytes}/{h.sig_bytes} are not ML-DSA-44")
        if len(self.vectors) > h.vec_slots:
            raise BoardError(f"{len(self.vectors)} vectors but the firmware has {h.vec_slots} slots")
        self.board.load_keys(self.keys)
        info = {"build": h.build, "boots": h.boots, "boot_cause": h.boot_cause, "vectors": []}
        for v in self.vectors:
            s = self.board.sign(v.msg, v.ctx, v.rnd)
            if s["sig"] != v.sig:
                raise BoardError(f"golden: the board's signature of vector {v.name} differs from the reference")
            if s["ret"] not in (0, 1):
                raise BoardError(f"golden: ret_out {s['ret']} for vector {v.name}")
            v.exp_ret = s["ret"]
            gv = self.board.verify(v.sig, v.msg, v.ctx)
            nv = self.board.verify(v.neg_sig(), v.msg, v.ctx)
            g, n = gv["ver"], nv["ver"]
            if g != 0 or n not in (-1, -2, -3):
                raise BoardError(f"golden: verify of vector {v.name}: valid {g}, flipped {n}")
            v.exp_neg = n
            info["vectors"].append({"name": v.name, "mlen": len(v.msg), "ctxlen": len(v.ctx), "sign_cycles": s["cycles"],
                                    "verify_cycles": gv["cycles"], "neg_cycles": nv["cycles"], "ret": s["ret"],
                                    "neg_code": n})
        for i, v in enumerate(self.vectors):
            self.board.load_vector(i, v)
        if not self.board.arm_wdt():
            raise BoardError("the watchdog did not arm")
        mr = self.run_main()
        r = mr.report
        if mr.crashed or r is None or not r.clean:
            raise BoardError(f"golden main workload not clean: {mr.error or (r.n_fail, r.flag_names())}")
        self.seg_s = [p.total_cycles / ref_cpu_hz() for _, p in mr.parts]
        self.burst_s = sum(self.seg_s)
        cyc = {"signs": sum(v["sign_cycles"] for v in info["vectors"]),
               "verifies": sum(v["verify_cycles"] for v in info["vectors"]),
               "negatives": sum(v["neg_cycles"] for v in info["vectors"])}
        self._cal = (list(self.seg_s), self._pred_cycles(cyc))
        if self.pool is not None:
            self.gk = Pool.golden_key(h.build, fingerprint_id(design_fingerprint(self)))
            n = self.pool.apply_golden(self.gk)
            nk, nm = self.pool.shape
            info["pool"] = {"path": str(self.pool.path), "digest": self.pool.digest(), "shape": [nk, nm],
                            "golden_key": self.gk, "golden_vectors": n}
        info["burst_ms"] = round(self.burst_s * 1e3, 2)
        info["duty"] = round(r.duty, 3)
        info["workload"] = C.workload_text(self.cfg)
        info["busy_share"] = self.busy_share(info["vectors"])
        self.prepared = True
        return info

    def _pred_cycles(self, cyc: dict) -> list[float]:
        """Accelerator cycles of each burst of the main workload, from per-kind cycle sums over the loaded vectors."""
        return [r * sum(cyc[k] for k, bit, _ in C.WORKLOAD_KINDS if m & bit) for r, m in self.segments]

    def use_set(self, k: int, ms) -> bool:
        """Load the pool set (key k, vectors ms) onto the board unless it is already there (DESIGN.md, D4). The burst
        lengths for "during" timing are scaled from prepare()'s measured burst by the golden run's cycle counts.
        Returns True if anything was loaded."""
        ms = tuple(ms)
        if self.pool is None or (k, ms) == self.cur_set:
            return False
        cyc = self.pool.cycles(self.gk, k, ms)
        if cyc is None:
            raise PoolError(f"no golden run for pool set k{k} {ms} ({self.gk}): run `fi.py pool --golden` first")
        keys, vecs = self.pool.vector_set(k, ms)
        force = self.cur_set is None
        self.cur_set = None                    # unknown until every load is acknowledged
        if force or keys is not self.keys:
            self.board.load_keys(keys)
        for i, v in enumerate(vecs):
            self.board.load_vector(i, v)
        self.keys, self.vectors, self.cur_set = keys, vecs, (k, ms)
        if self._cal is not None:
            seg0, pred0 = self._cal
            self.seg_s = [s * p / q if q else s for s, p, q in zip(seg0, self._pred_cycles(cyc), pred0)]
            self.burst_s = sum(self.seg_s)
        return True

    def busy_share(self, vectors: list[dict]) -> dict:
        """Share of the accelerator's busy time per kind of the main workload, from the single ops of the golden check
        (equal counts are not equal time: a sign takes several verifies' time)."""
        c = C.workload_counts(self.cfg)
        nv = len(self.vectors)
        t = {"signs": sum(v["sign_cycles"] for v in vectors) * c["signs"] / nv,
             "verifies": sum(v["verify_cycles"] for v in vectors) * c["verifies"] / nv,
             "negatives": sum(v["neg_cycles"] for v in vectors) * c["negatives"] / nv}
        tot = sum(t.values()) or 1
        return {k: round(x / tot, 3) for k, x in t.items()}

    def seg_flags(self, mask: int) -> int:
        # only a burst with signs captures the first wrong signature (a verify-only workload asks for no capture)
        return self.flags if mask & OP_S else self.flags & ~BF_CAPTURE

    def seg_timeout(self, i: int) -> float:
        return max(1.0, 4 * self.seg_s[i] + 0.5)

    def during_at(self, rng: random.Random) -> float:
        """The host-side moment of a during stop (seconds after the burst's ack, into the calibrated workload), drawn so
        that the stop reaches the board inside skraft.during_window of the burst (host 3.5.3).
        The stop lands later than the host's moment: the firmware starts the burst once its ack has left the UART, so the
        host hears of the start one USB-UART latency late, and the clock-gate write then goes through gRPC, the server and
        USB-JTAG. In a during run without the lead this was 0.6-1.5 ms, about 20 % of a 5 ms burst: 12.5 % of
        its faults landed after the burst had ended, unflagged. So the moment is drawn skraft.stop_lead_ms earlier: U(max(0, lo B - lead), hi B - lead). The stop then
        lands at most at hi B and from about one latency after the start (the first ~1 ms of a burst cannot be reached
        without a firmware change). One uniform draw, as before: the random streams are unchanged. lead 0 = up to 3.5.2."""
        lo, hi = self.cfg["skraft"]["during_window"]
        lead = float(self.cfg["skraft"].get("stop_lead_ms", 0.0) or 0.0) / 1e3
        a, b = max(0.0, lo * self.burst_s - lead), hi * self.burst_s - lead
        return rng.uniform(a, max(a, b))

    def late_probe(self, out: "MainRun") -> Callable[[float], None]:
        """Host 3.5.3: the check that the stop came inside the burst, run by Skr.frozen with the clock still stopped. The
        firmware sends nothing between the burst's ack and its report (main.c handle_burst), and the stopped clock stops
        its UART too, so a byte that arrives now was sent before the stop: the burst had already ended (during-late). It
        reads after skraft.late_check_ms from the stop (the USB-UART latency timer, 1 ms, delivers what was sent before);
        the injection itself usually takes that long already. The check before the stop (MainRun.late) cannot see a
        burst that ends while the stop is on its way. A stop between the last op and the report (the key CRC check, no
        byte sent yet) is not seen; stop_lead_ms keeps the stops away from the end."""
        wait = float(self.cfg["skraft"].get("late_check_ms", 2.0) or 0.0) / 1e3

        def probe(stopped: float) -> None:
            while time.perf_counter() - stopped < wait:
                pass
            out.late_freeze = self.link.pending() > 0
        return probe

    def run_main(self, at: Optional[float] = None, frozen: Optional[Callable[[], None]] = None) -> "MainRun":
        """The main workload: its bursts back to back. at = None: no stop inside (idle timing; the caller injected before).
        at = seconds into the calibrated workload: the clock is stopped there, inside the burst that holds that moment, and
        frozen() runs (the injection); the bursts before it ran without the fault, the ones after with it in place.
        A GateError from frozen() (no injection for sure) is raised after the running burst's report is read.
        A stop is late (out.late, the row's timing "during-late") when the burst's report was there before the stop
        (late_before) or arrived while the clock was stopped (late_freeze, host 3.5.3: late_probe)."""
        w = self.cfg["workload"]
        T = time.perf_counter
        t0 = T()
        out = MainRun()
        offset, t_acc, injected = 0, 0.0, at is None
        n = len(self.segments)
        for i, (rounds, mask) in enumerate(self.segments):
            here = not injected and (at < t_acc + self.seg_s[i] or i == n - 1)
            try:
                bid, nops = self.board.burst_start(rounds, self.vec_mask, mask, self.seg_flags(mask),
                                                   w["sign_timeout_cycles"], w["verify_timeout_cycles"])
            except LinkError as e:
                if not injected:
                    raise GateError(f"the board did not start burst {i + 1}/{n} (no injection made): {e}") from e
                out.crashed, out.error = True, f"burst {i + 1}/{n} did not start: {e}"
                break
            if here:
                ack = T()
                d = max(0.0, at - t_acc)
                while T() - ack < d:
                    pass
                out.late_before = self.link.pending() > 0
                out.d_ms = round((t_acc + T() - ack) * 1e3, 3)
                out.burst = i
                skr = self.skr
                if skr is not None:
                    skr.before_thaw = self.late_probe(out)
                try:
                    frozen()
                except Exception:
                    try:  # the burst ran on: read its report so the link stays in step, then let the caller see it
                        self.board.burst_wait(bid, self.seg_timeout(i) + 1.0)
                    except LinkError:
                        pass
                    raise
                finally:
                    if skr is not None:
                        skr.before_thaw = None
                out.late = out.late_before or bool(out.late_freeze)
                injected = True
            try:
                rep = self.board.burst_wait(bid, self.seg_timeout(i) + 1.0)
            except LinkError as e:
                out.crashed, out.error = True, f"no report: {e}"
                break
            out.parts.append((offset, rep))
            offset += nops
            t_acc += self.seg_s[i]
            if rep.hang or rep.flags & RF_ABORTED:
                break  # the accelerator is stuck: the next bursts would only time out
        out.report = merge_reports(out.parts) if out.parts else None
        out.t_ms = round((T() - t0) * 1e3, 2)
        return out

    def reinit(self) -> None:
        """After a reset or a programming: keys, vectors and watchdog again (the golden values are known)."""
        self.board.hello()
        self.board.setup(self.keys, self.vectors, arm_wdt=True)

    def fresh(self, k: Optional[int] = None, ms=None) -> BurstReport:
        """The clean start of a fault (recovery.reset_before_fault; DESIGN.md, D11): the clock running, the
        firmware-forced watchdog reset, HELLO, the inputs (the pool set k, ms when given, else the vectors already
        loaded), the watchdog armed, then one check burst. Returns that burst's report (the caller wants it clean);
        raises BoardError when the board does not come back. The set is loaded once, straight after the reset: a
        reset followed by reinit() and use_set() would send the keys and vectors twice."""
        if self.skr is not None:
            self.skr.thaw()
        if self.board.reset() is None:
            raise BoardError("no boot line after RESET")
        if self.pool is not None and k is not None:
            self.board.hello()
            self.cur_set = None                 # the reset cleared the firmware's slots: load the set in full
            self.use_set(k, ms)
            if not self.board.arm_wdt():
                raise BoardError("the watchdog did not arm")
        else:
            self.reinit()
        return self.check()

    def check(self, rounds: Optional[int] = None) -> BurstReport:
        """The post-check: ONE burst of every kind of the workload, check_rounds rounds (a health check, not the
        measurement; the main workload is run_main())."""
        w = self.cfg["workload"]
        rounds = rounds or w["check_rounds"]
        bid, _ = self.board.burst_start(rounds, self.vec_mask, self.op_mask, self.flags,
                                        w["sign_timeout_cycles"], w["verify_timeout_cycles"])
        return self.board.burst_wait(bid, self.burst_timeout(rounds))

    def burst_timeout(self, rounds: int) -> float:
        """Timeout of a check burst of `rounds` rounds of every kind, scaled from the calibrated main workload."""
        main_ops = max(1, len(self.layout))
        ops = rounds * len(self.vectors) * bin(self.op_mask).count("1")
        return max(1.0, 4 * self.burst_s * ops / main_ops + 0.5)

    def close(self) -> None:
        if self.skr:
            self.skr.close()
        self.link.close()


def ref_cpu_hz() -> int:
    return 100_000_000


@dataclass
class MainRun:
    """What Rig.run_main() returns: the merged report of the main workload's bursts and how the stop went."""
    report: Optional[BurstReport] = None
    parts: list = field(default_factory=list)   # (op offset, report) per burst
    late: bool = False                          # the stop came after the burst had already finished (during-late)
    late_before: bool = False                   # ... seen before the stop: the report had already arrived
    late_freeze: Optional[bool] = None          # ... seen with the clock stopped (host 3.5.3); None = not checked
    d_ms: Optional[float] = None                # when the stop came, ms into the workload (host side: the stop
                                                # reaches the board ~0.6-1.5 ms later, Rig.during_at)

    @property
    def late_how(self) -> str:
        return "before" if self.late_before else "freeze" if self.late_freeze else ""
    burst: Optional[int] = None                 # which burst of the workload was stopped
    crashed: bool = False
    error: str = ""
    t_ms: float = 0.0


# ------------------------------------------------------------------------------------------------------------------------
class Store:
    """A campaign folder: manifest, plan, results (append + fsync), state, summary, events.log, session.log, STOP.

    New campaign folders name their files after the folder (stem "2026-11-20_1405_main": 2026-11-20_1405_main_results.csv,
    ...); folders of the pilots keep the plain names (results.csv, ...). The stem is found from the files."""

    def __init__(self, folder: Path, stem: Optional[str] = None):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stem = self._detect_stem() if stem is None else stem
        pre = f"{self.stem}_" if self.stem else ""
        self.manifest_p, self.plan_p = self.dir / f"{pre}manifest.json", self.dir / f"{pre}plan.csv"
        self.results_p, self.summary_p = self.dir / f"{pre}results.csv", self.dir / f"{pre}summary.md"
        self.state_p, self.campaign_p = self.dir / f"{pre}state.json", self.dir / f"{pre}campaign.toml"
        self.events_p = self.dir / "events.log"

    def _detect_stem(self) -> str:
        if (self.dir / "manifest.json").exists() or (self.dir / "plan.csv").exists():
            return ""
        found = sorted(self.dir.glob("*_manifest.json"))
        return found[0].name[: -len("_manifest.json")] if found else ""

    def event(self, text: str) -> None:
        with open(self.events_p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")

    def stop_requested(self) -> bool:
        return (self.dir / "STOP").exists()

    def write_plan(self, targets: list[Target], manifest: Optional[dict] = None) -> None:
        with open(self.plan_p, "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            wr.writerow(PLAN_FIELDS)
            for t in targets:
                wr.writerow(self._plan_row(t))
        if manifest is not None:
            self.write_manifest(manifest)

    def append_plan(self, targets: list[Target]) -> None:
        with open(self.plan_p, "a", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            for t in targets:
                wr.writerow(self._plan_row(t))
            f.flush()
            os.fsync(f.fileno())

    @staticmethod
    def _plan_row(t: Target) -> list:
        return [t.id, t.cls, f"{t.far:#010x}", t.word, t.bit, t.site, t.info, t.timing,
                "" if t.pair < 0 else t.pair, "" if t.observe < 0 else t.observe, "" if t.pos < 0 else t.pos]

    def plan(self) -> list[Target]:
        def num(v, d=-1):
            return int(v) if v not in (None, "") else d
        with open(self.plan_p, newline="", encoding="utf-8") as f:
            return [Target(int(r["id"]), r["cls"], int(r["far"], 16), int(r["word"]), int(r["bit"]), r["site"], r["info"],
                           r.get("timing") or "", num(r.get("pair")), num(r.get("observe")), num(r.get("pos")))
                    for r in csv.DictReader(f)]

    def write_manifest(self, manifest: dict) -> None:
        tmp = self.manifest_p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(manifest, indent=1, default=str), encoding="utf-8")
        replace_file(tmp, self.manifest_p)          # host 3.5.2: tried again while Windows says the file is in use

    def update_manifest(self, **kw) -> dict:
        m = self.manifest() if self.manifest_p.exists() else {}
        m.update(kw)
        self.write_manifest(m)
        return m

    def manifest(self) -> dict:
        return json.loads(self.manifest_p.read_text(encoding="utf-8"))

    def results(self) -> list[dict]:
        if not self.results_p.exists():
            return []
        with open(self.results_p, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def done_ids(self, max_attempts: int) -> set[int]:
        done, tries = set(), {}
        for r in self.results():
            i = int(r["id"])
            tries[i] = tries.get(i, 0) + 1
            if r["outcome"] != "INFRA" or tries[i] >= max_attempts:
                done.add(i)
        return done

    def append(self, row: dict) -> None:
        new = not self.results_p.exists()
        fields = RESULT_FIELDS
        if not new:  # keep the header the file was started with (columns added later are not written into it)
            with open(self.results_p, newline="", encoding="utf-8") as f:
                fields = next(csv.reader(f), RESULT_FIELDS) or RESULT_FIELDS
        with open(self.results_p, "a", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fields, extrasaction="ignore")
            if new:
                wr.writeheader()
            wr.writerow(row)
            f.flush()
            os.fsync(f.fileno())


# ------------------------------------------------------------------------------------------------------------------------
def design_fingerprint(src) -> dict:
    """The design the populations and results belong to: sha256 of the bitstream and the XDC, size + mtime of the .ll and
    the .ebd (hashing 700 MB takes too long). src: a Rig or a dict of the four paths."""
    paths = src.design_paths() if hasattr(src, "design_paths") else src
    out = {}
    for k, p in paths.items():
        st = Path(p).stat()
        out[k] = sha256_file(Path(p)) if k in ("bit", "xdc") else f"size {st.st_size} mtime {int(st.st_mtime)}"
    return out


def fingerprint_id(fp: dict) -> str:
    """A short id of a design fingerprint (snapshot file names, the state file, index.csv)."""
    return hashlib.sha256(json.dumps(fp, sort_keys=True).encode()).hexdigest()[:16]


# -- population snapshots: the counts of the region per design, for the offline dry run --------------------------------
def write_snapshot(cache_dir: Path, fp: dict, pblock: str, counts: dict, server: str, extra: Optional[dict] = None) -> Path:
    p = Path(cache_dir) / f"populations_{fingerprint_id(fp)}_{pblock}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    merged = {**old.get("counts", {}), **counts}
    p.write_text(json.dumps({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "design_fingerprint": fp, "pblock": pblock,
                             "server": server, "counts": merged, **(extra or {})}, indent=1), encoding="utf-8")
    return p


# The date of the population rules of a class (DESIGN.md, D10). A count written under older rules is not used.
#   ff  2026-11-20   the design flip-flops only
#       2026-12-01   ... without the FI build's instrumentation registers (hold, enable, DO_REG conversion), by the list
#                    instrumentation_ffs.tsv of scripts/check_doreg_routed.tcl (review item B01)
#   ess 2026-11-20b  without the .ll state bits (2026-11-20) and without the middle words of each frame (targets.MID_WORDS)
POP_RULES = {"ff": "2026-12-01", "ess": "2026-11-20b"}


def load_instrumentation(cfg: dict, accel: str, log: Callable[[str], None]) -> tuple[Optional[set], dict]:
    """The (site, Q net) of the accelerator's instrumentation flip-flops: the registers that the hold pass and the DO_REG
    conversion add to the FI build (scripts/bram_hold), listed by scripts/check_doreg_routed.tcl on the routed checkpoint
    as instrumentation_ffs.tsv (skraft.instrumentation). They do not exist in a deployed design, so ff leaves them out.
    Returns (keys or None, info for the manifest). A build with a hold pass but without the list stops the planning."""
    rel = cfg["skraft"].get("instrumentation", "auto")
    if not rel:
        log("  ff: no instrumentation list configured (skraft.instrumentation): only nets named bram_hold are left out")
        return None, {}
    ll_dir = C.path(cfg, "skraft", "ll").parent
    p = ll_dir / "instrumentation_ffs.tsv" if rel == "auto" else C.path(cfg, "skraft", "instrumentation")
    rpt = ll_dir / "bram_hold_pass.rpt"
    if not p.exists():
        if rpt.exists():
            raise StopRun(f"the instrumentation list {p} is missing, but the build has a hold pass ({rpt}): run "
                          f"scripts/check_doreg_routed.tcl on the routed checkpoint first (it writes the list)")
        log(f"  ff: no instrumentation list ({p.name}) and no hold-pass report: nothing more to leave out")
        return None, {}
    with open(p, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    mine = [r for r in rows if (not accel or accel in r.get("cell", "")) and r.get("site") and r.get("q_net")]
    kinds: dict[str, int] = {}
    for r in mine:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    info = {"path": str(p), "sha256": sha256_file(p), "rows": len(rows), "accelerator": len(mine), "kinds": kinds}
    return {(r["site"], r["q_net"]) for r in mine}, info


def bram_during_check(cfg: dict) -> str:
    """Block RAM at during timing needs a build in which every block-RAM port is held: the hold-pass report next to the
    .ll must say "ports skipped, DO_REG = 1: 0" (scripts/bram_hold/bram_doreg_pass.tcl, 2026-12-01). On a build with
    such ports, a read of a block-RAM content frame inside a running burst broke about 4 % of bursts by itself
    (DESIGN.md, D9); on the held build 0 of 7,999 mid-burst accesses did. Returns "" when allowed, else the reason."""
    rpt = C.path(cfg, "skraft", "ll").parent / "bram_hold_pass.rpt"
    if not rpt.exists():
        return f"no hold-pass report next to the .ll ({rpt})"
    import re
    m = re.search(r"ports skipped, DO_REG = 1:\s*(\d+)", rpt.read_text(encoding="utf-8", errors="replace"))
    if not m:
        return f"{rpt.name} has no 'ports skipped, DO_REG = 1' line"
    if int(m.group(1)):
        return f"{rpt.name}: {m.group(1)} block-RAM ports with the output register are not held (DO_REG = 1)"
    return ""


def _current_count(cls: str, c: dict) -> bool:
    """A count written by the current population rules (POP_RULES). Counts of 2026-11-20 before "rules" was written carry
    only host_raw."""
    if cls not in POP_RULES:
        return True
    return c.get("rules", "2026-11-20" if "host_raw" in c else "") == POP_RULES[cls]


def find_snapshot(cache_dir: Path, fp: dict, pblock: str, search: Iterable[Path] = ()) -> Optional[dict]:
    """Counts of the region for this design: the snapshot file, else the merged counts of every campaign manifest of the
    same design and pblock (the pilots' manifests cover the current design). None if nothing matches."""
    p = Path(cache_dir) / f"populations_{fingerprint_id(fp)}_{pblock}.json"
    snap = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    counts = {c: v for c, v in snap["counts"].items() if _current_count(c, v)} if snap else {}
    source = [str(p)] if counts else []
    for folder in search:
        for m in sorted(Path(folder).glob("*/manifest.json")) + sorted(Path(folder).glob("*/*_manifest.json")):
            try:
                man = json.loads(m.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if man.get("design_fingerprint") == fp and man.get("pblock") == pblock and man.get("counts"):
                for cls, c in man["counts"].items():
                    if cls not in counts and _current_count(cls, c):
                        counts[cls] = c
                        source.append(str(m))
    if not counts:
        return None
    return {"counts": counts, "sources": sorted(set(source)), "created": snap["created"] if snap and source else "",
            "server": snap.get("server", "") if snap and source else ""}


# -- qualification records: `fi.py selftest --qualify` -> results/qualification/<stem>/<stem>_qualify.json ---------------
def qualification_dir(results_dir: Path) -> Path:
    return Path(results_dir) / "qualification"


# The oldest host whose qualification records count (host 3.5.0): Q10 and Q12 were redefined (no decision from the
# masked block-RAM readback) and Q14 to Q17 added; a record of an earlier host says nothing about them.
MIN_QUALIFY_HOST = (3, 5, 0)
# Host 3.5.3: the tests that stop the clock inside a running burst (Q4, Q12, Q13, the during cells of Q14, Q16's during
# faults) count only from host 3.5.3, whose stop reaches the board inside the burst (Rig.during_at, Rig.late_probe); with
# 3.5.1, about 13 % of their in-burst stops came after the burst. So does a campaign folder with during targets
# (cli._campaign_folder): the seed-42 during_all of host 3.5.1 is superseded, its idle_all is not.
MIN_HOST_DURING = (3, 5, 3)
DURING_TESTS = ("Q4", "Q12", "Q13", "Q14", "Q16")


def min_host(test: str) -> tuple:
    """The oldest host whose record of this qualification test counts."""
    return MIN_HOST_DURING if test in DURING_TESTS else MIN_QUALIFY_HOST


def _version(s: str) -> tuple:
    out = []
    for x in str(s).split("."):
        digits = "".join(ch for ch in x if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def find_qualification(results_dir: Path, fp: dict, server: str = "") -> Optional[dict]:
    """The qualification of this design: for every test the result of the latest record of the same design fingerprint,
    made by host 3.5.0 or later (MIN_QUALIFY_HOST; the in-burst tests DURING_TESTS by host 3.5.3 or later), and, when
    `server` is given (a campaign session, host 3.4.0), of the same SK-RAFT server version: a new server version is
    qualified again (Q13 tests the server's own flip-flop injection, Q10 and Q16 its block-RAM injection).
    Returns {"tests": {name: {pass, date, source}}, "sources": [...]} or None."""
    tests: dict[str, dict] = {}
    sources = []
    for p in sorted(qualification_dir(results_dir).glob("*/*_qualify.json")):  # stems start with the date: oldest first
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if rec.get("design_fingerprint") != fp:
            continue
        if server and rec.get("server") != server:
            continue
        host = _version(rec.get("host", "0"))
        if host < MIN_QUALIFY_HOST:
            continue
        if rec.get("smoke"):           # a smoke test (fi.py sequence --smoke) qualifies nothing, wherever it lies
            continue
        used = False
        for name, r in rec.get("tests", {}).items():
            if isinstance(r, dict) and "pass" in r and host >= min_host(name):
                tests[name] = {"pass": bool(r["pass"]), "date": rec.get("created", ""), "source": str(p)}
                used = True
        if used:
            sources.append(str(p))
    return {"tests": tests, "sources": sources} if tests else None


def apply_qualification(state: CampaignState, qual: Optional[dict], design_id: str) -> None:
    """Put a design's qualification records into a campaign's state (the latest record of each test wins). What an
    earlier session put there goes: it may come from another server version (host 3.5.0)."""
    state.d["qualified"] = {}
    for name, q in (qual or {}).get("tests", {}).items():
        state.d["qualified"][name] = {"pass": q["pass"], "date": q["date"], "fingerprint": design_id,
                                      "source": q["source"]}
    state.save()


# The tests every campaign needs (host 3.5.0, campaign.require_qualification); required_tests adds those of its classes
# and timings. Q9 (timing) and Q11 (the no-injection run) gate nothing.
COMMON_TESTS = ("Q0", "Q1", "Q2", "Q3", "Q5", "Q6", "Q7", "Q8", "Q15", "Q16", "Q17")
Q14_SCOPE = {("ess", "idle"), ("ess", "during"), ("lutram", "idle"), ("lutram", "during"), ("ff", "idle"),
             ("bram", "idle")}


def required_tests(cells: Iterable[tuple[str, str]], cfg: dict) -> list[str]:
    """The qualification tests a campaign with these (class, timing) cells needs: COMMON_TESTS, Q4 for any during
    target, Q10 for block RAM, Q12 for block RAM at during, Q13 for flip-flops at during (not in the double_flip control,
    which measures what Q13 tests), Q14 for the cells it covers."""
    cells = set(cells)
    req = set(COMMON_TESTS)
    if any(tm == "during" for _, tm in cells):
        req.add("Q4")
    if any(c == "bram" for c, _ in cells):
        req.add("Q10")
    if ("bram", "during") in cells:
        req.add("Q12")
    if ("ff", "during") in cells and C.injection(cfg) != "double_flip":
        req.add("Q13")
    if cells & Q14_SCOPE:
        req.add("Q14")
    return sorted(req, key=lambda k: int(k[1:]))


def spec_cells(specs: dict) -> set[tuple[str, str]]:
    """(class, timing) of a campaign file's active classes (config.class_specs)."""
    out = set()
    for cls, s in specs.items():
        if s.get("mode") == "off":
            continue
        for tm in (("idle", "during") if s["timing"] == "both" else (s["timing"],)):
            out.add((cls, tm))
    return out


def qualification_missing(passed: Callable[[str], Optional[bool]], cells, cfg: dict) -> list[str]:
    """The required tests (required_tests) that have not passed: "Q16 FAIL" or "Q17 not run". passed(name) is True,
    False, or None when there is no record of that test."""
    out = []
    for name in required_tests(cells, cfg):
        v = passed(name)
        if v is None:
            out.append(f"{name} not run")
        elif not v:
            out.append(f"{name} FAIL")
    return out


def qualification_line(qual: Optional[dict]) -> str:
    if not qual:
        return "none for this design (fi.py selftest --qualify)"
    t = qual["tests"]
    order = sorted(t, key=lambda k: int(k[1:]) if k[1:].isdigit() else 99)
    return ", ".join(f"{k} {'pass' if t[k]['pass'] else 'FAIL'}" for k in order) + \
        f"  (latest {max(v['date'] for v in t.values())})"


# -- planning ------------------------------------------------------------------------------------------------------------
def build_populations(rig: Rig, classes: Iterable[str], cache_dir: Path) -> tuple[Populations, dict]:
    """The populations of the region (checked against the server's counts, Q8). Returns (populations, counts)."""
    skr, log = rig.skr, rig.log
    classes = list(classes)
    pb = rig.cfg["skraft"]["pblock"]
    log(f"populations: region {pb}; reading the .ll index")
    ll = LL.load(C.path(rig.cfg, "skraft", "ll"), cache_dir, log)
    region = skr.pblock_fars(pb)
    masks = None
    if "ess" in classes:
        masks = skr.essential_masks()
        if not any(any(w) for w in masks.values()):
            log("  the server's essential masks carry no bit: reading the .ebd")
            masks = ebd_masks(C.path(rig.cfg, "skraft", "ebd"), skr.far_list, log)
    accel = rig.cfg["skraft"].get("accel_hier", "")
    if "ff" in classes:
        instr, instr_info = load_instrumentation(rig.cfg, accel, log)
    else:
        # Populations builds every class, ff included, also when ff is not drawn (a top-up of ess or bram). Give it the
        # same list, so that every population of a campaign has the same ff (review S13, 2026-12-03: the top-up of
        # 2026-12-03_0854_during_all logged an unused ff of 170,097). Not drawing ff, a missing list does not stop.
        try:
            instr, instr_info = load_instrumentation(rig.cfg, accel, lambda s: None)
        except StopRun:
            instr, instr_info = None, {}
    pops = Populations(ll, region, masks, log, accel, instrumentation=instr)
    if "ff" in classes and instr is not None and pops.excluded["ff_instrumentation"] != len(instr):
        # every listed register is a flip-flop of this .ll, or the list belongs to another build
        raise StopRun(f"the instrumentation list matches {pops.excluded['ff_instrumentation']:,} of its "
                      f"{len(instr):,} accelerator flip-flops in the .ll: it is not from this build "
                      f"({instr_info.get('path')}); run scripts/check_doreg_routed.tcl on this build's routed checkpoint")
    counts = {}
    for cls in classes:
        host, raw = pops.count(cls), pops.raw_count(cls)
        try:
            server = skr.bit_count(cls, pb)
        except Exception as e:  # noqa: BLE001
            server = f"error: {e}"
        counts[cls] = {"host": host, "host_raw": raw, "server": server,
                       **({"rules": POP_RULES[cls]} if cls in POP_RULES else {})}
        if cls == "ff" and instr_info:
            counts[cls]["instrumentation"] = instr_info
        drawn = f"   drawn from {host:,}" if host != raw else ""
        log(f"  {cls:10s} host {raw:>12,}   server {server!s:>12}{drawn}")
        # Q8: the server counts before the exclusions (ess: every essential bit; ff: every latch, or only the slice
        # flip-flops, as servers have done both)
        refs = (raw, len(pops.ff_slice)) if cls == "ff" else (raw,)
        if isinstance(server, int) and server and min(abs(r - server) for r in refs) / server > 0.02:
            raise StopRun(f"population of {cls}: host {raw} vs server {server} differ by more than 2 %: the region or the "
                          f".ll parsing is wrong; not drawing")
    return pops, counts


def full_specs(spec: dict, cfg: dict) -> dict:
    """Full class specs (config.class_specs) as they are, or the short form {cls: count | "all"} of the rig checks
    (runs/*) -> full specs at the configured timing, observer at its default."""
    if spec and all(isinstance(v, dict) and "mode" in v for v in spec.values()):
        return spec
    t = C.campaign_timing(cfg)
    return {cls: ({"mode": "all", "timing": t} if v == "all" else {"mode": "count", "count": int(v), "timing": t})
            for cls, v in spec.items()}


def _draw_opts(s: dict) -> dict:
    return {"timing": s.get("timing", ""), **({"observe": s["observe"]} if "observe" in s else {})}


def plan_campaign(rig: Rig, store: Store, spec: dict, seed: int, order: str, cache_dir: Path) -> list[Target]:
    """Populations of the region (checked against the server's counts), the sample size of each class, seeded draws,
    plan.csv + manifest (sizing per class) + a population snapshot for the offline dry run."""
    log = rig.log
    specs = full_specs(spec, rig.cfg)
    active = {c: s for c, s in specs.items() if s["mode"] != "off"}
    if "bram" in active and (active["bram"].get("timing") or C.campaign_timing(rig.cfg)) in ("during", "both"):
        why = bram_during_check(rig.cfg)
        if why:
            raise StopRun(f"block RAM at during timing needs a build with every block-RAM port held: {why}")
    pops, counts = build_populations(rig, active, cache_dir)
    sizing, draw_spec = {}, {}
    for cls, s in active.items():
        r = resolve(s, counts[cls]["host"], s.get("timing") or C.campaign_timing(rig.cfg))
        r.update(timing=s.get("timing", ""), sub_seed=sub_seed(seed, cls), N_server=counts[cls]["server"])
        for k in ("margin", "confidence", "p") if s["mode"] == "formula" else ():
            r[k] = s[k]
        for k in ("percent", "count"):
            if k in s:
                r[k] = s[k]
        r["n_drawn"] = r["n"]
        sizing[cls] = r
        log(f"  {cls:10s} {s['mode']:8s} timing {r['timing'] or '-':6s} n {r['n']:,} of {counts[cls]['host']:,}"
            + (f"  ({r['note']})" if r.get("note") else ""))
        draw_spec[cls] = {"n": r["n"], **_draw_opts(s)}
    targets = pops.draw(draw_spec, seed, 0, order)
    fp = design_fingerprint(rig)
    pb = rig.cfg["skraft"]["pblock"]
    old = store.manifest() if store.manifest_p.exists() else {}
    manifest = {
        **old,
        "created": old.get("created") or time.strftime("%Y-%m-%d %H:%M:%S"),
        "planned": time.strftime("%Y-%m-%d %H:%M:%S"), "seed": seed, "classes": specs, "order": order,
        "pblock": pb, "counts": counts, "sizing": sizing, "excluded": pops.excluded, "server": rig.skr.version,
        "design": {k: str(p) for k, p in rig.design_paths().items()},
        "design_fingerprint": fp, "design_id": fingerprint_id(fp),
        "config": old.get("config") or rig.cfg, "vectors": [v.to_json() for v in rig.vectors],
    }
    if rig.pool is not None:   # the vectors above are only the first set; each fault's set is in results.csv `inputs`
        manifest["pool"] = {"path": str(rig.pool.path), "digest": rig.pool.digest(), "shape": list(rig.pool.shape),
                            "seed": rig.pool.seed, "golden_key": rig.gk}
    store.write_plan(targets, manifest)
    try:
        write_snapshot(cache_dir, fp, pb, counts, rig.skr.version, {"excluded": pops.excluded})
    except OSError as e:
        log(f"  population snapshot not written: {e}")
    store.event(f"PLAN {len(targets)} targets " + " ".join(f"{c}={z['n']}" for c, z in sizing.items()) + f" seed {seed}")
    log(f"plan: {len(targets)} targets written to {store.plan_p}")
    return targets


def topup_plan(rig: Rig, store: Store, need: dict, cache_dir: Path) -> list[Target]:
    """Draw need[cls] more draws of each class from the same seeded streams (after the ones already drawn) and append
    them to the plan. A draw of a timing-"both" class is two targets."""
    m = store.manifest()
    plan = store.plan()
    next_id = max((t.id for t in plan), default=-1) + 1
    pops, _ = build_populations(rig, list(need), cache_dir)
    out = []
    sizing = m.get("sizing", {})
    specs = full_specs(m.get("classes", {}), rig.cfg)
    for cls, k in need.items():
        start = max((t.pos for t in plan if t.cls == cls), default=sizing.get(cls, {}).get("n_drawn", 0) - 1) + 1
        got, next_id = pops.draw_class(cls, _draw_opts(specs[cls]), m["seed"], start, start + k, next_id)
        out += got
        if cls in sizing:
            sizing[cls]["n_drawn"] = start + len({t.pos for t in got})
    if out:
        store.append_plan(out)
        store.update_manifest(sizing=sizing)
    return out


# ------------------------------------------------------------------------------------------------------------------------
class Runner:
    """The per-fault loop. Each target carries its timing (idle / during) and observer choice from the plan; the state
    file (state.py) carries the fault in flight, the reprogram budget, the audits and the qualification across sessions."""

    def __init__(self, rig: Rig, store: Store, timing: str, log: Callable[[str], None] = print,
                 state: Optional[CampaignState] = None, cache_dir: Optional[Path] = None):
        self.rig, self.store, self.timing, self.log = rig, store, timing, log
        self.cfg = rig.cfg
        self.seed = int(self.cfg["campaign"]["seed"])
        self.programs_used = 0          # this session
        fp = store.manifest().get("design_id", "") if store.manifest_p.exists() else ""
        self.state = state or CampaignState.load_or_rebuild(store, fp)
        self.cache_dir = cache_dir
        self.audit: Optional[Audit] = None
        self.last_id: Optional[int] = None

    # -- one fault -------------------------------------------------------------------------------------------------
    def observe_on(self, t: Target) -> bool:
        obs = self.rig.observer
        if obs is None or t.observe == 0 or t.cls == "bram":
            # block RAM never (host 3.5.0): its content readback is masked since SK-RAFT 1.0.5 (_repair), so a read says
            # nothing about the flip; a plan of an earlier host may still carry observe = 1 for it
            return False
        if t.observe == 1:      # chosen per class in the campaign file: on, whatever the observer's defaults say
            return True
        return obs.enabled_for(t.cls)

    def run_fault(self, t: Target, attempt: int) -> dict:
        rig, skr, board = self.rig, self.rig.skr, self.rig.board
        w = self.cfg["workload"]
        timing = t.timing or self.timing
        during = timing == "during"
        # Reads at during timing (DESIGN.md, D9). ess and lutram: the observer reads the column before the burst and
        # after it, never inside it (configuration-column reads inside a burst were never tested; a configuration bit
        # keeps its flip, so the read after the burst still shows it). bram: never observed (host 3.5.0: the server
        # masks block-RAM content readback); at during the injection alone runs inside the freeze, and the planner
        # refuses bram at during on a build with unheld ports (bram_during_check). A flip-flop capture cannot move out
        # of the freeze, so it is off at during (config.class_specs refuses an ff observer at during).
        # The in-burst control (campaign.injection = "double_flip"): the bit is flipped and flipped back in the same
        # stop, so no fault stays in the design; a capture would see nothing, so the observer is off.
        double = C.injection(self.cfg) == "double_flip"
        obs_on = self.observe_on(t) and not (during and t.cls == "ff") and not double
        obs_in_freeze = obs_on and not during
        rng = random.Random(sub_seed(self.seed, "fault", t.id, attempt))  # the same choices after a resume
        row = {"id": t.id, "cls": t.cls, "far": f"{t.far:#010x}", "word": t.word, "bit": t.bit, "site": t.site,
               "info": t.info, "attempt": attempt, "timing": timing, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
               "campaign": self.store.stem, "pair": "" if t.pair < 0 else t.pair,
               "injection": "double_flip" if double else "flip"}
        k = ms = None
        if rig.pool is not None:
            # this fault's own inputs (DESIGN.md, D4), drawn from the TARGET (class, frame, word, bit), not its plan id:
            # the same bit gets the same key and messages in idle_all and during_all (same seed, different plan sizes,
            # so different ids), at both timings of a pair, and in every attempt
            k, ms = rig.pool.draw(self.seed, input_ident(t), len(rig.vectors))
            row["inputs"] = f"k{k}:" + ".".join(map(str, ms))
        if C.reset_before_fault(self.cfg):
            # D11: every fault starts from a reset board that has just run one clean burst with the fault's own inputs,
            # so no state of an earlier fault (one whose post-check was clean) reaches this one
            t_pre = time.perf_counter()
            row["pre"] = self._fresh(t, k, ms)
            row["t_pre_ms"] = round((time.perf_counter() - t_pre) * 1e3, 1)
        elif k is not None:
            self._use_set(k, ms)
        T = time.perf_counter
        t_start = T()
        lines0 = rig.link.parser.n_lines  # a watchdog reboot during the burst prints BOOT while we wait for the report
        tm = {"gate": 0.0, "inject": 0.0, "obs": 0.0}
        obs = before_area = None
        main: Optional[BurstReport] = None
        crashed = infra = False
        error = ""
        def inject() -> None:
            tm["inject"] = skr.inject_at(t.far, t.word, t.bit, t.cls)
            if double:   # the same call once more, with the clock still stopped: the bit is back to its value
                tm["inject"] += skr.inject_at(t.far, t.word, t.bit, t.cls)

        def frozen_step() -> None:
            nonlocal obs, before_area
            g = T()
            with skr.frozen():
                tm["gate"] = (T() - g) * 1e3
                if obs_in_freeze:
                    obs, before_area = rig.observer.observe(t.cls, t.key(), inject)
                    tm["obs"] = obs.read_ms - tm["inject"]
                else:
                    inject()

        def read_area():   # during timing: the observer's read, outside the running burst
            r = T()
            with skr.frozen():
                got = rig.observer.read(t.cls, t.far)
            tm["obs"] += (T() - r) * 1e3
            return got

        infra_types = (GateError, getattr(getattr(skr, "_sk", None), "SkraftError", GateError))
        area = ""
        try:
            # the main workload (Rig.run_main): one burst
            if during:
                if obs_on and not obs_in_freeze:
                    before_area, area = read_area()
                # host 3.5.3: drawn stop_lead_ms early, so that the stop reaches the board inside the window (during_at);
                # burst_pred_ms = the burst this fault's inputs take (golden cycles), for the check of S01 afterwards
                row["burst_pred_ms"] = round(rig.burst_s * 1e3, 3)
                mr = rig.run_main(at=rig.during_at(rng), frozen=frozen_step)
                if mr.late:
                    row["timing"] = "during-late"
                row["late"] = mr.late_how
                row["d_ms"] = mr.d_ms
            else:
                frozen_step()
                mr = rig.run_main()
            main, crashed, error = mr.report, mr.crashed, mr.error
            row["t_main_ms"] = mr.t_ms
        except infra_types as e:  # SK-RAFT / gate errors: whether the flip happened is unknown
            infra, error = True, f"{type(e).__name__}: {e}"
            try:
                skr.thaw()
            except Exception as e2:  # noqa: BLE001
                error += f"; thaw failed: {e2}"

        if during and obs_on and not obs_in_freeze and before_area is not None and not infra:
            # the flip as the burst left it: a configuration bit keeps it, so SEEN means the flip took
            try:
                after_area, _ = read_area()
                obs = judge(before_area, after_area, t.key(), None, area)
            except infra_types as e:   # the flip stays judged as unknown; the ess flip-back below does not need it
                error = "; ".join(x for x in (error, f"observer after the burst: {type(e).__name__}: {e}") if x)
        if main is not None:
            row.update(n_ops=main.n_done, n_fail=main.n_fail, first_fail=main.first_fail, last_fail=main.last_fail,
                       flags=" ".join(main.flag_names()), burst_ms=round(main.total_cycles / 1e5, 3))
            if main.capture_op is not None:
                cap = board.get_sig()
                if cap:
                    v = rig.vectors[cap[1]]
                    row["sig_verifies"] = int(ref.verify(rig.keys.pk, v.msg, v.ctx, cap[2]))
        if obs is not None:
            row.update(obs=obs.verdict, obs_before=obs.before, obs_after=obs.after, obs_other=obs.other_str(),
                       obs_n_other=obs.n_other)

        # ---- repair, post-check, recovery ------------------------------------------------------------------------
        repair, recovery, boot = "none", "", ""
        needs_reset = crashed or (main is not None and main.hang)
        try:
            if not infra and (not needs_reset or t.cls in KEEPS_FLIP):
                # a flip that survives a reset is undone also after a hang or a crash: the reset cannot remove it
                repair = self._repair(t, obs, before_area, row)
            # A flip-back that did not take (the column reads differently from before the flip): a reset cannot remove
            # it. Block RAM is never judged here: its readback is masked (_repair).
            unrestored = repair == "flipback" and t.cls != "bram" and \
                (row.get("restored") == 0 or row.get("restore_other", 0) > 0)
            post = None
            if needs_reset:
                b = board.wait_boot(0.3, since=lines0)
                boot = b.cause if b else ""
            else:
                try:
                    post = rig.check()
                except LinkError:
                    needs_reset = True
            post_clean = post.clean if post is not None else None
            if infra and t.cls in KEEPS_FLIP:
                # The flip may or may not be in place: a flip-back could CREATE one, so reprogram. Block RAM too: the
                # audit cannot see a leftover content flip.
                recovery = self.recover(t, None, booted=bool(boot), rungs=["program"])
            elif unrestored:
                # ess: write the column back as read before the flip (then reset and check); lutram (only where the
                # observer can read it, as the simulated board): programming. Not "wdt": a reboot does not remove it.
                recovery = self.recover(t, before_area, rungs=["frame", "program"] if t.cls == "ess" else ["program"])
            elif needs_reset or (post is not None and not post.clean):
                recovery = self.recover(t, before_area, booted=bool(boot))
            if t.cls == "lutram" and not infra and repair == "none" and recovery != "program" \
                    and self.cfg["recovery"].get("lutram_flipback"):
                # The SK-RAFT client's own campaign (application_examples/test_neo_hardened, run_injection.py) flips the
                # injected bit back after each run, so that faults do not stay in the device (manual 1.3, section 5.4).
                # Readback cannot see LUT-RAM, so the flip-back is blind; it comes after the post-check, so it cannot
                # change this fault's outcome, and the next fault's reset and check burst (D11) would show any effect of
                # it. Not after an infra injection (the flip may not have happened), not when the repair step already
                # flipped it back (an observer that can read LUT-RAM, as the simulated board), nor after a programming
                # (which has restored the LUT-RAM already).
                try:
                    with skr.frozen():
                        skr.inject_at(t.far, t.word, t.bit, t.cls)
                    repair = "flipback-after"
                except infra_types as e:   # the bit's state is unknown now: only a programming restores it
                    error = "; ".join(x for x in (error, f"LUT-RAM flip-back: {type(e).__name__}: {e}") if x)
                    recovery = self.recover(t, None, rungs=["program"])
        except RecoveryFailed as e:
            row.update(error=(error + f"; recovery failed: {e}").strip("; "))
            fin = self._finish(row, main, infra, crashed, False, repair, "FAILED", boot, tm, t_start)
            self.store.append(fin)
            self.state.record(fin)
            raise StopRun(f"recovery failed after target {t.id}: {e}")
        if needs_reset:
            post_clean = None
        row["error"] = error
        return self._finish(row, main, infra, crashed, post_clean, repair, recovery, boot, tm, t_start)

    def _finish(self, row, main, infra, crashed, post_clean, repair, recovery, boot, tm, t_start) -> dict:
        c = classify(main, infra=infra, crashed=crashed, post_clean=post_clean, layout=self.rig.layout)
        row.update(c)
        row.update(repair=repair, recovery=recovery, boot=boot, t_gate_ms=round(tm["gate"], 2),
                   t_inject_ms=round(tm["inject"], 2), t_obs_ms=round(tm["obs"], 1),
                   t_total_ms=round((time.perf_counter() - t_start) * 1e3, 1))
        return row

    def _use_set(self, k: int, ms) -> None:
        """Load the fault's inputs before the injection; after a UART failure reset the board once and try again (a
        second failure ends the run, resumable)."""
        try:
            self.rig.use_set(k, ms)
        except (LinkError, BoardError) as e:
            self.log(f"  loading inputs k{k} {tuple(ms)}: {type(e).__name__}: {e}; reset and once more")
            self.rig.board.reset()
            self.rig.cur_set = None
            try:
                self.rig.reinit()
                self.rig.use_set(k, ms)
            except (LinkError, BoardError) as e2:
                raise StopRun(f"inputs k{k} {tuple(ms)} could not be loaded: {e2}") from e2

    def _fresh(self, t: Target, k: Optional[int], ms) -> str:
        """recovery.reset_before_fault (DESIGN.md, D11): reset, inputs and one clean check burst before the injection.
        A second try after a failure (a UART hiccup); then the ladder's last rung (programming) and once more. A board
        that still does not come back clean ends the run (resumable) before anything was injected: the fault is then
        not in flight, so a resume runs it as a first attempt rather than writing an INFRA row for it."""
        for i in range(2):
            try:
                if self.rig.fresh(k, ms).clean:
                    return "reset" if i == 0 else "reset x2"
                why = "the check burst after the reset was not clean"
            except (LinkError, BoardError) as e:
                why = f"{type(e).__name__}: {e}"
            self.log(f"  reset before #{t.id}: {why}")
            self.store.event(f"PRE reset before target {t.id} failed: {why}")
        try:
            self.recover(t, None, rungs=["program"])
            if self.rig.fresh(k, ms).clean:
                return "reset+program"
            why = "the check burst after programming and a reset was not clean"
        except (RecoveryFailed, LinkError, BoardError) as e:
            why = f"{type(e).__name__}: {e}"
        self.state.d["inflight"] = None
        self.state.save()
        raise StopRun(f"the board did not come back clean before target {t.id}: {why}")

    def _repair(self, t: Target, obs, before_area, row) -> str:
        skr, observer = self.rig.skr, self.rig.observer
        if t.cls == "ess":
            with skr.frozen():
                skr.inject_at(t.far, t.word, t.bit, t.cls)
                if obs is not None and before_area is not None:
                    back, n_other = observer.restored(t.cls, t.key(), before_area)
                    if back is not None:
                        row["restored"] = int(back)
                        row["restore_other"] = n_other
            return "flipback"
        if t.cls == "bram":
            # One blind flip-back, always (host 3.5.0). Nothing is decided from a block-RAM readback: SK-RAFT 1.0.5 and
            # later mask block-RAM content readback (on 1.0.11 the first read of a column returns zeros, so a table bit
            # that holds 1 reads 0, and after an inject_at the column reads one frame repeated in all minors). Up to host
            # 3.4.1 the flip-back depended on such reads, and on 1.0.11 that left twiddle bits flipped: every later
            # signing failed until reprogramming. A constant table keeps the
            # flip, so the flip-back removes it; a FIFO or working-array word the design rewrote during the burst gets a
            # flip in stale data, which is harmless: such words are written before they are read, and the next fault's reset and check burst (D11) would show it otherwise. That
            # one inject_at restores the bit is proven by qualification Q10 (a twiddle-bit flip fails every burst, also
            # after a reset, until one flip-back) and Q16 (the campaign's own sequence), not by a readback.
            with skr.frozen():
                skr.inject_at(t.far, t.word, t.bit, t.cls)
            return "flipback"
        if t.cls == "lutram":
            # Unchanged from host 3.4.1 (LUT-RAM lives in configuration frames, whose readback Q15 checks): only a flip
            # the observer saw is undone here. On the board readback cannot see LUT-RAM content, so before == after and
            # the repair is "none"; recovery.lutram_flipback then flips it back blind after the post-check.
            if obs is None or obs.after is None or obs.before == obs.after:
                return "none"
            with skr.frozen():
                now = self._read_bit(t)
                if now == obs.after:
                    row["persisted"] = 1
                    skr.inject_at(t.far, t.word, t.bit, t.cls)
                    row["restored"] = int(self._read_bit(t) == obs.before)
                    return "flipback"
            row["persisted"] = 0
            return "none"
        return "none"

    def _read_bit(self, t: Target) -> int:
        """One configuration bit (never block-RAM content: the server masks it)."""
        fr = self.rig.skr.read_range(t.far, t.far).get(t.far)
        return (fr[t.word] >> t.bit) & 1 if fr is not None else -1

    # -- recovery ----------------------------------------------------------------------------------------------------
    def recover(self, t: Optional[Target], before_area, booted: bool = False,
                rungs: Optional[list[str]] = None) -> str:
        """The ladder reset -> frame -> program (recovery.rungs). No server scrub: server 1.0.3's essential scrub wiped
        the design with and without the readback files (runs/scrub_msd, 2026-11-19)."""
        rig, skr, board, log = self.rig, self.rig.skr, self.rig.board, self.log
        rec = self.cfg["recovery"]
        rungs = rungs or rec["rungs"]
        if booted:
            try:
                rig.reinit()
                if rig.check().clean:
                    return "wdt"
            except (LinkError, BoardError):
                pass
        for rung in rungs:
            try:
                if rung == "reset":
                    skr.thaw()
                    if board.reset() is None:
                        log("  recovery: no boot line after RESET")
                        continue
                elif rung == "frame":
                    if not before_area or t is None or t.cls == "ff":  # an ff 'before' is a full capture: never write it
                        continue
                    # configuration frames only, never block-RAM content: a bram area has none, and the rung would only
                    # repeat the reset (2026-11-20_1841_idle_all, #186629)
                    cfg_frames = {far: words for far, words in before_area.items() if far >> 23 & 7 == 0}
                    if not cfg_frames:
                        continue
                    with skr.frozen():
                        for far, words in cfg_frames.items():
                            skr.write_frame(far, list(words))
                    board.reset()
                elif rung == "program":
                    total = int(rec.get("max_programs_total", 0) or 0)
                    if self.programs_used >= rec["max_programs"]:
                        raise RecoveryFailed("reprogram budget of this session used up")
                    if total and self.state.d["programs_used"] >= total:
                        raise RecoveryFailed(f"reprogram budget of the campaign ({total}) used up")
                    self.programs_used += 1
                    self.state.use_program()
                    self.store.event(f"PROGRAM after target {t.id if t else '-'}")
                    since = rig.link.parser.n_lines
                    skr.program()
                    board.wait_boot(3.0, since)
                rig.reinit()
                if rig.check().clean:
                    self.store.event(f"RECOVERED {rung} target {t.id if t else '-'}")
                    return rung
            except self._rig_errors() as e:
                # An SK-RAFT error fails this rung only, so the next rung still runs.
                log(f"  recovery rung {rung}: {type(e).__name__}: {e}")
        raise RecoveryFailed("every rung failed")

    # -- the clean-state audit -----------------------------------------------------------------------------------------
    def audit_every(self) -> int:
        return int(self.cfg["campaign"].get("audit_every", 0) or 0)

    def _rig_errors(self) -> tuple:
        """The errors of the rig (gate, UART, board, SK-RAFT) that end one step (an audit, a recovery rung) but not the run."""
        return (GateError, LinkError, BoardError, getattr(getattr(self.rig.skr, "_sk", None), "SkraftError", GateError))

    def start_audit(self) -> None:
        if self.audit_every() <= 0 or self.audit is not None:
            return
        mask = None
        try:
            ll = LL.load(C.path(self.cfg, "skraft", "ll"), self.cache_dir or Path(C.HOST / ".cache"), self.log)
            mask = state_mask(ll)
        except (OSError, ValueError) as e:
            self.log(f"audit: no .ll index ({e}): flip-flop and LUT-RAM bits are not masked, expect false alarms")
        audit = Audit(self.rig.skr, self.log, mask)
        try:
            audit.golden(between=lambda: self.rig.check())
        except self._rig_errors() as e:  # no golden, no audit this session: say so, do not stop the campaign
            self.log(f"audit: golden read failed ({type(e).__name__}: {e}); no audits in this session")
            self.store.event(f"AUDIT golden failed: {e}")
            try:
                self.rig.skr.thaw()
            except Exception:  # noqa: BLE001
                pass
            return
        self.audit = audit
        self.store.event(f"AUDIT golden {len(audit.golden_frames)} frames, {len(audit.noise)} noisy bits masked")

    def run_audit(self, why: str) -> bool:
        """Compare the configuration with the golden; restore and log a difference. True if it was clean."""
        if self.audit is None:
            return True
        try:
            diff = self.audit.check()
        except self._rig_errors() as e:
            self.log(f"audit ({why}) failed: {type(e).__name__}: {e}; the next one is due after {self.audit_every()} faults")
            self.store.event(f"AUDIT {why} failed: {e}")
            self.state.d["faults_since_audit"] = 0
            try:
                self.rig.skr.thaw()
            except Exception:  # noqa: BLE001
                pass
            return True
        la = self.state.d.get("last_clean_audit") or {}
        entry = {"why": why, "clean": not diff, "n_bits": len(diff), "bits": [f"{f:#x}:{w}:{b}" for f, w, b in diff[:16]],
                 "since_rows": la.get("rows", 0), "last_id": self.last_id, "read_s": round(self.audit.read_s, 1)}
        if diff:
            left = self.audit.restore(diff)
            entry["left_after_restore"] = len(left)
            self.log(f"AUDIT: {len(diff)} configuration bit(s) differ from the golden ({', '.join(entry['bits'][:4])}); "
                     f"restored, {len(left)} left; rows since the last clean audit are suspect")
            self.store.event(f"AUDIT {why}: {len(diff)} bits differ {' '.join(entry['bits'])}; restored, {len(left)} left; "
                             f"rows after {entry['since_rows']} suspect")
            try:
                self.rig.board.reset()
                self.rig.reinit()
                entry["check_clean"] = self.rig.check().clean
            except (LinkError, BoardError) as e:
                entry["check_clean"] = False
                entry["error"] = str(e)
            if left or not entry["check_clean"]:
                # the write-back did not clean the board: the next faults must not run on it
                self.log(f"AUDIT: {len(left)} bit(s) left, check clean {entry['check_clean']}: reprogramming")
                try:
                    entry["recovery"] = self.recover(None, None, rungs=["program"])
                except RecoveryFailed as e:
                    self.state.audit(entry, clean=False, last_id=self.last_id)
                    raise StopRun(f"audit ({why}): the board is not clean and could not be reprogrammed: {e}")
        self.state.audit(entry, clean=not diff, last_id=self.last_id)
        return not diff

    # -- the loop ----------------------------------------------------------------------------------------------------
    def _interrupted(self) -> None:
        """A fault cut off between its injection and its row (the session ended): count it as an INFRA attempt."""
        inf = self.state.inflight
        if not inf:
            return
        rows = [r for r in self.store.results() if int(r["id"]) == inf["id"] and int(r["attempt"]) == inf["attempt"]]
        if not rows:
            plan = {t.id: t for t in self.store.plan()}
            t = plan.get(inf["id"])
            if t is not None:
                row = {"id": t.id, "cls": t.cls, "far": f"{t.far:#010x}", "word": t.word, "bit": t.bit, "site": t.site,
                       "info": t.info, "attempt": inf["attempt"], "timing": t.timing or self.timing, "outcome": "INFRA",
                       "error": f"interrupted: the session ended during this fault (since {inf['ts']})",
                       "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "campaign": self.store.stem,
                       "pair": "" if t.pair < 0 else t.pair}
                self.store.append(row)
                self.state.record(row)
                self.store.event(f"RESUME interrupted id {t.id} attempt {inf['attempt']}: INFRA row written, it runs again")
                self.log(f"resume: fault {t.id} (attempt {inf['attempt']}) was cut off by the end of a session; it runs again")
                return
        self.state.d["inflight"] = None
        self.state.save()

    def hold_back(self, todo: list[Target]) -> tuple[list[Target], dict]:
        """Targets whose qualification has not passed for this design wait (they stay in the plan without a row):
        "during" targets need Q4 (a stop inside an operation is invisible), block-RAM targets need Q10 (a content flip
        takes effect). The qualifications come from `fi.py selftest --qualify` (or a session's qualify stage)."""
        camp = self.cfg["campaign"]
        rules = []
        if camp.get("require_q4", True) and not self.state.passed("Q4"):
            rules.append(("during targets until Q4 passes (fi.py selftest --qualify)",
                          lambda t: (t.timing or self.timing) == "during"))
        if camp.get("require_q10", True) and not self.state.passed("Q10"):
            rules.append(("bram targets until Q10 passes (fi.py selftest --qualify)", lambda t: t.cls == "bram"))
        during = lambda t: (t.timing or self.timing) == "during"   # noqa: E731
        if camp.get("require_q12", True) and not self.state.passed("Q12"):
            rules.append(("bram targets at during timing until Q12 passes (fi.py selftest --qualify)",
                          lambda t: t.cls == "bram" and during(t)))
        if camp.get("require_q13", True) and C.injection(self.cfg) != "double_flip" and not self.state.passed("Q13"):
            # the in-burst flip-flop control (double_flip) is itself the measurement of what Q13 tests
            rules.append(("ff targets at during timing until Q13 passes on this server (fi.py selftest --qualify)",
                          lambda t: t.cls == "ff" and during(t)))
        if not rules:
            return todo, {}
        keep, held = [], {}
        for t in todo:
            why = next((w for w, f in rules if f(t)), None)
            if why is None:
                keep.append(t)
            else:
                held[why] = held.get(why, 0) + 1
        if held:
            self.log("held back: " + "; ".join(f"{v:,} {k}" for k, v in held.items()))
        return keep, held

    def deficits(self) -> dict:
        """Draws still needed per class so that every class x timing has its n valid rows (sizing in the manifest)."""
        if not self.store.manifest_p.exists():
            return {}
        sizing = self.store.manifest().get("sizing", {})
        last = {}
        for r in self.store.results():
            last[int(r["id"])] = r
        need = {}
        for cls, z in sizing.items():
            n = z.get("n") or 0
            if not n or z.get("mode") == "all":
                continue
            timings = ("idle", "during") if z.get("timing") == "both" else (z.get("timing") or self.timing,)
            short = 0
            for tm in timings:
                # INFRA and multi-bit rows are not valid, so the top-up draws a replacement for each (classify.in_rates)
                valid = sum(1 for r in last.values() if r["cls"] == cls and in_rates(r) and r["timing"] == tm)
                short = max(short, n - valid)
            if short > 0:
                need[cls] = short
        return need

    def run(self, limit: Optional[int] = None, max_hours: Optional[float] = None, max_attempts: int = 3) -> dict:
        camp = self.cfg["campaign"]
        limit = limit if limit is not None else (int(camp.get("max_faults", 0) or 0) or None)
        max_hours = max_hours if max_hours is not None else (float(camp.get("max_hours", 0) or 0) or None)
        t0, n, counts = time.time(), 0, {}
        reason, done, infra_run = "", False, 0
        _keep_awake(True)
        try:
            self._interrupted()
            pool = self.rig.pool
            if pool is not None and not pool.golden_complete(self.rig.gk):
                raise StopRun(f"the input pool has no complete golden run for {self.rig.gk or 'this board'} "
                              f"({len(pool.golden.get(self.rig.gk, {}))} of {pool.shape[0] * pool.shape[1]} vectors): "
                              f"run `fi.py pool --golden` first (DESIGN.md, D7)")
            if camp.get("require_qualification", True):
                done_ids = self.store.done_ids(max_attempts)
                cells = {(t.cls, "during" if (t.timing or self.timing).startswith("during") else "idle")
                         for t in self.store.plan() if t.id not in done_ids}
                q = self.state.d["qualified"]
                missing = qualification_missing(lambda k: q[k]["pass"] if k in q else None, cells, self.cfg) \
                    if cells else []
                if missing:
                    raise StopRun("the qualification of this design on this SK-RAFT server is not complete: "
                                  + ", ".join(missing) + " (fi.py selftest --qualify; README.md; "
                                  "campaign.require_qualification = false runs without it)")
            rounds = 0
            while True:
                targets = self.store.plan()
                done_ids = self.store.done_ids(max_attempts)
                todo = [t for t in targets if t.id not in done_ids]
                todo, held = self.hold_back(todo)
                self.log(f"run: {len(targets)} planned, {len(done_ids)} done, {len(todo)} to go"
                         + (f", {sum(held.values()):,} held back" if held else ""))
                self.store.event(f"RUN start todo={len(todo)}" + (f" held={held}" if held else ""))
                if todo:
                    self.start_audit()
                for t in todo:
                    if self.store.stop_requested():
                        raise StopRun("STOP file")
                    if limit is not None and n >= limit:
                        raise StopRun(f"limit {limit}")
                    if max_hours is not None and time.time() - t0 > 3600 * max_hours:
                        raise StopRun(f"{max_hours} h")
                    attempt = self.state.tries(t.id) + 1
                    while True:
                        self.state.begin(t.id, attempt)
                        row = self.run_fault(t, attempt)
                        if n % 50 == 0 and self.rig.skr:
                            row["temp_c"] = self.rig.skr.temperature()
                        self.store.append(row)
                        self.state.record(row)
                        if row["outcome"] != "INFRA" or attempt >= max_attempts:
                            break
                        attempt += 1
                    # host 3.5.1: a rig that fails every injection (the gate, the server) stops the run instead of
                    # writing INFRA rows all night; the sequence resumes it in a new session (cli.SEQUENCE_RETRY)
                    infra_run = infra_run + 1 if row["outcome"] == "INFRA" else 0
                    if infra_run >= int(camp.get("max_infra_in_a_row", 10) or 0) > 0:
                        raise StopRun(f"INFRA in a row: {infra_run} targets, {max_attempts} attempts each (last: "
                                      f"{str(row.get('error', ''))[:200]})")
                    n += 1
                    self.last_id = t.id
                    self.state.end_fault()
                    counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
                    obs = f" obs {row.get('obs')}" if row.get("obs") else ""
                    self.log(f"[{n}/{len(todo)}] #{t.id} {t.cls:10s} {row['timing']:6s} {row['outcome']:9s} "
                             f"{row.get('pattern', '')}{obs} rec {row.get('recovery') or '-'} {row['t_total_ms']:.0f} ms")
                    if self.audit is not None and self.state.d["faults_since_audit"] >= self.audit_every():
                        self.run_audit(f"every {self.audit_every()}")
                if self.audit is not None and self.state.d["faults_since_audit"] > 0:
                    self.run_audit("end of the plan")
                if held:  # no top-up while targets wait for a qualification: they come back on --resume
                    reason = "held back: " + "; ".join(f"{k}: {v:,} targets" for k, v in held.items())
                    self.log(reason)
                    break
                need = self.deficits() if camp.get("topup", True) else {}
                if not need:
                    done = True
                    reason = "plan done"
                    break
                if rounds >= int(camp.get("topup_rounds", 3)) or self.cache_dir is None:
                    reason = f"short of n after {rounds} top-up round(s): {need}"
                    self.store.event(f"TOPUP not done: {need}")
                    done = True
                    break
                rounds += 1
                self.state.d["topup_rounds"] += 1
                added = topup_plan(self.rig, self.store, need, self.cache_dir)
                self.store.event(f"TOPUP round {rounds}: {need} -> {len(added)} targets")
                self.log(f"top-up round {rounds}: {need} -> {len(added)} new targets")
                if not added:
                    reason = f"top-up found no more targets: {need}"
                    done = True
                    break
        except StopRun as e:
            reason = str(e)
            self.store.event(f"RUN stop: {e}")
            self.log(f"stopped: {e} (resumable)")
        finally:
            _keep_awake(False)
        dt = time.time() - t0
        self.store.event(f"RUN end {n} faults in {dt:.0f} s {counts}")
        self.state.session_end(n, reason, done)
        return {"faults": n, "seconds": round(dt, 1), "per_fault_s": round(dt / n, 3) if n else None, "counts": counts,
                "stopped": not done, "reason": reason}
