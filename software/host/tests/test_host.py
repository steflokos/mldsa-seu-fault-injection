"""Offline tests (no board, no SK-RAFT):  cd sw/host && .venv\\Scripts\\python.exe -m unittest discover -s tests -t ."""
from __future__ import annotations

import struct
import tempfile
import types
import unittest
import zlib
from array import array
from pathlib import Path

from mldsafi import config as C
from mldsafi import qualify as Q
from mldsafi import ref
from mldsafi.board import Board, BurstReport, Hello, op_layout
from mldsafi.campaign import Rig, Runner, StopRun, Store, input_ident, plan_campaign
from mldsafi.classify import classify
from mldsafi.link import FrameParser, Link, crc16_ccitt, encode
from mldsafi.observer import ELSEWHERE, NOT_SEEN, SEEN, SEEN_OTHER, Observer, judge
from mldsafi.targets import LL, Populations

from .sim import FakeSerial, FakeSkr, SimFirmware


def far(bt, row, col, minor=0):
    return bt << 23 | row << 17 | col << 7 | minor


def crc32_nibble(data: bytes) -> int:
    """The firmware's CRC-32 (proto.c), table copied from the C source."""
    tab = [0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C,
           0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C, 0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C]
    c = 0xFFFFFFFF
    for b in data:
        c ^= b
        c = (c >> 4) ^ tab[c & 0xF]
        c = (c >> 4) ^ tab[c & 0xF]
    return c ^ 0xFFFFFFFF


class TestCodec(unittest.TestCase):
    def test_crc16_check_value(self):
        self.assertEqual(crc16_ccitt(b"123456789"), 0x29B1)  # CRC-16/CCITT-FALSE

    def test_firmware_crc32_table(self):
        for data in (b"", b"a", b"123456789", bytes(range(256)) * 11):
            self.assertEqual(crc32_nibble(data), zlib.crc32(data))

    def test_frames_and_text(self):
        p = FrameParser()
        p.feed(b"BOOT,1,cold\r\nREADY\r\n" + encode(0x89, b"\x01\x02\x03\x04")[:1])
        self.assertIsNone(p.next_frame())
        p.feed(encode(0x89, b"\x01\x02\x03\x04")[1:] + b"junk~~" + encode(0x82))
        self.assertEqual(p.next_frame(), (0x89, b"\x01\x02\x03\x04"))
        self.assertEqual(p.next_frame(), (0x82, b""))
        self.assertIn("BOOT,1,cold", p.lines)

    def test_crc_error_skipped(self):
        p = FrameParser()
        bad = bytearray(encode(0x91, b"x" * 10))
        bad[6] ^= 1
        p.feed(bytes(bad) + encode(0x82))
        self.assertEqual(p.next_frame(), (0x82, b""))
        self.assertEqual(p.crc_errors, 1)


class TestRef(unittest.TestCase):
    def test_nist_vector(self):
        keys, v = ref.nist()
        self.assertEqual(ref.sign(keys.sk, v.msg, v.ctx, v.rnd), v.sig)
        self.assertTrue(ref.verify(keys.pk, v.msg, v.ctx, v.sig))
        self.assertFalse(ref.verify(keys.pk, v.msg, v.ctx, v.neg_sig()))

    def test_load_vec_layout(self):
        _, v = ref.nist()
        p = v.payload(2)
        self.assertEqual(len(p), 48 + len(v.ctx) + len(v.msg) + 2420)
        slot, _, mlen, ctxlen, er, off, mask, en = struct.unpack_from("<BBHBBHIi", p)
        self.assertEqual((slot, mlen, ctxlen, off, mask), (2, 577, 75, v.neg_off, v.neg_mask))
        self.assertEqual(p[16:48], v.rnd)


class TestReport(unittest.TestCase):
    def test_parse(self):
        hdr = struct.pack("<IHHHHHHIIIIIIHHHBB", 7, 24, 24, 22, 2, 1, 0, 2_000_000, 1_500_000, 1, 2, 3, 4, 5, 9, 5, 2, 0)
        bm = bytearray(32)
        bm[0] |= 1 << 5
        bm[1] |= 1 << 1
        rec = struct.pack("<HBBBBHiIHHI", 5, 1, 0, 1, 0, 3, 0, 123, 7, 9, 0xABCD)
        rec2 = struct.pack("<HBBBBHiIHHI", 9, 1, 2, 9, 0, 0, -2, 99, 0xFFFF, 0, 0)
        r = BurstReport.parse(hdr + bytes(bm) + rec + rec2)
        self.assertEqual((r.burst_id, r.n_fail, r.first_fail, r.last_fail, r.failed_ops), (7, 2, 5, 9, [5, 9]))
        self.assertEqual(r.records[0].code_name, "SIG_WRONG")
        self.assertTrue(r.records[1].is_note)
        self.assertAlmostEqual(r.duty, 0.75)
        self.assertFalse(r.clean)

    def test_layout(self):
        lay = op_layout(2, 0b0101, 0b011)
        self.assertEqual(lay[:4], [(0, 0, 0), (0, 0, 1), (0, 2, 0), (0, 2, 1)])
        self.assertEqual(len(lay), 8)


class TestObserver(unittest.TestCase):
    def setUp(self):
        self.a = {1: array("I", [0] * 4), 2: array("I", [0] * 4)}

    def test_verdicts(self):
        b = {k: array("I", v) for k, v in self.a.items()}
        self.assertEqual(judge(self.a, b, (1, 2, 3)).verdict, NOT_SEEN)
        b[1][2] ^= 1 << 3
        self.assertEqual(judge(self.a, b, (1, 2, 3)).verdict, SEEN)
        b[2][0] ^= 1
        o = judge(self.a, b, (1, 2, 3))
        self.assertEqual((o.verdict, o.n_other, o.other), (SEEN_OTHER, 1, [(2, 0, 0)]))
        self.assertEqual(judge(self.a, b, (1, 2, 3), noise={(2, 0, 0)}).verdict, SEEN)
        # a target that is itself a noisy capture bit is still judged by its own value
        self.assertEqual(judge(self.a, b, (1, 2, 3), noise={(2, 0, 0), (1, 2, 3)}).verdict, SEEN)
        b[1][2] ^= 1 << 3
        self.assertEqual(judge(self.a, b, (1, 2, 3)).verdict, ELSEWHERE)


class TestClassify(unittest.TestCase):
    def rep(self, failed, n=12, hang=False):
        bm = bytearray(32)
        for i in failed:
            bm[i >> 3] |= 1 << (i & 7)
        hdr = struct.pack("<IHHHHHHIIIIIIHHHBB", 1, n, n, n - len(failed), len(failed), 0, 0x11 if hang else 0, 1, 1,
                          0, 0, 0, 0, failed[0] if failed else 0xFFFF, failed[-1] if failed else 0xFFFF, 0xFFFF, 0, 0)
        return BurstReport.parse(hdr + bytes(bm))

    def test_patterns(self):
        # layout: 2 rounds x 2 vectors x S V N = 12 ops; S ops are 0, 3, 6, 9
        self.assertEqual(classify(self.rep([]), rounds=2, vec_mask=3)["outcome"], "MASKED")
        c = classify(self.rep([0, 3, 6, 9]), rounds=2, vec_mask=3)
        self.assertEqual((c["outcome"], c["pattern"]), ("SDC", "PERSISTENT"))
        c = classify(self.rep([3]), rounds=2, vec_mask=3)
        self.assertEqual((c["outcome"], c["pattern"]), ("SDC", "TRANSIENT"))
        self.assertEqual(classify(self.rep([], hang=True), rounds=2, vec_mask=3)["outcome"], "DUE_HANG")
        self.assertEqual(classify(None, crashed=True)["outcome"], "DUE_CRASH")
        self.assertEqual(classify(self.rep([]), post_clean=False, rounds=2, vec_mask=3)["outcome"], "LATENT")
        self.assertEqual(classify(None, infra=True)["outcome"], "INFRA")


# ------------------------------------------------------------------------------------------------------------------------
ACC = "hw_fi_i/mldsa_accelerator_2_0/U0/grp_dataflow_fu_864"
F_FF, F_LUT, F_LATCH, F_BRAM = far(0, 0, 1), far(0, 0, 2), far(0, 0, 5), far(1, 0, 0)
F_ESS1, F_ESS2, F_SOC = far(0, 1, 1), far(0, 1, 2), far(0, 2, 1)
REGION = {far(0, r, c, m) for r in (0, 1) for c in range(1, 8) for m in range(4)}
LL_TEXT = f"""Revision 4
; comment
Bit 1 {F_FF:#010x} 12 SLR0 0 Block=SLICE_X1Y0 Latch=AQ Net={ACC}/a_reg[0]
Bit 10 {F_FF:#010x} 13 SLR0 0 Block=SLICE_X1Y0 Latch=BQ Net={ACC}/b_reg[0]
Bit 11 {F_FF:#010x} 14 SLR0 0 Block=SLICE_X1Y0 Latch=CQ Net={ACC}/nttVer_layerVer_36_U0/zetas81_U/bram_hold_en_1
Bit 2 {F_LUT:#010x} 40 SLR0 0 Block=SLICE_X1Y1 Ram=A:3
Bit 3 {F_LATCH:#010x} 7 SLR0 0 Block=RAMB18_X0Y0 Latch=DOAL0 Net={ACC}/nttVer_layerVer_36_U0/zetas81_U/bram_hold_raw_1
Bit 4 {F_BRAM:#010x} 640 SLR0 0 Block=RAMB18_X0Y0 RAM=B:BIT0
Bit 5 {F_BRAM:#010x} 641 SLR0 0 Block=RAMB18_X0Y0 RAM=B:BIT32
Bit 6 {F_BRAM:#010x} 900 SLR0 0 Block=RAMB18_X0Y0 RAM=B:BIT4000
Bit 7 {F_BRAM:#010x} 1000 SLR0 0 Block=RAMB18_X0Y0 RAM=B:PARBIT0
Bit 8 {F_SOC:#010x} 3 SLR0 0 Block=SLICE_X1Y200 Latch=AQ Net=hw_fi_i/microblaze_riscv_0/x_reg
Bit 9 {F_SOC:#010x} 99 SLR0 0 Block=SLICE_X1Y201 Ram=B:1
"""


class SimSkr(FakeSkr):
    """FakeSkr plus what the planner asks the server."""

    def pblock_fars(self, name):
        return set(REGION)

    def essential_masks(self):
        m1 = array("I", [0] * 123)
        m1[0] = 0b101
        m2 = array("I", [0] * 123)
        m2[7] = 1 << 30
        soc = array("I", [0] * 123)
        soc[0] = 1
        return {F_ESS1: m1, F_ESS2: m2, F_SOC: soc}

    def bit_count(self, cls, pb):
        # as server 1.0.3 counts: every essential bit, every latch of the region (the hold-pass register and the
        # block-RAM output latch included)
        return {"ess": 3, "ff": 4, "lutram": 1, "bram": 4}[cls]


class TestTargets(unittest.TestCase):
    def test_populations_and_draw(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ll"
            p.write_text(LL_TEXT)
            ll = LL.load(p, Path(d), log=lambda s: None)
            ll2 = LL.load(p, Path(d), log=lambda s: None)  # from the cache
            self.assertEqual(len(ll2.ff[0]), 5)
            pops = Populations(ll, REGION, SimSkr(SimFirmware(), []).essential_masks(), log=lambda s: None)
            self.assertEqual({c: pops.count(c) for c in ("ff", "lutram", "bram", "ess")},
                             {"ff": 2, "lutram": 1, "bram": 4, "ess": 3})
            # ff = the design flip-flops: the block-RAM output latch and the hold pass's register are left out
            self.assertEqual((pops.raw_count("ff"), len(pops.ff_slice)), (4, 3))
            self.assertEqual((pops.excluded["ff_bram_latch"], pops.excluded["ff_hold_pass"]), (1, 1))
            ts = pops.draw({"ess": "all", "ff": "all", "bram": "all"}, seed=1, order="by-class")
            ess = sorted(t.key() for t in ts if t.cls == "ess")
            self.assertEqual(ess, sorted([(F_ESS1, 0, 0), (F_ESS1, 0, 2), (F_ESS2, 7, 30)]))
            ff = {t.key() for t in ts if t.cls == "ff"}
            self.assertEqual(ff, {(F_FF, 0, 12), (F_FF, 0, 13)})
            z = sorted(t.info for t in ts if t.cls == "bram")
            self.assertTrue(len(z) == 4 and all("zetas81_U" in s for s in z) and z[0].startswith("BIT0"))
            self.assertEqual(len({t.id for t in ts}), len(ts))

    def test_classes_partition(self):
        """An essential bit at a flip-flop or LUT-RAM position of the .ll is not drawn as ess (2026-11-20: the .ebd marks
        every one of them essential); the server's count (raw) still includes it, and the caller's masks stay intact."""
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ll"
            p.write_text(LL_TEXT)
            ll = LL.load(p, Path(d), log=lambda s: None)
            masks = SimSkr(SimFirmware(), []).essential_masks()
            m_ff, m_lut = array("I", [0] * 123), array("I", [0] * 123)
            m_ff[0] = (1 << 12) | 1           # the flip-flop a_reg (offset 12) and a configuration bit next to it
            m_lut[1] = 1 << 8                 # the LUT-RAM bit (offset 40)
            m_ff[61], m_lut[62] = 1 << 20, 1  # middle words (clock row): SK-RAFT does not count them as essential
            masks.update({F_FF: m_ff, F_LUT: m_lut})
            pops = Populations(ll, REGION, masks, log=lambda s: None)
            self.assertEqual((pops.raw_count("ess"), pops.count("ess")), (8, 4))
            self.assertEqual((pops.excluded["ess_ff"], pops.excluded["ess_lutram"], pops.excluded["ess_mid_words"]),
                             (1, 1, 2))
            drawn = {t.key() for t in pops.draw({"ess": "all"}, seed=2)}
            self.assertIn((F_FF, 0, 0), drawn)
            self.assertNotIn((F_FF, 0, 12), drawn)
            self.assertNotIn((F_LUT, 1, 8), drawn)
            self.assertFalse({k for k in drawn if 60 <= k[1] <= 62})
            self.assertEqual((m_ff[0], m_lut[1], m_ff[61], m_lut[62]), ((1 << 12) | 1, 1 << 8, 1 << 20, 1))


# ------------------------------------------------------------------------------------------------------------------------
class TestCampaign(unittest.TestCase):
    def make(self, d: Path, gate_fail_at=None, timing="idle", extra_sets=()):
        files = {}
        for k, name in (("bit", "x.bit"), ("ll", "x.ll"), ("ebd", "x.ebd"), ("xdc", "x.xdc")):
            files[k] = Path(d) / name
            files[k].write_text(LL_TEXT if k == "ll" else k)
        sets = [f'skraft.{k}="{p.as_posix()}"' for k, p in files.items()]
        sets += ["workload.vectors=2", f'skraft.timing="{timing}"', 'campaign.order="by-class"',
                 # these tests predate the gates and the audit (TestCampaignFiles covers them); the freeze count of
                 # gate_fail_at assumes no audit reads
                 "campaign.require_q4=false", "campaign.require_q10=false", "campaign.require_q12=false",
                 "campaign.require_q13=false", "campaign.require_qualification=false", "campaign.audit_every=0"]
        sets += list(extra_sets)
        cfg = C.load(None, sets)
        fw = SimFirmware()
        skr = SimSkr(fw, sorted(REGION | {F_BRAM, F_SOC}), gate_fail_at)
        link = Link(serial_obj=FakeSerial(fw), timeout=1.0)
        logs = []
        rig = Rig(cfg, logs.append, link=link, skr=skr)
        rig.observer = Observer(skr, cfg, logs.append)
        return cfg, fw, skr, rig, logs

    def test_idle_campaign(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            info = rig.prepare()
            self.assertEqual(len(info["vectors"]), 2)
            self.assertEqual(info["vectors"][0]["neg_code"], -1)
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 3, "ff": 2, "lutram": 1, "bram": 1}, 5, "by-class",
                               Path(d) / "cache")
            by = {}
            for t in ts:
                by.setdefault(t.cls, []).append(t)
            eff = {by["ess"][0].key(): "sign", by["ess"][1].key(): "none", by["ess"][2].key(): "verify"}
            ffs = sorted(by["ff"], key=lambda t: t.key())
            eff[ffs[0].key()] = "transient"      # a_reg
            eff[ffs[1].key()] = "latent"         # b_reg
            eff[by["lutram"][0].key()] = "hang"
            eff[by["bram"][0].key()] = "verify"
            fw.effects = eff
            res = Runner(rig, store, "idle", logs.append).run()
            self.assertEqual(res["faults"], len(ts))
            rows = {int(r["id"]): r for r in store.results()}
            out = {t.id: rows[t.id] for t in ts}
            self.assertEqual((out[by["ess"][0].id]["outcome"], out[by["ess"][0].id]["pattern"]), ("SDC", "PERSISTENT"))
            self.assertEqual(out[by["ess"][0].id]["repair"], "flipback")
            self.assertEqual(out[by["ess"][0].id]["restored"], "1")
            self.assertEqual(out[by["ess"][1].id]["outcome"], "MASKED")
            self.assertEqual(out[by["ess"][2].id]["kinds"], "VER_FALSE_REJECT")
            self.assertEqual((out[ffs[0].id]["outcome"], out[ffs[0].id]["pattern"]), ("SDC", "TRANSIENT"))
            self.assertEqual((out[ffs[1].id]["outcome"], out[ffs[1].id]["recovery"]), ("LATENT", "reset"))
            self.assertEqual((out[by["lutram"][0].id]["outcome"], out[by["lutram"][0].id]["recovery"]),
                             ("DUE_HANG", "reset"))
            z = out[by["bram"][0].id]
            # host 3.5.0: block RAM is never observed (the server masks its readback) and is flipped back blind, once
            self.assertEqual((z["outcome"], z["obs"], z["persisted"], z["restored"], z["repair"], z["recovery"]),
                             ("SDC", "", "", "", "flipback", ""))
            self.assertTrue(all(r["obs"] == SEEN for r in out.values() if r["cls"] != "bram"),
                            [r["obs"] for r in out.values()])
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0, "a flip was left in place")
            self.assertEqual(skr.programs, 0)
            # resume: nothing left
            self.assertEqual(Runner(rig, store, "idle", logs.append).run()["faults"], 0)
            from mldsafi.stats import summarize
            s = summarize(store.results(), store.manifest())
            self.assertIn("| ess | idle | 3 |", s)

    def test_during_and_infra(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d), gate_fail_at={5}, timing="during")
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 3}, 9, "by-class", Path(d) / "cache")
            fw.effects = {ts[0].key(): "sign"}
            Runner(rig, store, "during", logs.append).run()
            rows = store.results()
            self.assertTrue(all(r["timing"].startswith("during") for r in rows))
            self.assertTrue(any(r["outcome"] == "INFRA" for r in rows), [r["outcome"] for r in rows])
            last = {int(r["id"]): r for r in rows}
            self.assertTrue(all(r["outcome"] != "INFRA" for r in last.values()))
            self.assertEqual(last[ts[0].id]["outcome"], "SDC")
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_watchdog_crash(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ff": 2}, 3, "by-class", Path(d) / "cache")
            fw.effects = {ts[0].key(): "crash"}
            Runner(rig, store, "idle", logs.append).run()
            r = {int(x["id"]): x for x in store.results()}[ts[0].id]
            self.assertEqual((r["outcome"], r["boot"], r["recovery"]), ("DUE_CRASH", "in_burst", "wdt"))

    def test_config_hang_flipback_then_reset(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 1}, 4, "by-class", Path(d) / "cache")
            fw.effects = {ts[0].key(): "hang"}
            Runner(rig, store, "idle", logs.append).run()
            r = store.results()[-1]
            self.assertEqual((r["outcome"], r["repair"], r["recovery"]), ("DUE_HANG", "flipback", "reset"))
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_stop_file(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            plan_campaign(rig, store, {"ess": 3}, 1, "by-class", Path(d) / "cache")
            (store.dir / "STOP").write_text("")
            self.assertEqual(Runner(rig, store, "idle", logs.append).run()["faults"], 0)

    def test_recovery_goes_on_after_a_failing_rung(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 1}, 4, "by-class", Path(d) / "cache")

            class FakeSkraftError(Exception):
                pass

            def refuse(far, words):
                raise FakeSkraftError("failed to write the frame")
            skr._sk = types.SimpleNamespace(SkraftError=FakeSkraftError)
            skr.write_frame = refuse
            fw.effects = {ts[0].key(): "sign"}
            with skr.frozen():
                skr.inject_at(*ts[0].key(), "ess")
            runner = Runner(rig, store, "idle", logs.append)
            # an SK-RAFT error fails that rung only: the next rung repairs
            self.assertEqual(runner.recover(ts[0], {ts[0].far: [0] * 123}, rungs=["frame", "program"]), "program")
            self.assertEqual(skr.programs, 1)
            self.assertTrue(any("recovery rung frame: FakeSkraftError" in s for s in logs), logs)
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_q7_drills_leave_no_flip_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 3}, 4, "by-class", Path(d) / "cache")
            # every drill's flip breaks every signature, as on the board (2026-11-19: main_clean False in all of them)
            fw.effects = {t.key(): "sign" for t in ts}
            r = Q.q7_drills(rig, Runner(rig, store, "idle", logs.append), ts[:3], logs.append)
            self.assertTrue(r["pass"], r)
            self.assertEqual(set(r["rungs"]), {"frame", "reset"})
            f, rs = r["rungs"]["frame"], r["rungs"]["reset"]
            self.assertTrue(f["pass"] and f["restored"] and "cleanup" not in f, f)
            # reset as the campaign uses it: the bit flipped back first, then the reset; no clean-up needed
            self.assertTrue(rs["pass"] and rs["restored"] and not rs["main_clean"] and rs["used"] == "reset", rs)
            self.assertNotIn("cleanup", rs)
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0, "a drill left its flip in place")
            self.assertTrue(rig.check().clean)

    def test_q7_stops_when_the_cleanup_cannot_clean(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 3}, 4, "by-class", Path(d) / "cache")
            skr.write_frame = lambda far, words: None   # the frame write does not take effect
            fw.effects = {t.key(): "sign" for t in ts}
            with self.assertRaises(StopRun):
                Q.q7_drills(rig, Runner(rig, store, "idle", logs.append), ts[:3], logs.append)

    def test_q7_stops_cleanly_when_the_cleanup_raises(self):
        from mldsafi.skr import GateError
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.make(Path(d))
            rig.prepare()
            store = Store(Path(d) / "camp")
            ts = plan_campaign(rig, store, {"ess": 3}, 4, "by-class", Path(d) / "cache")

            def dead_gate(far, words):   # the gate does not come back (as after the server's scrub, 2026-11-19)
                raise GateError("clock gate did not read back 1")
            skr.write_frame = dead_gate
            fw.effects = {t.key(): "sign" for t in ts}
            with self.assertRaises(StopRun) as cm:   # a StopRun (QUALIFY FAIL, reprogram), not a GateError traceback
                Q.q7_drills(rig, Runner(rig, store, "idle", logs.append), ts[:3], logs.append)
            self.assertIn("GateError", str(cm.exception))


class TestPool(unittest.TestCase):
    """The input pool (DESIGN.md, D3 / D4 / D7)."""

    @classmethod
    def setUpClass(cls):
        from mldsafi.pool import Pool
        cls.pool = Pool.build(7, 2, 6, log=lambda s: None)   # 2 keys x 6 vectors

    def test_build_is_seeded_and_valid(self):
        from mldsafi.pool import REGIONS, Pool
        p = self.pool
        self.assertEqual(Pool.build(7, 2, 6, log=lambda s: None).digest(), p.digest())   # reproducible from the seed
        nist_keys, nist_v = ref.nist()
        self.assertEqual((p.keys[0].sk, p.vectors[0][0].sig), (nist_keys.sk, nist_v.sig))  # the ACVP anchor
        self.assertNotEqual(p.keys[1].pk, p.keys[0].pk)
        v = p.vectors[1]
        self.assertEqual((len(v[1].msg), len(v[2].msg), len(v[3].ctx), len(v[4].ctx)), (1, ref.MAX_MLEN, 0, 255))
        self.assertEqual(v[4].rnd, bytes(32))                         # m % 4 == 0: deterministic signing
        self.assertNotEqual(v[1].rnd, bytes(32))                      # otherwise hedged
        for k, vs in enumerate(p.vectors):
            for m, x in enumerate(vs):
                self.assertTrue(ref.verify(p.keys[k].pk, x.msg, x.ctx, x.sig), x.name)
                self.assertFalse(ref.verify(p.keys[k].pk, x.msg, x.ctx, x.neg_sig()), x.name)
                if (k, m) != (0, 0):
                    lo, hi = REGIONS[m % 3]                           # c~, z, h in turn
                    self.assertTrue(lo <= x.neg_off and x.neg_off + 4 <= hi, (x.name, x.neg_off))

    def test_draw(self):
        p = self.pool
        k, ms = p.draw(1, 5, 4)
        self.assertEqual((k, ms), p.draw(1, 5, 4))                    # the same ident, the same inputs
        self.assertTrue(0 <= k < 2 and len(set(ms)) == 4 and list(ms) == sorted(ms))
        self.assertGreater(len({p.draw(1, i, 4) for i in range(20)}), 1)

    def test_same_bit_same_inputs_in_both_twins(self):
        from mldsafi.targets import Target
        p = self.pool
        a = Target(id=3, cls="ff", far=0x1504, word=0, bit=12, timing="idle")      # idle_all's plan id
        b = Target(id=8812, cls="ff", far=0x1504, word=0, bit=12, timing="during")  # the same bit in during_all
        c = Target(id=3, cls="ff", far=0x1504, word=0, bit=13, timing="idle")       # another bit
        self.assertEqual(p.draw(42, input_ident(a), 4), p.draw(42, input_ident(b), 4))
        self.assertNotEqual(input_ident(a), input_ident(c))

    def test_golden_run_then_rotation(self):
        from mldsafi.pool import golden_run
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "pool.json"
            self.pool.save(path)
            cfg, fw, skr, rig, logs = TestCampaign.make(self, Path(d), extra_sets=[f'workload.pool="{path.as_posix()}"'])
            rig.prepare()
            self.assertEqual(rig.cur_set, (0, (0, 1)))
            store = Store(Path(d) / "camp")
            plan_campaign(rig, store, {"ess": 3, "ff": 2}, 3, "by-class", Path(d) / "cache")  # the sim region: 3 ess
            res = Runner(rig, store, "idle", logs.append).run()
            self.assertEqual(res["faults"], 0)                        # refused: no golden run yet (D7)
            self.assertIn("golden run", res["reason"])
            golden_run(rig.board, rig.pool, rig.gk, logs.append)
            self.assertTrue(rig.pool.golden_complete(rig.gk))
            rig.cur_set = None
            rig.reinit()
            fw.effects = {}
            res = Runner(rig, store, "idle", logs.append).run()
            self.assertEqual(res["faults"], 5)
            rows = store.results()
            seed = rig.cfg["campaign"]["seed"]
            byid = {t.id: t for t in store.plan()}
            for r in rows:                                            # each fault the draw of its target, in the row
                k, ms = rig.pool.draw(seed, input_ident(byid[int(r["id"])]), 2)
                self.assertEqual(r["inputs"], f"k{k}:" + ".".join(map(str, ms)))
                self.assertEqual(r["outcome"], "MASKED")             # no effect set: the golden values hold
            self.assertGreater(len({r["inputs"] for r in rows}), 1)
            ess = {t.key() for t in store.plan() if t.cls == "ess"}   # configuration flips are undone (ff: never)
            self.assertEqual(sum(n % 2 for k, n in fw.flipped.items() if k in ess), 0)


class TestConfig(unittest.TestCase):
    def test_default_idle_and_override(self):
        self.assertEqual(C.load()["skraft"]["timing"], "idle")
        self.assertEqual(C.load(None, ['skraft.timing="during"'])["skraft"]["timing"], "during")
        with self.assertRaises(ValueError):
            C.load(None, ['skraft.timing="sometimes"'])


if __name__ == "__main__":
    unittest.main()
