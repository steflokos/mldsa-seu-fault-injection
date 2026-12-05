"""Firmware v3 commands as Python calls (layouts: firmware proto.h / workload.c / main.c, software/firmware/README.md)."""
from __future__ import annotations

import re
import struct
import time
import zlib
from dataclasses import dataclass, field
from typing import Optional

from .link import Link, LinkError, LinkTimeout, Nak
from .ref import SIG_BYTES, KeySet, Vector

CMD_HELLO, CMD_LOAD_SK, CMD_LOAD_PK, CMD_ARM_WDT = 0x01, 0x02, 0x03, 0x04
CMD_SIGN, CMD_VERIFY, CMD_LOAD_VEC, CMD_STATUS, CMD_PING = 0x05, 0x06, 0x07, 0x08, 0x09
CMD_RESET, CMD_BURST, CMD_GET_REPORT, CMD_GET_SIG = 0x0C, 0x10, 0x11, 0x12
RSP_HELLO, RSP_ACK, RSP_SIG, RSP_VER, RSP_STATUS, RSP_PONG = 0x81, 0x82, 0x85, 0x86, 0x88, 0x89
RSP_BURST_ACK, RSP_REPORT, RSP_CAPTURE = 0x90, 0x91, 0x92

FW_MAGIC, PROTO_VERSION = 0x4D4C4453, 3
CPU_HZ = 100_000_000

# op kinds and codes (workload.h)
K_SIGN, K_VERIFY, K_NEG = 0, 1, 2
KIND_NAME = {K_SIGN: "S", K_VERIFY: "V", K_NEG: "N"}
OP_S, OP_V, OP_N = 1, 2, 4
CODES = {0: "OK", 1: "SIG_WRONG", 2: "SIG_NOWRITE", 3: "RET_NOWRITE", 4: "RET_FLAG", 5: "VER_FALSE_REJECT",
         6: "VER_FALSE_ACCEPT", 7: "VER_BADCODE", 8: "VER_NOWRITE", 9: "REJECT_CODE_CHANGED", 10: "TIMEOUT",
         11: "NOT_IDLE"}
RF_HANG, RF_BUSFAULT, RF_SK_CORRUPT, RF_PK_CORRUPT, RF_ABORTED = 0x1, 0x2, 0x4, 0x8, 0x10
BF_CAPTURE, BF_STRICT, BF_NO_KEYCHK = 0x1, 0x2, 0x4
BOOT_CAUSES = {0: "cold", 1: "warm", 2: "forced", 3: "in_burst", 4: "in_single"}


class BoardError(Exception):
    pass


@dataclass
class Hello:
    proto: int
    pk_bytes: int
    sk_bytes: int
    sig_bytes: int
    max_mlen: int
    max_ctx: int
    cpu_hz: int
    vec_slots: int
    max_rec: int
    max_ops: int
    boots: int
    boot_cause: str
    wdt_armed: bool
    accel_idle: bool
    wdt_csr_boot: int
    int_burst: int
    int_op: int
    keys: int
    vec_mask: int
    sk_crc: int
    pk_crc: int
    vec_crc: list[int]
    build: str

    @classmethod
    def parse(cls, p: bytes) -> "Hello":
        if len(p) < 100 or struct.unpack_from("<I", p, 0)[0] != FW_MAGIC:
            raise BoardError("HELLO: not firmware v3 (wrong magic or length)")
        (proto, pkb, skb, sigb, mmax) = struct.unpack_from("<HHHHH", p, 4)
        return cls(proto=proto, pk_bytes=pkb, sk_bytes=skb, sig_bytes=sigb, max_mlen=mmax, max_ctx=p[14],
                   cpu_hz=struct.unpack_from("<I", p, 16)[0], vec_slots=p[20], max_rec=p[21],
                   max_ops=struct.unpack_from("<H", p, 22)[0], boots=struct.unpack_from("<I", p, 24)[0],
                   boot_cause=BOOT_CAUSES.get(p[28], str(p[28])), wdt_armed=bool(p[29]), accel_idle=bool(p[30]),
                   wdt_csr_boot=struct.unpack_from("<I", p, 32)[0], int_burst=struct.unpack_from("<I", p, 36)[0],
                   int_op=struct.unpack_from("<H", p, 40)[0], keys=p[42], vec_mask=p[43],
                   sk_crc=struct.unpack_from("<I", p, 44)[0], pk_crc=struct.unpack_from("<I", p, 48)[0],
                   vec_crc=list(struct.unpack_from("<4I", p, 52)),
                   build=p[68:100].split(b"\0")[0].decode("ascii", "replace"))


@dataclass
class OpRecord:
    op: int
    vec: int
    kind: int
    code: int
    ndiff: int
    value: int
    cycles: int
    first: int
    last: int
    sig_crc: int

    @property
    def code_name(self) -> str:
        return CODES.get(self.code, str(self.code))

    @property
    def is_note(self) -> bool:
        return self.code == 9


@dataclass
class BurstReport:
    burst_id: int
    n_planned: int
    n_done: int
    n_ok: int
    n_fail: int
    n_note: int
    flags: int
    total_cycles: int
    busy_cycles: int
    cyc_sign: tuple[int, int]
    cyc_verify: tuple[int, int]
    first_fail: Optional[int]
    last_fail: Optional[int]
    capture_op: Optional[int]
    failed_ops: list[int]
    records: list[OpRecord] = field(default_factory=list)

    @classmethod
    def parse(cls, p: bytes) -> "BurstReport":
        if len(p) < 80:
            raise BoardError(f"REPORT too short ({len(p)})")
        bid, npl, nd, nok, nf, nn, fl, tot, busy, smin, smax, vmin, vmax, ff, fl2, cap = struct.unpack_from(
            "<IHHHHHHIIIIIIHHH", p, 0)
        nrec = p[46]
        bitmap = p[48:80]
        failed = [i for i in range(256) if bitmap[i >> 3] & (1 << (i & 7))]
        recs = []
        for k in range(nrec):
            q = 80 + 24 * k
            op, vec, kind, code, _r, nd2, val, cyc, first, last, crc = struct.unpack_from("<HBBBBHiIHHI", p, q)
            recs.append(OpRecord(op, vec, kind, code, nd2, val, cyc, first, last, crc))
        none = lambda x: None if x == 0xFFFF else x  # noqa: E731
        return cls(bid, npl, nd, nok, nf, nn, fl, tot, busy, (smin, smax), (vmin, vmax), none(ff), none(fl2),
                   none(cap), failed, recs)

    @property
    def clean(self) -> bool:
        return self.n_fail == 0 and not (self.flags & (RF_HANG | RF_ABORTED | RF_SK_CORRUPT | RF_PK_CORRUPT))

    @property
    def hang(self) -> bool:
        return bool(self.flags & RF_HANG)

    @property
    def duty(self) -> float:
        return self.busy_cycles / self.total_cycles if self.total_cycles else 0.0

    def flag_names(self) -> list[str]:
        names = {RF_HANG: "HANG", RF_BUSFAULT: "BUSFAULT", RF_SK_CORRUPT: "SK_CORRUPT", RF_PK_CORRUPT: "PK_CORRUPT",
                 RF_ABORTED: "ABORTED"}
        return [n for b, n in names.items() if self.flags & b]


@dataclass
class BootInfo:
    boots: int
    cause: str
    burst: Optional[int]
    op: Optional[int]
    wdt_csr: Optional[int]
    line: str


BOOT_RE = re.compile(r"BOOT,(\d+),(\w+)(?:,burst=(\d+),op=(\d+))?(?:,wdt=(0x[0-9a-fA-F]+))?")


def op_layout(rounds: int, vec_mask: int, op_mask: int, slots: int = 4) -> list[tuple[int, int, int]]:
    """(round, vector slot, kind) of every op index of a burst, in the firmware's order."""
    out = []
    for r in range(rounds):
        for v in range(slots):
            if vec_mask & (1 << v):
                for k in (K_SIGN, K_VERIFY, K_NEG):
                    if op_mask & (1 << k):
                        out.append((r, v, k))
    return out


def segments_layout(segments: list[tuple[int, int]], vec_mask: int) -> list[tuple[int, int, int]]:
    """The layout of a main workload made of several bursts (rounds, op_mask), op indices counted across them."""
    out = []
    for rounds, mask in segments:
        out += op_layout(rounds, vec_mask, mask)
    return out


def merge_reports(parts: list[tuple[int, "BurstReport"]]) -> "BurstReport":
    """One report for a main workload of several bursts: (op offset, report) per burst, op indices shifted by the offset
    (blocked order: a sign-only burst, then a verify-only burst, ...). One burst is returned as it is."""
    if len(parts) == 1 and parts[0][0] == 0:
        return parts[0][1]
    from dataclasses import replace
    sh = lambda off, x: None if x is None else off + x  # noqa: E731
    mins = lambda vals: min([v for v in vals if v != 0xFFFFFFFF], default=0xFFFFFFFF)  # noqa: E731
    reps = [r for _, r in parts]
    first = next((sh(o, r.first_fail) for o, r in parts if r.first_fail is not None), None)
    last = next((sh(o, r.last_fail) for o, r in reversed(parts) if r.last_fail is not None), None)
    cap = next((sh(o, r.capture_op) for o, r in parts if r.capture_op is not None), None)
    flags = 0
    for r in reps:
        flags |= r.flags
    return BurstReport(
        burst_id=reps[0].burst_id, n_planned=sum(r.n_planned for r in reps), n_done=sum(r.n_done for r in reps),
        n_ok=sum(r.n_ok for r in reps), n_fail=sum(r.n_fail for r in reps), n_note=sum(r.n_note for r in reps),
        flags=flags, total_cycles=sum(r.total_cycles for r in reps), busy_cycles=sum(r.busy_cycles for r in reps),
        cyc_sign=(mins(r.cyc_sign[0] for r in reps), max(r.cyc_sign[1] for r in reps)),
        cyc_verify=(mins(r.cyc_verify[0] for r in reps), max(r.cyc_verify[1] for r in reps)),
        first_fail=first, last_fail=last, capture_op=cap,
        failed_ops=[o + i for o, r in parts for i in r.failed_ops],
        records=[replace(rec, op=o + rec.op) for o, r in parts for rec in r.records])


class Board:
    def __init__(self, link: Link):
        self.link = link
        self.hello_info: Optional[Hello] = None
        self._burst_seq = int(time.time()) & 0xFFFF0000

    # -- basics -----------------------------------------------------------------------------------------------------
    def hello(self) -> Hello:
        h = Hello.parse(self.link.request(CMD_HELLO, expect=RSP_HELLO))
        if h.proto != PROTO_VERSION:
            raise BoardError(f"firmware protocol {h.proto}, host speaks {PROTO_VERSION}")
        self.hello_info = h
        return h

    def ping(self, nonce: int = 0x12345678) -> float:
        t = time.perf_counter()
        p = self.link.request(CMD_PING, struct.pack("<I", nonce), expect=RSP_PONG)
        dt = time.perf_counter() - t
        if struct.unpack("<I", p[:4])[0] != nonce:
            raise BoardError("PONG nonce differs")
        return dt

    def status(self) -> dict:
        p = self.link.request(CMD_STATUS, expect=RSP_STATUS)
        boots, bursts, ops, fails, tos, bus = struct.unpack_from("<6I", p, 0)
        return dict(boots=boots, bursts=bursts, ops=ops, failed_ops=fails, timeouts=tos, bus_faults=bus,
                    wdt_armed=bool(p[24]), keys=p[25], vec_mask=p[26], accel_idle=bool(p[27]))

    def arm_wdt(self) -> bool:
        return bool(self.link.request(CMD_ARM_WDT, expect=RSP_ACK)[0])

    def load_keys(self, keys: KeySet) -> None:
        for cmd, key, name in ((CMD_LOAD_SK, keys.sk, "sk"), (CMD_LOAD_PK, keys.pk, "pk")):
            crc = struct.unpack("<I", self.link.request(cmd, key, expect=RSP_ACK)[:4])[0]
            if crc != zlib.crc32(key):
                raise BoardError(f"{name} mailbox CRC 0x{crc:08x} != 0x{zlib.crc32(key):08x}: the write did not land")

    def load_vector(self, slot: int, v: Vector) -> None:
        pl = v.payload(slot)
        p = self.link.request(CMD_LOAD_VEC, pl, expect=RSP_ACK)
        if p[0] != slot or struct.unpack_from("<I", p, 4)[0] != zlib.crc32(pl):
            raise BoardError(f"LOAD_VEC slot {slot}: acknowledgement does not match")

    # -- single ops -------------------------------------------------------------------------------------------------
    def sign(self, msg: bytes, ctx: bytes, rnd: bytes, timeout: float = 2.0) -> dict:
        pl = struct.pack("<HBB", len(msg), len(ctx), 0) + rnd + ctx + msg
        p = self.link.request(CMD_SIGN, pl, expect=RSP_SIG, timeout=timeout)
        ret, cyc = struct.unpack_from("<II", p, 0)
        n = struct.unpack_from("<H", p, 10)[0]
        return dict(ret=ret, cycles=cyc, status=p[8], sig=p[12:12 + n])

    def verify(self, sig: bytes, msg: bytes, ctx: bytes, timeout: float = 2.0) -> dict:
        pl = struct.pack("<HBBHH", len(msg), len(ctx), 0, len(sig), 0) + ctx + sig + msg
        p = self.link.request(CMD_VERIFY, pl, expect=RSP_VER, timeout=timeout)
        ver, cyc = struct.unpack_from("<iI", p, 0)
        return dict(ver=ver, cycles=cyc, status=p[8])

    # -- bursts -----------------------------------------------------------------------------------------------------
    def burst_start(self, rounds: int, vec_mask: int, op_mask: int = OP_S | OP_V | OP_N, flags: int = BF_CAPTURE,
                    to_sign: int = 0, to_verify: int = 0) -> tuple[int, int]:
        """Send BURST and wait for its ACK. Returns (burst_id, n_ops). From here the firmware is silent until REPORT."""
        self._burst_seq = (self._burst_seq + 1) & 0xFFFFFFFF
        bid = self._burst_seq
        pl = struct.pack("<IHBBBBHII", bid, rounds, vec_mask, op_mask, flags, 0, 0, to_sign, to_verify)
        p = self.link.request(CMD_BURST, pl, expect=RSP_BURST_ACK)
        rid, n = struct.unpack_from("<IH", p, 0)
        if rid != bid:
            raise BoardError(f"BURST_ACK for burst {rid}, sent {bid}")
        return bid, n

    def burst_wait(self, burst_id: int, timeout: float, retries: int = 3) -> BurstReport:
        """Wait for the REPORT; on a garbled or missing frame ask again with GET_REPORT."""
        try:
            rsp, p = self.link.recv(timeout)
            if rsp == RSP_REPORT:
                r = BurstReport.parse(p)
                if r.burst_id == burst_id:
                    return r
        except LinkTimeout:
            pass
        last: Exception = LinkError("no report")
        for _ in range(retries):
            try:
                self.link.flush_input()
                r = BurstReport.parse(self.link.request(CMD_GET_REPORT, expect=RSP_REPORT, timeout=1.0))
                if r.burst_id == burst_id:
                    return r
                last = BoardError(f"GET_REPORT returned burst {r.burst_id}, wanted {burst_id}")
            except (LinkError, BoardError) as e:
                last = e
        raise LinkError(f"no report for burst {burst_id}: {last}")

    def burst(self, rounds: int, vec_mask: int, op_mask: int = OP_S | OP_V | OP_N, flags: int = BF_CAPTURE,
              timeout: float = 3.0) -> BurstReport:
        bid, _ = self.burst_start(rounds, vec_mask, op_mask, flags)
        return self.burst_wait(bid, timeout)

    def get_sig(self) -> Optional[tuple[int, int, bytes]]:
        try:
            p = self.link.request(CMD_GET_SIG, expect=RSP_CAPTURE)
        except Nak:
            return None
        return struct.unpack_from("<H", p, 0)[0], p[2], p[4:4 + SIG_BYTES]

    # -- resets and boot --------------------------------------------------------------------------------------------
    def wait_boot(self, timeout: float = 3.0, since: Optional[int] = None) -> Optional[BootInfo]:
        """Wait for the BOOT line (and READY) of a (re)starting firmware."""
        if since is None:
            since = self.link.parser.n_lines
        ln = self.link.wait_line(lambda s: s.startswith("BOOT,"), timeout, since)
        if ln is None:
            return None
        self.link.wait_line(lambda s: s == "READY", 1.0, since)
        m = BOOT_RE.search(ln)
        if not m:
            return BootInfo(-1, "unparsed", None, None, None, ln)
        b, cause, burst, op, wdt = m.groups()
        return BootInfo(int(b), cause, int(burst) if burst else None, int(op) if op else None,
                        int(wdt, 16) if wdt else None, ln)

    def reset(self, timeout: float = 3.0) -> Optional[BootInfo]:
        """Firmware-forced watchdog reset (~42 ms), then the boot lines."""
        since = self.link.parser.n_lines
        try:
            self.link.request(CMD_RESET, expect=RSP_ACK, timeout=1.0)
        except LinkError:
            pass  # a wedged firmware may not answer; the watchdog (if armed) resets it anyway
        return self.wait_boot(timeout, since)

    def setup(self, keys: KeySet, vectors: list[Vector], arm_wdt: bool = True) -> Hello:
        """After a boot: HELLO, keys, vectors, watchdog. Raises BoardError when anything does not match."""
        h = self.hello()
        self.load_keys(keys)
        for i, v in enumerate(vectors):
            self.load_vector(i, v)
        if arm_wdt and not self.arm_wdt():
            raise BoardError("the watchdog did not arm")
        return h

    @staticmethod
    def vec_mask(n: int) -> int:
        return (1 << n) - 1
