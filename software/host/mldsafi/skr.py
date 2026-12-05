"""One SK-RAFT session: connect, attach, program, the clock gate, injection, readback, repair.

Built on the calls that ran on the board in the first board tests (2026-11-14)
and the client 1.0.1 source; ported to client/server 1.0.3 on 2026-11-19 (snake_case upload_design_to_server /
program_fpga; inject_at and the other design calls now check the client's record of the uploaded design, so every session
programs through program() before it injects). Server 1.0.11 with client 1.0.1 (2026-12-02): every call used here is
unchanged (the client dropped scrub and added exhaustive, excluded-location and clear-configuration calls, none used).
Facts that shape it:
  - attach takes ~5 min and programming this design ~9 min (the server parses the 623 MB .ll and the .ebd); the design
    state is lost on reconnect and the server takes one client: keep ONE session for a whole run, reprogram only as the
    last recovery rung;
  - the clock gate (BSCAN USER1, 1 bit: 1 = run) is 0 after programming; SK-RAFT's read goes through Pause-DR and never
    writes, and the enable passes two synchroniser flip-flops at 100 MHz, so the read-back right after a write is valid:
    no sleeps (the old loops slept 2 x 50 ms per freeze);
  - inject_at is ~2 ms (CRAM) / ~11 ms (FF); inject_random with options rebuilds the server's candidate list (~128 ms),
    so targets are planned on the host and replayed with inject_at;
  - full readbacks start and end with dummy frames, and a frame with the address of the one before it is a pad frame.
"""
from __future__ import annotations

import contextlib
import time
from array import array
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

CLASSES = ("ess", "ff", "lutram", "bram")


class GateError(Exception):
    """The clock gate did not reach the requested state: no injection may happen (INFRA)."""


def far_fields(far: int) -> tuple[int, int, int, int]:
    """(block type, row, column, minor) of an UltraScale frame address (UG570; the layout of the 2026-11 frame model)."""
    return (far >> 23) & 7, (far >> 17) & 63, (far >> 7) & 1023, far & 127


def frames_to_dict(frames, full_readback: bool) -> dict[int, "array"]:
    """FAR -> word values (array('I'): a full capture is 18 MB, not 150 MB as lists), without dummy and pad frames
    (the server's rule, readback_scrubbing example)."""
    out: dict[int, array] = {}
    n = len(frames)
    for i, f in enumerate(frames):
        if full_readback and (i == 0 or i == n - 1):
            continue
        if i >= 1 and frames[i - 1].far == f.far:
            continue
        if f.far not in out:
            out[f.far] = array("I", [w.value for w in f.words])
    return out


@dataclass
class Timing:
    gate_ms: float = 0.0
    inject_ms: float = 0.0


class Skr:
    def __init__(self, cfg: dict, design_paths: dict, log: Callable[[str], None] = print):
        self.cfg = cfg["skraft"]
        self.paths = design_paths
        self.log = log
        self.client = None
        self.dev = None
        self.design = None
        self._sk = None  # the skraft module
        self.far_list: list[int] = []
        self.version = ""
        self.programs = 0
        self.before_thaw: Optional[Callable[[float], None]] = None   # host 3.5.3: run_main's late probe (frozen)

    # -- session ----------------------------------------------------------------------------------------------------
    def connect(self) -> None:
        import skraft
        self._sk = skraft
        self.U1 = skraft.BscanPrimitive(1, 1)
        t = time.time()
        self.client = skraft.SkraftFpga.connect(ip=self.cfg["ip"], port=self.cfg["port"])
        self.version = str(self.client.version())
        self.log(f"SK-RAFT server {self.version}; attaching {self.cfg['serial']} (takes minutes)")
        self.dev = self.client.attach(self.cfg["serial"])
        self.log(f"attached in {time.time() - t:.0f} s")
        lat = self.cfg.get("jtag_latency_ms", -1)
        if lat is not None and lat >= 0:
            self.dev.configure_latency(int(lat))

    def close(self) -> None:
        for obj, meth in ((self.dev, "release"), (self.client, "disconnect")):
            if obj is not None:
                with contextlib.suppress(Exception):
                    getattr(obj, meth)()
        self.dev = self.client = None

    def __enter__(self) -> "Skr":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def program(self) -> float:
        """Upload (once per bitstream; the server keeps it) and program; then start the clock. Returns seconds."""
        sk = self._sk
        if self.design is None:
            p = self.paths
            # no readback files (.msd, .rbd): only the server's scrub uses them, and the host does not scrub
            self.design = sk.Design(bit=str(p["bit"]), ll=str(p["ll"]), ebd=str(p["ebd"]), xdc=str(p["xdc"]))
            t = time.time()
            self.dev.upload_design_to_server(self.design)
            self.log(f"design uploaded in {time.time() - t:.0f} s")
        t = time.time()
        self.log("programming (about 9 minutes with the full .ll / .ebd)")
        self.dev.program_fpga(self.design)
        dt = time.time() - t
        self.programs += 1
        g0 = self.gate_read()
        self.thaw()
        self.log(f"programmed in {dt:.0f} s; gate after programming {g0}, now running")
        if not self.far_list:
            self.far_list = [int(x) for x in self.dev.far_list()]
        return dt

    # -- the clock gate ----------------------------------------------------------------------------------------------
    def gate_read(self) -> int:
        return int.from_bytes(self.dev.read_bscan(self.U1), "big") & 1

    def _gate_set(self, v: int) -> None:
        """Write the clock gate and read it back. A failed BSCAN write or read (SK-RAFT BscanError "failed to write on
        BSCAN user register": once, on 2026-12-02, 5 s after a reset that followed an in-session programming) is tried
        again after a short pause (0.1, 0.3, 0.9, 2 s): the write only stops or starts the clock, so repeating it is
        harmless (host 3.5.1)."""
        bscan_error = getattr(self._sk, "BscanError", None) or ()
        n, last = int(self.cfg.get("gate_retries", 5)), ""
        for i in range(n):
            try:
                self.dev.write_bscan(self.U1, v)
                if self.gate_read() == v:
                    if last:
                        self.log(f"clock gate: {v} on try {i + 1} (before: {last})")
                    return
            except bscan_error as e:
                last = f"{type(e).__name__}: {e}"
                if i + 1 < n:
                    time.sleep(min(2.0, 0.1 * 3 ** i))
        raise GateError(f"clock gate did not take {v} in {n} tries" + (f"; last: {last}" if last else ""))

    def freeze(self) -> None:
        self._gate_set(0)

    def thaw(self) -> None:
        self._gate_set(1)

    @contextlib.contextmanager
    def frozen(self) -> Iterator[None]:
        """Stop the clock, and start it again whatever happens inside. Host 3.5.3: a probe armed by Rig.run_main
        (before_thaw) runs at the end of the body, with the clock still stopped, and gets the moment the stop was in
        place; it checks whether the burst had already ended (campaign.Rig.late_probe)."""
        self.freeze()
        stopped = time.perf_counter()
        try:
            yield
            probe, self.before_thaw = getattr(self, "before_thaw", None), None
            if probe is not None:
                probe(stopped)
        finally:
            try:
                self.thaw()
            except Exception:  # noqa: BLE001 - one more try, then let the caller see the gate error
                time.sleep(0.05)
                self.thaw()

    # -- injection ---------------------------------------------------------------------------------------------------
    def target_memory(self, cls: str):
        TM = self._sk.TargetMemory
        return {"ess": TM.CRAM, "ff": TM.FF, "lutram": TM.LUTRAM, "bram": TM.BRAM}[cls]

    def inject_at(self, far: int, word: int, bit: int, cls: str) -> float:
        """One flip (the clock must be stopped by the caller). Returns milliseconds."""
        t = time.perf_counter()
        self.dev.inject_at(far, word, bit, self.target_memory(cls))
        return (time.perf_counter() - t) * 1e3

    # -- readback ----------------------------------------------------------------------------------------------------
    def column_window(self, far: int) -> tuple[int, int]:
        """First and last frame address of the column (same block type, row, column) that holds `far`."""
        if not getattr(self, "_cols", None):
            cols: dict[tuple[int, int, int], tuple[int, int]] = {}
            for f in self.far_list:
                k = far_fields(f)[:3]
                lo, hi = cols.get(k, (f, f))
                cols[k] = (min(lo, f), max(hi, f))
            self._cols = cols
        return self._cols.get(far_fields(far)[:3], (far, far))

    def read_range(self, start: int, end: int) -> dict[int, list[int]]:
        return frames_to_dict(self.dev.readback_range(start, end), full_readback=False)

    def read_all(self, capture: bool) -> dict[int, list[int]]:
        RO = self._sk.ReadbackOption
        return frames_to_dict(self.dev.readback(RO.READBACK_CAPTURE if capture else RO.READBACK), full_readback=True)

    # -- repair ------------------------------------------------------------------------------------------------------
    def write_frame(self, far: int, words: list[int]) -> None:
        sk = self._sk
        self.dev.write_frame(sk.FpgaFrame(far, [sk.FpgaWord(w) for w in words]), restore=False)

    # -- design facts ------------------------------------------------------------------------------------------------
    def bit_count(self, cls: str, pblock: Optional[str]) -> int:
        TM = self._sk.TargetMemory
        tm = {"ess": TM.ESSENTIAL_CRAM, "ff": TM.FF, "lutram": TM.LUTRAM, "bram": TM.BRAM}[cls]
        return int(self.dev.bit_count(tm, pblock=pblock))

    def pblock_fars(self, name: str) -> set[int]:
        out: set[int] = set()
        for pb in self.dev.pblocks():
            if pb.name == name:
                for clause in pb.clauses:
                    out.update(int(e.far) for e in self.dev.pblock_by_clause(clause))
        if not out:
            raise ValueError(f"pblock {name!r} not found in the uploaded XDC (or it covers no frames)")
        return out

    def essential_masks(self) -> dict[int, list[int]]:
        """FAR -> essential-bit mask words (pad and duplicate entries OR-ed together)."""
        out: dict[int, array] = {}
        for f in self.dev.essential_frames():
            w = array("I", [x.value for x in f.words])
            if f.far in out:
                out[f.far] = array("I", [a | b for a, b in zip(out[f.far], w)])
            else:
                out[f.far] = w
        return out

    def temperature(self) -> Optional[float]:
        try:
            return float(self.dev.xadc(self._sk.TEMPERATURE).value)
        except Exception:  # noqa: BLE001 - informative only
            return None
