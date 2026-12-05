"""A simulated board for the offline tests: firmware v3 at the byte level (frames, CRCs, layouts of workload.c / main.c),
a fake serial port, and a fake SK-RAFT session with a configuration memory whose flips the simulated firmware feels.

Fault effects (SimFirmware.effects, keyed by (far, word, bit), active while that bit is flipped an odd number of times):
  "sign"        every S op fails with SIG_WRONG              (a configuration fault in the signing kernel)
  "verify"      every V op is a false reject                 (a configuration fault in the verify kernel)
  "transient"   the first S op after the flip fails, once    (a flip-flop holding live data)
  "hang"        the next op never finishes (TIMEOUT)          (the accelerator wedges until a reset)
  "stuck"       as "hang", but a reset does not clear it      (a twiddle-ROM entry the design reads: only a flip-back
                                                               or a programming removes it; 2026-11-20_1841_idle_all)
  "latent"      nothing in the main burst; the post-check's S ops fail (a delayed effect)
  "residue"     nothing in the main burst nor in the post-check; from the third burst on the S ops fail, until a reset
                (hidden control state an idle flip-flop fault left behind; DESIGN.md, D11)
  "none"        masked
"""
from __future__ import annotations

import struct
import time
import zlib
from array import array
from functools import lru_cache

from mldsafi import ref
from mldsafi.link import crc16_ccitt

PK, SK, SIG = 1312, 2560, 2420


@lru_cache(maxsize=256)
def _ref_sign(sk: bytes, msg: bytes, ctx: bytes, rnd: bytes) -> bytes:
    return ref.sign(sk, msg, ctx, rnd)


class SimFirmware:
    def __init__(self):
        self.rx = bytearray()          # bytes to the host
        self.inbuf = bytearray()
        self.boots = 0
        self.keys = 0
        self.vec_mask = 0
        self.vecs: dict[int, dict] = {}
        self.wdt = False
        self.report = b""
        self.capture = None
        self.flipped: dict[tuple, int] = {}
        self.effects: dict[tuple, str] = {}
        self.consumed: set[tuple] = set()
        self.clock = True
        self.burst = None              # (bid, cfg, t0) while a burst runs
        self.burst_s = 0.02
        self.sign_cycles = 123_000     # one sign / one verify, in single ops and in bursts alike (workload.c accel_run)
        self.verify_cycles = 9_600
        self.hung = False
        self.post_burst_count = 0
        self.latent_bursts: dict[tuple, int] = {}
        self.residue_bursts: dict[tuple, int] = {}
        self.boot("cold")

    # -- helpers -----------------------------------------------------------------------------------------------------
    def send(self, rsp: int, payload: bytes = b"") -> None:
        body = bytes([rsp, len(payload) & 0xFF, len(payload) >> 8]) + payload
        c = crc16_ccitt(body)
        self.rx += bytes([0x7E]) + body + bytes([c & 0xFF, c >> 8])

    def nak(self, reason: int, cmd: int) -> None:
        self.send(0xEE, bytes([reason, cmd]))

    def boot(self, cause: str, extra: str = "") -> None:
        self.boots += 1
        self.keys, self.vec_mask, self.vecs, self.wdt, self.hung = 0, 0, {}, False, False
        self.cause = cause
        if cause != "cold":  # a watchdog reset clears flip-flop state, not the configuration
            for k, e in getattr(self, "effects", {}).items():
                if e in ("hang", "transient", "latent", "crash", "residue"):
                    self.flipped[k] = 0
            self.latent_bursts = {}
            self.residue_bursts = {}
        self.rx += f"\r\nMLDSA-FW3 fw3 Nov 15 2026 12:00:00\r\nBOOT,{self.boots},{cause}{extra},wdt=0x00000000\r\nREADY\r\n".encode()

    def active(self, effect: str) -> list[tuple]:
        return [k for k, e in self.effects.items() if e == effect and self.flipped.get(k, 0) % 2]

    # -- byte input --------------------------------------------------------------------------------------------------
    def feed(self, data: bytes) -> None:
        self.inbuf += data
        while True:
            i = self.inbuf.find(0x7E)
            if i < 0:
                self.inbuf.clear()
                return
            del self.inbuf[:i]
            if len(self.inbuf) < 4:
                return
            ln = self.inbuf[2] | self.inbuf[3] << 8
            if len(self.inbuf) < 6 + ln:
                return
            fr = bytes(self.inbuf[:6 + ln])
            del self.inbuf[:6 + ln]
            if crc16_ccitt(fr[1:-2]) != fr[-2] | fr[-1] << 8:
                self.nak(1, fr[1])
                continue
            self.command(fr[1], fr[4:-2])

    def command(self, cmd: int, p: bytes) -> None:
        if self.burst is not None:
            return  # the firmware does not read the UART during a burst
        if cmd == 0x01:
            out = bytearray(100)
            struct.pack_into("<IHHHHH", out, 0, 0x4D4C4453, 3, PK, SK, SIG, 1024)
            out[14], out[15] = 255, 32
            struct.pack_into("<I", out, 16, 100_000_000)
            out[20], out[21] = 4, 16
            struct.pack_into("<HI", out, 22, 256, self.boots)
            out[28] = {"cold": 0, "warm": 1, "forced": 2, "in_burst": 3}[self.cause]
            out[29], out[30], out[42], out[43] = int(self.wdt), int(not self.hung), self.keys, self.vec_mask
            out[68:68 + 24] = b"fw3 Nov 15 2026 12:00:00"
            self.send(0x81, bytes(out))
        elif cmd in (0x02, 0x03):
            want = SK if cmd == 0x02 else PK
            if len(p) != want:
                return self.nak(2, cmd)
            self.keys |= 1 if cmd == 0x02 else 2
            if cmd == 0x02:
                self.sk = bytes(p)   # sign and verify with the loaded key pair (the input pool rotates keys)
            else:
                self.pk = bytes(p)
            self.send(0x82, struct.pack("<I", zlib.crc32(p)))
        elif cmd == 0x04:
            self.wdt = True
            self.send(0x82, b"\x01")
        elif cmd == 0x05:
            mlen, ctxlen = struct.unpack_from("<HB", p, 0)
            if mlen == 0 or len(p) != 36 + ctxlen + mlen:
                return self.nak(5, cmd)
            rnd, ctx, msg = p[4:36], p[36:36 + ctxlen], p[36 + ctxlen:]
            sk = getattr(self, "sk", None) or ref.nist()[0].sk
            self.send(0x85, struct.pack("<IIBBH", 0, self.sign_cycles, 0, 0, SIG) + _ref_sign(sk, msg, ctx, rnd))
        elif cmd == 0x06:
            mlen, ctxlen, _, siglen = struct.unpack_from("<HBBH", p, 0)
            ctx, sig, msg = p[8:8 + ctxlen], p[8 + ctxlen:8 + ctxlen + siglen], p[8 + ctxlen + siglen:]
            pk = getattr(self, "pk", None) or ref.nist()[0].pk
            ver = 0 if ref.verify(pk, msg, ctx, sig) else -1
            self.send(0x86, struct.pack("<iIBBBB", ver, self.verify_cycles, 0, 0, 0, 0))
        elif cmd == 0x07:
            slot, _, mlen, ctxlen = struct.unpack_from("<BBHB", p, 0)
            if len(p) != 48 + ctxlen + mlen + SIG:
                return self.nak(5, cmd)
            self.vecs[slot] = {"payload": p}
            self.vec_mask |= 1 << slot
            self.send(0x82, bytes([slot, 0, 0, 0]) + struct.pack("<I", zlib.crc32(p)))
        elif cmd == 0x09:
            self.send(0x89, (p + bytes(4))[:4])
        elif cmd == 0x08:
            self.send(0x88, struct.pack("<6I", self.boots, 0, 0, 0, 0, 0) + bytes([int(self.wdt), self.keys,
                                                                                    self.vec_mask, 1]))
        elif cmd == 0x0C:
            self.send(0x82)
            self.boot("forced")
        elif cmd == 0x10:
            bid, rounds, vmask, opmask, flags = struct.unpack_from("<IHBBB", p, 0)
            if vmask & ~self.vec_mask or not vmask:
                return self.nak(4, cmd)
            if self.hung:
                return self.nak(6, cmd)
            self.send(0x90, struct.pack("<IHH", bid, rounds * bin(vmask).count("1") * bin(opmask & 7).count("1"), 0))
            self.burst = (bid, (rounds, vmask, opmask, flags), time.perf_counter())
        elif cmd == 0x11:
            if not self.report:
                return self.nak(4, cmd)
            self.send(0x91, self.report)
        elif cmd == 0x12:
            if self.capture is None:
                return self.nak(4, cmd)
            self.send(0x92, self.capture)
        else:
            self.nak(3, cmd)

    # -- the burst ---------------------------------------------------------------------------------------------------
    def tick(self) -> None:
        """Called on every serial read: finishes a running burst once its time has passed with the clock running."""
        if self.burst is None or not self.clock:
            return
        bid, (rounds, vmask, opmask, flags), t0 = self.burst
        if time.perf_counter() - t0 < self.burst_s:
            return
        self.burst = None
        self.post_burst_count += 1
        if self.active("crash"):  # the CPU wedged on a bus access: the watchdog reboots the SoC mid-burst
            self.boot("in_burst", f",burst={bid},op=0")
            return
        ops =[(r, v, k) for r in range(rounds) for v in range(4) if vmask >> v & 1 for k in range(3) if opmask >> k & 1]
        recs, failed, n_done, hang = [], [], 0, False
        sign_bad = bool(self.active("sign"))
        verify_bad = bool(self.active("verify"))
        transient = [k for k in self.active("transient") if k not in self.consumed]
        for k in self.active("latent"):
            self.latent_bursts[k] = self.latent_bursts.get(k, 0) + 1
        latent = any(self.latent_bursts.get(k, 0) > 1 for k in self.active("latent"))
        for k in self.active("residue"):
            self.residue_bursts[k] = self.residue_bursts.get(k, 0) + 1
        residue = any(self.residue_bursts.get(k, 0) > 2 for k in self.active("residue"))
        hang_now = bool(self.active("hang") or self.active("stuck"))
        for i, (r, v, k) in enumerate(ops):
            n_done += 1
            code = 0
            if hang_now:
                code, hang = 10, True
            elif k == 0 and (sign_bad or latent or residue):
                code = 1
            elif k == 0 and transient:
                code = 1
                self.consumed.update(transient)
                transient = []
            elif k == 1 and verify_bad:
                code = 5
            if code:
                failed.append(i)
                if len(recs) < 16:
                    recs.append(struct.pack("<HBBBBHiIHHI", i, v, k, code, 0, 3 if code == 1 else 0, -1 if code == 5 else 0,
                                            100, 7, 9, 0xDEAD))
            if hang:
                self.hung = True
                break
        bitmap = bytearray(32)
        for i in failed:
            bitmap[i >> 3] |= 1 << (i & 7)
        flags_out = (0x11 if hang else 0)
        hdr = struct.pack("<IHHHHHHIIIIIIHHHBB", bid, len(ops), n_done, n_done - len(failed), len(failed), 0, flags_out,
                          2_000_000, 1_700_000, self.sign_cycles, self.sign_cycles, self.verify_cycles,
                          self.verify_cycles,
                          failed[0] if failed else 0xFFFF, failed[-1] if failed else 0xFFFF,
                          (failed[0] if failed and ops[failed[0]][2] == 0 else 0xFFFF), len(recs), 0)
        self.report = hdr + bytes(bitmap) + b"".join(recs)
        if failed and ops[failed[0]][2] == 0:
            self.capture = struct.pack("<HBB", failed[0], ops[failed[0]][1], 0) + bytes(SIG)
        self.send(0x91, self.report)


class FakeSerial:
    def __init__(self, fw: SimFirmware):
        self.fw = fw

    @property
    def in_waiting(self) -> int:
        self.fw.tick()
        return len(self.fw.rx)

    def read(self, n: int = 1) -> bytes:
        self.fw.tick()
        out = bytes(self.fw.rx[:n])
        del self.fw.rx[:n]
        if not out:
            time.sleep(0.0005)
        return out

    def write(self, data: bytes) -> int:
        self.fw.feed(data)
        return len(data)

    def reset_input_buffer(self) -> None:
        self.fw.tick()
        self.fw.rx.clear()

    def close(self) -> None:
        pass


def is_bram(far: int) -> bool:
    return (far >> 23) & 7 == 1


# The only ones of a masked block-RAM column on server 1.0.11: bit 17 of
# word 4 of each 10-word slot, in every frame of the column.
BRAM_MASK_WORDS = (4, 14, 24, 34, 44, 54, 67, 77, 87, 97, 107, 117)


class FakeSkr:
    """The parts of mldsafi.skr.Skr the campaign uses, over a configuration memory of zeros plus flips.

    Block-RAM content readback as on SK-RAFT 1.0.11 (bram_masked, the default; host 3.5.0): until the first inject_at in
    a column (since programming) every frame of it reads the server's mask (zeros, plus bit 17 of BRAM_MASK_WORDS);
    after one, every frame of the column reads the true content of the frame injected last (one frame repeated, the
    readback artefact of findings item 6). The true content is `bram_init` (bits that hold 1, as a ROM's table) XOR the
    flips, so a masked read shows a 1 bit as 0, the trap that left twiddle bits flipped on 2026-12-02."""

    def __init__(self, fw: SimFirmware, far_list: list[int], gate_fail_at: set[int] | None = None):
        self.fw = fw
        self.far_list = far_list
        self.version = "sim"
        self.gate = 1
        self.programs = 0
        self.injects = 0
        self.gate_fail_at = gate_fail_at or set()
        self.n_freeze = 0
        self.no_flipback: set[tuple] = set()   # bits whose second inject_at does not take (a flip-back that fails)
        self.bram_masked = True                 # server 1.0.11; False = 1.0.3, whose block-RAM readback was true
        self.bram_init: set[tuple] = set()      # (far, word, bit) of block-RAM content that holds 1
        self.cram_masked: set[int] = set()      # configuration frames whose readback is masked (reads zeros): a test
        self._bram_seen: dict[tuple, int] = {}  # column (bt, row, col) -> FAR injected last in it
        self.log_reads: list[tuple] = []        # (lo, hi) of every read_range
        self.before_thaw = None                 # host 3.5.3: Rig.run_main's late probe, run with the clock stopped
        self.late_at_stop = False               # a test: the burst's report arrives while the clock is stopped

    def gate_read(self) -> int:
        return self.gate

    def freeze(self) -> None:
        from mldsafi.skr import GateError
        self.n_freeze += 1
        if self.n_freeze in self.gate_fail_at:
            raise GateError("simulated gate failure")
        if self.late_at_stop and self.fw.burst is not None:
            # the stop reached the board just after the burst ended (the ~1 ms stop latency of the real rig, host 3.5.3):
            # the burst finishes and sends its report before the clock stops, after the host's check before the stop
            bid, bcfg, t0 = self.fw.burst
            self.fw.burst = (bid, bcfg, t0 - 10.0)
            self.fw.tick()
        self.gate, self.fw.clock = 0, False

    def thaw(self) -> None:
        self.gate, self.fw.clock = 1, True

    def frozen(self):
        import contextlib

        @contextlib.contextmanager
        def cm():
            self.freeze()
            stopped = time.perf_counter()
            try:
                yield
                probe, self.before_thaw = getattr(self, "before_thaw", None), None   # as Skr.frozen (host 3.5.3)
                if probe is not None:
                    probe(stopped)
            finally:
                self.thaw()
        return cm()

    def inject_at(self, far, word, bit, cls) -> float:
        k = (far, word, bit)
        if is_bram(far):
            self._bram_seen[far >> 7] = far
        if k in self.no_flipback and self.fw.flipped.get(k, 0) % 2:
            self.injects += 1
            return 2.0
        self.fw.flipped[k] = self.fw.flipped.get(k, 0) + 1
        self.injects += 1
        return 2.0

    def _frame(self, far) -> array:
        """The true content of a frame: block-RAM ones of bram_init, XOR every odd number of flips."""
        a = array("I", [0] * 123)
        for (f, w, b) in self.bram_init:
            if f == far:
                a[w] |= 1 << b
        for (f, w, b), n in self.fw.flipped.items():
            if f == far and n % 2:
                a[w] ^= 1 << b
        return a

    def _read(self, far) -> array:
        """What the server's readback returns for a frame (block-RAM mask, a masked configuration frame)."""
        if far in self.cram_masked:
            return array("I", [0] * 123)
        if is_bram(far) and self.bram_masked:
            last = self._bram_seen.get(far >> 7)
            if last is None:
                a = array("I", [0] * 123)
                for w in BRAM_MASK_WORDS:
                    a[w] = 1 << 17
                return a
            return self._frame(last)
        return self._frame(far)

    def column_window(self, far):
        return far & ~0x7F, far & ~0x7F | 3

    def read_range(self, lo, hi):
        self.log_reads.append((lo, hi))
        return {f: self._read(f) for f in range(lo, hi + 1)}

    def read_all(self, capture: bool):
        return {f: self._read(f) for f in self.far_list}

    def write_frame(self, far, words) -> None:
        for k in list(self.fw.flipped):
            if k[0] == far:
                self.fw.flipped[k] = 0

    def program(self) -> float:
        self.programs += 1
        self._bram_seen.clear()                 # after programming every block-RAM column reads the mask again
        self.fw.flipped.clear()
        self.fw.consumed.clear()
        self.fw.cause = "cold"
        self.fw.boot("cold")
        return 0.0

    def temperature(self):
        return 40.0

    def close(self) -> None:
        pass
