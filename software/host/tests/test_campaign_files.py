"""Offline tests of the campaign files (README.md, "Campaign files"): sample sizes, the config schema,
per-class draws and timing, the paired "both" timing, the Q4 / Q10 gates, the audit, the resume state, the top-up, the
offline dry run, and `fi.py campaign` end to end on the simulated board."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from mldsafi import cli
from mldsafi import config as C
from mldsafi import qualify as Q
from mldsafi.campaign import (RecoveryFailed, Rig, Runner, Store, fingerprint_id, plan_campaign, write_snapshot,
                              design_fingerprint)
from mldsafi.link import Link
from mldsafi.observer import Observer
from mldsafi.sampling import achieved_margin, draw_indices, leveugle_n, resolve, sub_seed
from mldsafi.state import CampaignState
from mldsafi.targets import LL, Populations

from .sim import FakeSerial, SimFirmware
from .test_host import LL_TEXT, REGION, F_BRAM, F_SOC, SimSkr, TestCampaign, far

FORMULA = {"mode": "formula", "margin": 0.01, "confidence": 0.95, "p": 0.5}


class TestSampling(unittest.TestCase):
    def test_thesis_table(self):
        """tab:sample-sizes of 03_methodology.tex (t = 1.96, p = 0.5)."""
        N = {"ess": 46_373_723, "ff": 172_869, "lutram": 1_658_880, "bram": 5_732_352}
        want = {0.05: {"ess": 385, "ff": 384, "lutram": 385, "bram": 385},
                0.02: {"ess": 2401, "ff": 2369, "lutram": 2398, "bram": 2400},
                0.01: {"ess": 9603, "ff": 9099, "lutram": 9549, "bram": 9588}}
        for e, row in want.items():
            for cls, n in row.items():
                self.assertEqual(leveugle_n(N[cls], e, t=1.96), n, (cls, e))
        self.assertEqual(leveugle_n(None, 0.01, t=1.96), 9604)
        self.assertEqual(leveugle_n(None, 0.01, 0.95), 9604)        # exact t = 1.95996
        self.assertEqual(leveugle_n(46_373_723, 0.01, 0.95), 9602)  # exact t: one less than the table's rounded t
        self.assertEqual(leveugle_n(None, 0.01, 0.99), 16588)
        self.assertEqual(leveugle_n(10, 0.01), 10)

    def test_resolve_modes(self):
        self.assertEqual(resolve(FORMULA, 172_869, "idle")["n"], 9099)
        r = resolve(FORMULA, 172_869, "during")
        self.assertEqual((r["n"], r["N_used"]), (9604, "inf"))      # a fault is a bit and an instant: N infinite
        self.assertEqual(resolve(FORMULA, 172_869, "both")["n"], 9604)
        self.assertEqual(resolve({"mode": "percent", "percent": 0.01}, 46_373_723, "idle")["n"], 4638)
        self.assertEqual(resolve({"mode": "count", "count": 50}, 20, "idle")["n"], 20)
        self.assertEqual(resolve({"mode": "all"}, 1234, "idle")["n"], 1234)
        self.assertEqual(resolve({"mode": "off"}, 1234, "idle")["n"], 0)
        u = resolve(FORMULA, None, "idle")
        self.assertEqual((u["n"], u["n_upper"]), (None, 9604))
        self.assertEqual(resolve(FORMULA, None, "during")["n"], 9604)

    def test_prefix_stable_and_seeded(self):
        a, b = draw_indices(10_000, 50, 7), draw_indices(10_000, 80, 7)
        self.assertEqual(a, b[:50])
        self.assertEqual(draw_indices(10_000, 80, 7, start=50), b[50:])
        self.assertEqual(len(set(b)), 80)
        self.assertNotEqual(a, draw_indices(10_000, 50, 8))
        self.assertEqual(sorted(draw_indices(30, 30, 1)), list(range(30)))
        self.assertNotEqual(sub_seed(1, "ess"), sub_seed(1, "ff"))
        self.assertAlmostEqual(achieved_margin(50, 100, None), 1.959964 * 0.05, places=5)
        self.assertEqual(achieved_margin(5, 10, 10), 0.0)  # a census has no sampling error

    def test_class_draws_are_independent(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ll"
            p.write_text(LL_TEXT)
            ll = LL.load(p, Path(d), log=lambda s: None)
            pops = Populations(ll, REGION, SimSkr(SimFirmware(), []).essential_masks(), log=lambda s: None)
            # ess has 3 bits: 1 and 2 are draws from the stream (prefix-stable); 3 would be a census (a permutation)
            one = pops.draw({"ess": 1, "bram": 2}, seed=3, order="by-class")
            two = pops.draw({"ess": 2, "bram": 2}, seed=3, order="by-class")
            self.assertEqual([t.key() for t in one if t.cls == "bram"], [t.key() for t in two if t.cls == "bram"])
            self.assertEqual([t.key() for t in one if t.cls == "ess"], [t.key() for t in two if t.cls == "ess"][:1])
            both = pops.draw({"bram": {"n": 2, "timing": "both", "observe": 0.5}}, seed=3, order="by-class")
            self.assertEqual([t.timing for t in both], ["idle", "during", "idle", "during"])
            self.assertEqual(both[0].pair, both[1].pair)
            self.assertEqual(both[0].key(), both[1].key())
            self.assertEqual(both[0].observe, both[1].observe)
            again = pops.draw({"bram": {"n": 2, "timing": "both", "observe": 0.5}}, seed=3, order="by-class")
            self.assertEqual([t.observe for t in both], [t.observe for t in again])

    def test_accelerator_only(self):
        """A flip-flop and a block RAM of the SoC placed inside the region (a floorplan mistake) are left out by name."""
        F_FF2, F_LATCH2, F_BRAM2 = far(0, 0, 6), far(0, 0, 7), far(1, 0, 1)
        extra = (f"Bit 20 {F_FF2:#010x} 5 SLR0 0 Block=SLICE_X2Y0 Latch=BQ Net=hw_fi_i/clk_wiz_0/inst/seq_reg1[1]\n"
                 f"Bit 21 {F_LATCH2:#010x} 9 SLR0 0 Block=RAMB18_X1Y0 Latch=DOAL0 "
                 f"Net=hw_fi_i/mbox_pk/bram/U0/inst_blk_mem_gen/raml\n"
                 f"Bit 22 {F_BRAM2:#010x} 70 SLR0 0 Block=RAMB18_X1Y0 RAM=B:BIT3\n")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ll"
            p.write_text(LL_TEXT + extra)
            ll = LL.load(p, Path(d), log=lambda s: None)
            masks = SimSkr(SimFirmware(), []).essential_masks()
            everything = Populations(ll, REGION, masks, log=lambda s: None)
            logs = []
            acc = Populations(ll, REGION, masks, log=logs.append, accel=C.load()["skraft"]["accel_hier"])
            # the slice flip-flops without the hold pass's register: a_reg, b_reg and the clocking wizard's
            self.assertEqual((everything.count("ff"), everything.count("bram")), (3, 5))
            self.assertEqual((acc.count("ff"), acc.count("bram")), (2, 4))
            self.assertEqual({k: acc.excluded[k] for k in ("ff", "bram", "ff_bram_latch", "ff_hold_pass")},
                             {"ff": 2, "bram": 1, "ff_bram_latch": 1, "ff_hold_pass": 1})
            self.assertEqual(acc.raw_count("ff"), 4)
            self.assertTrue(all("mldsa_accelerator" in ll.nets[ll.ff[3][i]] for i in acc.ff))
            self.assertTrue(any("not under the accelerator" in s for s in logs))


class TestCampaignConfig(unittest.TestCase):
    def load(self, text: str, sets=()):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text(text)
            return C.load_campaign(p, sets)

    def test_schema(self):
        cfg = self.load('[campaign]\nname="t"\nseed=1\ntiming="during"\n[sampling]\nmargin=0.02\n'
                        '[classes.ess]\ntiming="idle"\n[classes.ff]\nmargin=0.05\nobserve=false\n'
                        '[classes.lutram]\nmode="count"\ncount=7\nobserve=false\n')
        s = C.class_specs(cfg)
        self.assertEqual((s["ess"]["mode"], s["ess"]["timing"], s["ess"]["margin"]), ("formula", "idle", 0.02))
        self.assertEqual((s["ff"]["timing"], s["ff"]["margin"], s["ff"]["observe"]), ("during", 0.05, False))
        self.assertEqual((s["lutram"]["count"], s["lutram"]["observe"]), (7, False))
        self.assertEqual(C.class_specs(self.load('[campaign]\nname="t"\nseed=1\n[classes.ess]\n',
                                                 ['classes.ess.mode="count"', "classes.ess.count=5"]))["ess"]["count"], 5)

    def test_refusals(self):
        bad = {
            "no seed": '[campaign]\nname="t"\n[classes.ess]\n',
            "no classes": '[campaign]\nname="t"\nseed=1\n',
            "mbu": '[campaign]\nname="t"\nseed=1\nfault_model="mbu"\n[classes.ess]\n',
            "margin 0": '[campaign]\nname="t"\nseed=1\n[classes.ess]\nmargin=0\n',
            "class": '[campaign]\nname="t"\nseed=1\n[classes.dsp]\n',
            "mode": '[campaign]\nname="t"\nseed=1\n[classes.ess]\nmode="some"\n',
            "percent": '[campaign]\nname="t"\nseed=1\n[classes.ess]\nmode="percent"\n',
            "observe": '[campaign]\nname="t"\nseed=1\n[classes.ess]\nobserve=2\n',
            "unknown key": '[campaign]\nname="t"\nseed=1\n[classes.ff]\ninclude="ntt"\n',
            "ff observer during": '[campaign]\nname="t"\nseed=1\n[classes.ff]\ntiming="during"\nobserve=0.01\n',
            "timing": '[campaign]\nname="t"\nseed=1\n[classes.ff]\ntiming="sometimes"\n',
            "name": '[campaign]\nname="a b"\nseed=1\n[classes.ff]\n',
            "cram removed": '[campaign]\nname="t"\nseed=1\n[classes.cram]\n',
            "bram_zetas removed": '[campaign]\nname="t"\nseed=1\n[classes.bram_zetas]\n',
            "not the accelerator": '[campaign]\nname="t"\nseed=1\n[skraft]\npblock="pb_soc"\n[classes.ess]\n',
            "no hierarchy": '[campaign]\nname="t"\nseed=1\n[skraft]\naccel_hier=""\n[classes.ff]\n',
        }
        for why, text in bad.items():
            with self.assertRaises(ValueError, msg=why):
                self.load(text)



# ------------------------------------------------------------------------------------------------------------------------
class SimCase(TestCampaign):
    """The campaign tests' simulated rig, with [classes.*] tables."""

    def rig(self, d: Path, classes: dict, extra=(), gate_fail_at=None):
        sets = []
        for cls, t in classes.items():
            for k, v in t.items():
                sets.append(f"classes.{cls}.{k}={C.toml_value(v)}")
        cfg, fw, skr, rig, logs = self.make(d, gate_fail_at, extra_sets=sets + list(extra))
        rig.prepare()
        return cfg, fw, skr, rig, logs

    def runner(self, rig, store, logs, cache=None):
        return Runner(rig, store, C.campaign_timing(rig.cfg), logs.append, cache_dir=cache)


class TestCampaignFiles(SimCase):
    test_idle_campaign = test_during_and_infra = test_watchdog_crash = None  # inherited from TestCampaign: not again
    test_config_hang_flipback_then_reset = test_stop_file = None

    def test_store_stems_and_plan_columns(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 2, "observe": True},
                                                         "lutram": {"mode": "count", "count": 1, "timing": "both"}})
            store = Store(Path(d) / "2026-01-01_0000_t", "2026-01-01_0000_t")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            self.assertTrue((Path(d) / "2026-01-01_0000_t" / "2026-01-01_0000_t_plan.csv").exists())
            again = Store(Path(d) / "2026-01-01_0000_t")
            self.assertEqual(again.stem, "2026-01-01_0000_t")
            back = again.plan()
            self.assertEqual([(t.timing, t.pair, t.observe, t.pos) for t in back],
                             [(t.timing, t.pair, t.observe, t.pos) for t in ts])
            m = again.manifest()
            self.assertEqual((m["sizing"]["ess"]["n"], m["sizing"]["lutram"]["n"]), (2, 1))
            self.assertEqual(len([t for t in back if t.cls == "lutram"]), 2)
            self.assertEqual(Store(Path(d) / "legacy").stem, "")
            snaps = list((Path(d) / "cache").glob("populations_*.json"))
            self.assertEqual(len(snaps), 1)

    def test_per_class_timing_both_and_q4_gate(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 2, "timing": "idle"},
                                                         "ff": {"mode": "count", "count": 2, "timing": "both", "observe": False}},
                                               ["campaign.require_q4=true"])
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            ffs = [t for t in ts if t.cls == "ff"]
            fw.effects = {ffs[0].key(): "transient"}
            res = self.runner(rig, store, logs).run()
            self.assertTrue(res["stopped"] and "Q4" in res["reason"], res)   # the during half waits ...
            first = store.results()
            self.assertEqual(sorted(x["timing"] for x in first), ["idle"] * 4)  # ... the idle targets ran
            r = self.runner(rig, store, logs)
            r.state.qualify("Q4", {"pass": True}, "")
            res = r.run()
            self.assertFalse(res["stopped"], res)
            rows = store.results()
            self.assertEqual({x["timing"] for x in rows if x["cls"] == "ess"}, {"idle"})
            ff_t = sorted(x["timing"].replace("-late", "") for x in rows if x["cls"] == "ff")
            self.assertEqual(ff_t, ["during", "during", "idle", "idle"])
            self.assertTrue(all(x["pair"] != "" for x in rows if x["cls"] == "ff"))
            self.assertEqual(r.state.d["status"], "done")
            from mldsafi.stats import summarize
            s = summarize(rows, store.manifest(), r.state.d)
            self.assertIn("Paired idle / during", s)
            self.assertIn("Sizing: planned against reached", s)

    def test_during_reads_outside_the_burst(self):
        """At during timing nothing is read while a burst runs (on a build with unheld block-RAM output registers,
        block-RAM reads there broke about 3 % of bursts): the ess column is read before and after the burst, and a flip-flop gets no capture even
        when its plan row asks for one."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 3, "observe": True},
                                                         "ff": {"mode": "count", "count": 2, "observe": False}},
                                               ['campaign.timing="during"', "campaign.require_q4=false"])
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            for t in ts:
                if t.cls == "ff":
                    t.observe = 1                    # an older plan row that asks for a capture
            store.write_plan(ts, store.manifest())
            fw.effects = {ts[0].key(): "sign"}
            reads, captures = [], []
            orig_range, orig_all = skr.read_range, skr.read_all

            def read_range(lo, hi):
                reads.append(fw.burst is not None)   # True = a burst is running
                return orig_range(lo, hi)

            def read_all(capture):
                captures.append(capture)
                return orig_all(capture)
            skr.read_range, skr.read_all = read_range, read_all
            self.runner(rig, store, logs).run()
            self.assertTrue(reads and not any(reads), reads)
            self.assertEqual(captures, [])
            rows = {int(x["id"]): x for x in store.results()}
            ess = [rows[t.id] for t in ts if t.cls == "ess"]
            self.assertTrue(all(r["obs"] == "SEEN" and r["restored"] == "1" for r in ess), ess)
            self.assertEqual(rows[ts[0].id]["outcome"], "SDC")
            self.assertTrue(all(rows[t.id]["obs"] == "" for t in ts if t.cls == "ff"))
            # every configuration flip undone (flip-flops are not repaired: on the board the design overwrites them)
            self.assertEqual(sum(fw.flipped.get(t.key(), 0) % 2 for t in ts if t.cls == "ess"), 0)

    def test_q10_gate_and_check(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"bram": {"mode": "count", "count": 2}},
                                               ["campaign.require_q10=true"])
            store = Store(Path(d) / "c", "c")
            plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs)
            res = r.run()
            self.assertTrue(res["stopped"] and "Q10" in res["reason"], res)
            ctrl = [t for t in store.plan()][:1]
            fw.effects = {ctrl[0].key(): "sign"}            # a twiddle bit: every signing fails while it is flipped
            q = Q.q10_bram(rig, r, ctrl, logs.append)
            self.assertTrue(q["pass"], q)
            self.assertEqual((q["failed_main"], q["persisted"], q["restored"]), (1, 1, 1))
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)
            self.assertEqual(skr.programs, 0)

    def test_audit_finds_and_restores_a_leftover_flip(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 3}}, ["campaign.audit_every=2"])
            store = Store(Path(d) / "c", "c")
            plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs)
            orig = r.run_fault
            stray = (far(0, 0, 3), 1, 1)
            placed = []

            def run_fault(t, attempt):
                row = orig(t, attempt)
                if not placed:
                    fw.flipped[stray] = 1  # a flip nothing repaired, once
                    placed.append(t.id)
                return row
            r.run_fault = run_fault
            r.run()
            audits = r.state.d["audits"]
            self.assertEqual([a["clean"] for a in audits], [False, True])
            self.assertEqual((audits[0]["n_bits"], audits[0]["left_after_restore"]), (1, 0))
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)
            self.assertIn("AUDIT", store.events_p.read_text())

    def test_resume_inflight_state_and_rebuild(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 3}})
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs)
            self.assertTrue(r.run(limit=1)["stopped"])
            done = {int(x["id"]) for x in store.results()}
            nxt = next(t for t in ts if t.id not in done)
            r.state.begin(nxt.id, 1)          # the session dies during this fault: no row
            r.state.use_program()
            r2 = self.runner(rig, store, logs)  # a new session: the state is read back
            self.assertEqual(r2.state.d["programs_used"], 1)
            self.assertEqual(r2.state.inflight["id"], nxt.id)
            res = r2.run()
            self.assertFalse(res["stopped"], res)
            rows = [x for x in store.results() if int(x["id"]) == nxt.id]
            self.assertEqual([(x["attempt"], x["outcome"]) for x in rows][0], ("1", "INFRA"))
            self.assertIn("interrupted", rows[0]["error"])
            self.assertEqual(rows[-1]["attempt"], "2")
            self.assertEqual(len({x["id"] for x in store.results() if x["outcome"] != "INFRA"}), 3)
            counts = r2.state.d["counts"]
            store.state_p.unlink()             # a lost state file is rebuilt from results.csv
            (store.dir / "qualify_20260101_000000.json").write_text(json.dumps({"Q4": {"pass": True}}))
            st = CampaignState.load_or_rebuild(store, "x")
            self.assertEqual(st.d["counts"], counts)
            self.assertTrue(st.passed("Q4"))

    def test_topup_replaces_infra(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 2}})
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs, cache=Path(d) / "cache")
            orig = r.run_fault
            bad = ts[0].id

            def run_fault(t, attempt):
                if t.id == bad:
                    return {"id": t.id, "cls": t.cls, "far": f"{t.far:#010x}", "word": t.word, "bit": t.bit,
                            "attempt": attempt, "timing": "idle", "outcome": "INFRA", "error": "simulated",
                            "t_total_ms": 1.0}
                return orig(t, attempt)
            r.run_fault = run_fault
            res = r.run()
            self.assertFalse(res["stopped"], res)
            plan = store.plan()
            self.assertEqual(len(plan), 3)                # one target added
            self.assertEqual(plan[-1].pos, 2)             # the next position of the same stream
            valid = {x["id"] for x in store.results() if x["outcome"] != "INFRA"}
            self.assertEqual(len(valid), 2)
            self.assertEqual(store.manifest()["sizing"]["ess"]["n_drawn"], 3)
            self.assertIn("TOPUP", store.events_p.read_text())


class TestRepair(SimCase):
    """No flip stays in place after a fault (DESIGN.md, D8; host 3.1.0): a
    block-RAM flip is undone also after a hang, a flip-back is checked, and what a reset cannot clean is reprogrammed.
    Host 3.5.0: block RAM is never read (the server masks it) and is flipped back blind, once."""
    test_idle_campaign = test_during_and_infra = test_watchdog_crash = None  # inherited from TestCampaign: not again
    test_config_hang_flipback_then_reset = test_stop_file = None

    def one(self, d: Path, cls: str, effect: str, gate_fail_at=None):
        cfg, fw, skr, rig, logs = self.rig(d, {cls: {"mode": "count", "count": 1, "observe": cls != "bram"}},
                                           gate_fail_at=gate_fail_at)
        store = Store(d / "c", "c")
        t = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", d / "cache")[0]
        fw.effects = {t.key(): effect}
        return fw, skr, rig, logs, store, t

    def test_bram_hang_flipback_then_reset(self):
        """A twiddle-ROM flip that hangs a sign: flipped back before the reset, no programming (it was #186629)."""
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "stuck")
            boots = fw.boots
            self.runner(rig, store, logs).run()
            r = store.results()[-1]
            self.assertEqual((r["outcome"], r["obs"], r["repair"], r["persisted"], r["restored"], r["recovery"]),
                             ("DUE_HANG", "", "flipback", "", "", "reset"), r)
            self.assertEqual(skr.programs, 0)
            self.assertEqual(fw.boots - boots, 1, "one reset, not a second one from the frame rung")
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_bram_flipback_that_does_not_take_is_reprogrammed(self):
        """Nothing reads the block RAM (host 3.5.0): a flip-back that did not take shows in the post-check, and the
        ladder ends in programming (a reset and the frame rung cannot restore block-RAM content)."""
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "verify")
            skr.no_flipback = {t.key()}
            self.runner(rig, store, logs).run()
            r = store.results()[-1]
            self.assertEqual((r["outcome"], r["repair"], r["restored"], r["recovery"]),
                             ("SDC", "flipback", "", "program"), r)
            self.assertEqual(skr.programs, 1)
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_bram_masked_readback_leaves_no_flip(self):
        """The trap of server 1.0.11: a twiddle bit that holds 1 reads 0 while
        its column is masked, and after an inject_at the column reads another frame, so up to host 3.4.1 a repair
        decided from those reads left the bit flipped and every later signing failed until reprogramming. Host 3.5.0
        reads nothing and flips back once: the next signings are clean, without programming."""
        from tests.sim import is_bram
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "sign")
            skr.bram_init = {t.key()}
            self.runner(rig, store, logs).run()
            r = store.results()[-1]
            self.assertEqual((r["outcome"], r["obs"], r["repair"], r["recovery"]), ("SDC", "", "flipback", ""), r)
            self.assertEqual(fw.flipped.get(t.key(), 0) % 2, 0)
            self.assertEqual(skr.programs, 0)
            self.assertEqual([x for x in skr.log_reads if is_bram(x[0])], [], "a block-RAM column was read")
            self.assertTrue(rig.check().clean and not Q._failed(rig.run_main()))

    def test_bram_plan_row_of_an_earlier_host_is_not_observed(self):
        """A plan written by host 3.4 may carry observe = 1 for block RAM: the runner still does not read it."""
        from tests.sim import is_bram
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "none")
            ts = store.plan()
            for x in ts:
                x.observe = 1
            store.write_plan(ts, store.manifest())
            self.runner(rig, store, logs).run()
            r = store.results()[-1]
            self.assertEqual((r["obs"], r["repair"]), ("", "flipback"), r)
            self.assertEqual([x for x in skr.log_reads if is_bram(x[0])], [])

    def test_ess_flipback_that_does_not_take_writes_the_column_back(self):
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "ess", "none")
            skr.no_flipback = {t.key()}
            self.runner(rig, store, logs).run()
            r = store.results()[-1]
            self.assertEqual((r["outcome"], r["restored"], r["recovery"]), ("MASKED", "0", "frame"), r)
            self.assertEqual(skr.programs, 0)
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)

    def test_bram_infra_is_reprogrammed(self):
        """A failed injection: whether the content flip happened is unknown, and the audit cannot see block RAM."""
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "none", gate_fail_at={1})
            self.runner(rig, store, logs).run()
            rows = store.results()
            self.assertEqual([(x["outcome"], x["recovery"]) for x in rows][0], ("INFRA", "program"), rows)
            self.assertEqual(rows[-1]["outcome"], "MASKED")
            self.assertEqual(skr.programs, 1)

    def test_frame_rung_skips_block_ram(self):
        with tempfile.TemporaryDirectory() as d:
            fw, skr, rig, logs, store, t = self.one(Path(d), "bram", "none")
            boots = fw.boots
            with self.assertRaises(RecoveryFailed):   # nothing to write: the rung is skipped, not a second reset
                self.runner(rig, store, logs).recover(t, {t.far: [0] * 123}, rungs=["frame"])
            self.assertEqual(fw.boots, boots)

    def test_audit_reprograms_when_the_write_back_does_not_clean(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 3}}, ["campaign.audit_every=2"])
            store = Store(Path(d) / "c", "c")
            plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs)
            orig = r.run_fault
            stray = (far(0, 0, 3), 1, 1)
            placed = []

            def run_fault(t, attempt):
                row = orig(t, attempt)
                if not placed:
                    fw.flipped[stray] = 1         # a flip nothing repaired, once
                    skr.write_frame = lambda far_, words: None   # and the audit's write-back does not take
                    placed.append(t.id)
                return row
            r.run_fault = run_fault
            r.run()
            a = r.state.d["audits"][0]
            self.assertEqual((a["clean"], a["left_after_restore"], a["recovery"]), (False, 1, "program"), a)
            self.assertEqual(skr.programs, 1)
            self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0)


class TestWorkload(SimCase):
    """workload.signs / verifies / negatives: one interleaved burst."""
    test_idle_campaign = test_during_and_infra = test_watchdog_crash = None  # inherited from TestCampaign: not again
    test_config_hang_flipback_then_reset = test_stop_file = None

    def test_config_rules(self):
        base = C.load()   # DESIGN.md D1 / D2: 4 sets of S V N, one round over the 4 vectors
        self.assertEqual(C.workload_segments(base), [(1, 7)])
        self.assertIn("4 signs + 4 verifies + 4 negative verifies, interleaved: 1 burst of 12 ops (per vector S V N)",
                      C.workload_text(base))
        verify_only = C.load(None, ["workload.signs=0"])
        self.assertEqual(C.workload_segments(verify_only), [(1, 6)])             # per vector V N
        only = C.load(None, ["workload.verifies=0", "workload.negatives=0"])
        self.assertEqual(C.workload_segments(only), [(1, 1)])                    # signs only
        legacy = {"workload": {"vectors": 4, "rounds": 2, "ops": "SVN"}}           # a pilot manifest: read as it was
        self.assertEqual(C.workload_counts(legacy), {"signs": 8, "verifies": 8, "negatives": 8})
        self.assertEqual(C.workload_segments(legacy), [(2, 7)])
        bad = {"unequal interleaved": ["workload.signs=12"],
               "not a multiple": ["workload.signs=10", "workload.verifies=10", "workload.negatives=10"],
               "blocked removed": ['workload.order="blocked"'],
               "old and new keys": ["workload.rounds=2"],
               "nothing": ["workload.signs=0", "workload.verifies=0", "workload.negatives=0"],
               "order": ['workload.order="random"'],
               "too many ops": ["workload.signs=140", "workload.verifies=140", "workload.negatives=140"]}
        for why, sets in bad.items():
            with self.assertRaises(ValueError, msg=why):
                C.load(None, sets)

    def test_merge_reports(self):
        from mldsafi.board import BurstReport, OpRecord, merge_reports
        def rep(n, failed, cap=None, recs=()):
            return BurstReport(1, n, n, n - len(failed), len(failed), 0, 0, 1000, 800, (10, 20), (0xFFFFFFFF, 0),
                               failed[0] if failed else None, failed[-1] if failed else None, cap, list(failed),
                               [OpRecord(o, 0, 0, 1, 0, 0, 5, 0, 0, 0) for o in recs])
        m = merge_reports([(0, rep(8, [1], cap=1, recs=[1])), (8, rep(8, [0, 7], recs=[0, 7]))])
        self.assertEqual((m.n_planned, m.n_fail, m.failed_ops, m.first_fail, m.last_fail, m.capture_op),
                         (16, 3, [1, 8, 15], 1, 15, 1))
        self.assertEqual([r.op for r in m.records], [1, 8, 15])
        self.assertEqual((m.total_cycles, m.cyc_sign, m.cyc_verify), (2000, (10, 20), (0xFFFFFFFF, 0)))

    def test_busy_share(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 1}})
            info = rig.prepare()
            share = info["busy_share"]
            self.assertAlmostEqual(sum(share.values()), 1.0, places=2)
            self.assertIn("interleaved", info["workload"])


# ------------------------------------------------------------------------------------------------------------------------
class SimRigFactory:
    """Stands in for campaign.Rig inside the CLI: the simulated firmware and SK-RAFT session."""

    def __init__(self):
        self.fw = SimFirmware()

    def __call__(self, cfg, log):
        fw = self.fw
        skr = SimSkr(fw, sorted(REGION | {F_BRAM, F_SOC}))
        rig = Rig(cfg, log, link=Link(serial_obj=FakeSerial(fw), timeout=1.0), skr=skr)

        def open_skraft(program=True):
            rig.observer = Observer(skr, cfg, log)
        rig.open_skraft = open_skraft
        return rig


class TestCliCampaign(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old_rig, self.old_cache = cli.Rig, cli.CACHE
        cli.Rig, cli.CACHE = SimRigFactory(), self.d / "cache"
        files = {}
        for k, name in (("bit", "x.bit"), ("ll", "x.ll"), ("ebd", "x.ebd"), ("xdc", "x.xdc")):
            files[k] = self.d / name
            files[k].write_text(LL_TEXT if k == "ll" else k)
        self.files = files

    def tearDown(self):
        cli.Rig, cli.CACHE = self.old_rig, self.old_cache
        self.tmp.cleanup()

    def toml(self, extra: str = "") -> Path:
        p = self.d / "c.toml"
        sk = "\n".join(f'{k} = "{v.as_posix()}"' for k, v in self.files.items())
        p.write_text(f'[campaign]\nname = "t"\nseed = 7\nrequire_qualification = false\nresults_dir = "{(self.d / "results").as_posix()}"\n'
                     f'audit_every = 2\n{extra}\n[skraft]\n{sk}\n[workload]\nvectors = 2\n'
                     '[classes.ess]\nmode = "count"\ncount = 3\nobserve = true\n'
                     '[classes.ff]\nmode = "count"\ncount = 2\ntiming = "during"\nobserve = false\n')
        return p

    def run_cli(self, *args) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def test_dry_run_offline(self):
        p = self.toml()
        fp = design_fingerprint(self.files)
        # ff under the rules of host 3.4.0 (2026-12-01: without the FI build's instrumentation registers)
        write_snapshot(self.d / "cache", fp, "mldsa_accel_fi",
                       {"ess": {"host": 44_519_491, "host_raw": 46_373_723, "server": 46_359_488,
                                "rules": "2026-11-20b"},
                        "ff": {"host": 163_153, "host_raw": 175_814, "server": 175_814, "rules": "2026-12-01"}}, "sim")
        p.write_text(p.read_text().replace('mode = "count"\ncount = 3', 'mode = "formula"')
                     .replace('mode = "count"\ncount = 2', 'mode = "formula"'))
        code, out = self.run_cli("campaign", str(p), "--dry")
        self.assertEqual(code, 0, out)
        self.assertIn("9,602", out)       # ess at idle: N = the bits
        self.assertIn("46,373,723 / 46,359,488", out)   # the server's count against the host's, before the exclusion
        self.assertIn("drawn from 44,519,491 (without the .ll state bits and the frames' middle words)", out)
        self.assertIn("9,604", out)       # ff during: N infinite
        self.assertNotIn("no count of", out)
        # an ess count of the first 2026-11-20 rule (no middle-word exclusion, no "rules") is not used
        write_snapshot(self.d / "cache", fp, "mldsa_accel_fi",
                       {"ess": {"host": 44_541_974, "host_raw": 46_373_723, "server": 46_359_488}}, "sim")
        code, out = self.run_cli("campaign", str(p), "--dry")
        self.assertEqual(code, 0, out)
        self.assertNotIn("44,541,974", out)
        self.assertIn("no count of ess under the current population rules", out)
        # an ff count of the 2026-11-20 rule (hold registers still in the class) is not used either (host 3.4.0)
        write_snapshot(self.d / "cache", fp, "mldsa_accel_fi",
                       {"ess": {"host": 44_519_491, "host_raw": 46_373_723, "server": 46_359_488,
                                "rules": "2026-11-20b"},
                        "ff": {"host": 167_211, "host_raw": 172_869, "server": 172_869, "rules": "2026-11-20"}}, "sim")
        code, out = self.run_cli("campaign", str(p), "--dry")
        self.assertEqual(code, 0, out)
        self.assertNotIn("167,211", out)
        self.assertIn("no count of ff under the current population rules", out)
        self.assertIn("qualification  none for this design", out)
        self.assertIn("Q4 has not passed for this design", out)
        self.assertIn("campaign.seed = 7", out)
        self.assertFalse((self.d / "results").exists(), "a dry run wrote the results folder")

    # the positive control of Q10 and Q16 in the simulation: a block-RAM bit whose flip fails every signing (a twiddle
    # bit), named by qualify.bram_controls (the sim .ll has no last-layer zetas ROMs)
    CONTROL = (F_BRAM, 20, 0)

    def qualify(self, tests: str, *more) -> tuple[int, str]:
        sets = []
        for k, v in self.files.items():
            sets += ["--set", f'skraft.{k}="{v.as_posix()}"']
        c = self.CONTROL
        sets += ["--set", f'campaign.results_dir="{(self.d / "results").as_posix()}"', "--set", "workload.vectors=2",
                 "--set", f'qualify.bram_controls=["{c[0]:#010x}:{c[1]}:{c[2]}"]']
        cli.Rig.fw.effects[c] = "sign"
        return self.run_cli("selftest", "--qualify", "--q", tests, *sets, *more)

    def test_end_to_end_qualify_hold_resume(self):
        p = self.toml("max_faults = 2")
        code, out = self.run_cli("campaign", str(p))
        self.assertEqual(code, 6, out)   # stopped by max_faults: resumable
        folder = next(f for f in (self.d / "results").iterdir() if f.name.endswith("_t"))
        stem = folder.name
        for suffix in ("results.csv", "manifest.json", "plan.csv", "summary.md", "state.json", "campaign.toml"):
            self.assertTrue((folder / f"{stem}_{suffix}").exists(), suffix)
        rows = list((folder / f"{stem}_results.csv").read_text().splitlines())[1:]
        self.assertTrue(all(",ess," in r for r in rows), rows)   # no qualification yet: the during flip-flops wait
        self.assertIn("Q4 has not passed", out)

        # the rig qualification, outside the campaign; Q13 (host 3.4.0) gates the flip-flops at during timing
        code, out = self.qualify("Q0,Q3:2,Q4:3,Q5:2,Q6,Q7,Q8,Q9,Q10,Q13:3")
        self.assertEqual(code, 0, out)
        recs = list((self.d / "results" / "qualification").glob("*/*_qualify.json"))
        self.assertEqual(len(recs), 1)
        rec = json.loads(recs[0].read_text())
        self.assertTrue(all(rec["tests"][k]["pass"] for k in ("Q0", "Q1", "Q4", "Q7", "Q8", "Q10", "Q13")),
                        rec["tests"])
        self.assertEqual(set(rec["tests"]["Q8"]["counts"]), {"ess", "ff", "lutram", "bram"})   # every class
        self.assertEqual(set(rec["seconds"]), {"Q0", "Q1", "Q3", "Q4", "Q5", "Q6", "Q7", "Q8", "Q9", "Q10", "Q13"})
        qdir = recs[0].parent
        summary = (qdir / f"{qdir.name}_summary.md").read_text(encoding="utf-8")
        self.assertIn("**Result: PASS**", summary)
        self.assertIn("| Q4 | clock stopped at a random moment inside a burst (during), no injection | 3 | 0 | pass |",
                      summary)
        self.assertIn("## Q8: populations", summary)
        code, out = self.run_cli("report", str(qdir))   # the report of a qualification folder, written again
        self.assertEqual(code, 0, out)
        self.assertIn(f"# Qualification {qdir.name}", out)

        code, out = self.run_cli("campaign", "--resume", str(folder))
        self.assertEqual(code, 6, out)   # max_faults is a per-session budget: 2 more
        st = json.loads((folder / f"{stem}_state.json").read_text())
        self.assertTrue(st["qualified"]["Q4"]["pass"])
        self.assertEqual(st["qualified"]["Q4"]["source"], str(recs[0]))
        code, out = self.run_cli("campaign", "--resume", str(folder), "--limit", "100")
        self.assertEqual(code, 0, out)
        st = json.loads((folder / f"{stem}_state.json").read_text())
        self.assertEqual((st["status"], len(st["sessions"])), ("done", 3))
        self.assertNotIn("QUALIFY", (folder / "events.log").read_text())   # campaigns do not qualify
        m = json.loads((folder / f"{stem}_manifest.json").read_text())
        self.assertEqual(m["final"]["ess|idle"]["valid"], 3)
        self.assertEqual(sum(v["valid"] for k, v in m["final"].items() if k.startswith("ff|")), 2)
        self.assertIn(str(recs[0]), m["qualification"]["sources"])
        self.assertIn(stem, (self.d / "results" / "index.csv").read_text())
        code, out = self.run_cli("campaign", "--resume", str(folder))
        self.assertEqual(code, 0)          # done: nothing to do
        code, out = self.run_cli("campaign", "--resume", str(folder), "--set", "campaign.seed=8")
        self.assertEqual(code, 8)          # the frozen configuration cannot change ...
        code, out = self.run_cli("campaign", "--resume", str(folder), "--set", "recovery.max_programs_total=20")
        self.assertEqual(code, 0, out)     # ... but the reprogram budget can (the data do not depend on it)
        self.assertIn("RESUME recovery.max_programs_total = 20 (was 10)", (folder / "events.log").read_text())
        self.files["bit"].write_text("another bitstream")
        code, out = self.run_cli("campaign", "--resume", str(folder), "--topup")
        self.assertEqual(code, 8, out)     # another design: refused
        code, out = self.run_cli("status", str(folder))
        self.assertIn("status done", out)

    def test_qualify_full_and_bad_counts(self):
        sets = []
        for k, v in self.files.items():
            sets += ["--set", f'skraft.{k}="{v.as_posix()}"']
        sets += ["--set", f'campaign.results_dir="{(self.d / "results").as_posix()}"', "--set", "workload.vectors=2"]
        code, out = self.run_cli("selftest", "--qualify", "--q", "full", "--set", 'qualify.full="Q0,Q3:2"', *sets)
        self.assertEqual(code, 0, out)
        rec = json.loads(next((self.d / "results" / "qualification").glob("*/*_qualify.json")).read_text())
        self.assertEqual((rec["spec"], sorted(rec["tests"])), ("Q0,Q3:2", ["Q0", "Q1", "Q3"]))
        code, out = self.run_cli("selftest", "--qualify", "--q", "Q11:60m", *sets)
        self.assertEqual(code, 8, out)
        self.assertIn("whole number", out)

    def test_start_gate_golden_run_full_qualification_then_campaign(self):
        """Host 3.5.0, the order of README.md ("Qualification") on the simulated board: a campaign is refused before
        attaching while the qualification is missing; the pool's golden run; the whole qualification (every test, small
        n); then the campaign starts and finishes."""
        from mldsafi.pool import Pool
        pool = self.d / "pool.json"
        Pool.build(7, 2, 6, log=lambda s: None).save(pool)
        p = self.toml()
        p.write_text(p.read_text().replace("require_qualification = false\n", "")
                     .replace("[workload]\nvectors = 2\n", f'[workload]\nvectors = 2\npool = "{pool.as_posix()}"\n'))
        code, out = self.run_cli("campaign", str(p))
        self.assertEqual(code, 8, out)
        self.assertIn("qualification of this design is not complete", out)
        for k in ("Q0 not run", "Q4 not run", "Q13 not run", "Q14 not run", "Q15 not run", "Q16 not run", "Q17 not run"):
            self.assertIn(k, out)
        self.assertFalse((self.d / "results").exists() and any((self.d / "results").glob("*_t")),
                         "a refused campaign made its folder")
        code, out = self.run_cli("selftest", "--qualify", "--q", "Q0,Q16:1",
                                 *[x for k, v in self.files.items() for x in ("--set", f'skraft.{k}="{v.as_posix()}"')],
                                 "--set", f'campaign.results_dir="{(self.d / "results").as_posix()}"',
                                 "--set", "workload.vectors=2", "--set", f'workload.pool="{pool.as_posix()}"')
        self.assertEqual(code, 8, out)                     # Q16 without the pool's golden run: said before attaching
        self.assertIn("no complete golden run", out)
        code, out = self.run_cli("pool", str(p), "--golden")
        self.assertEqual(code, 0, out)
        code, out = self.qualify("Q0,Q2:2,Q3:2,Q4:2,Q5:2,Q6:2,Q7,Q8,Q9,Q10,Q12:2,Q13:2,Q14:2,Q15:2,Q16:1,Q17",
                                 "--set", f'workload.pool="{pool.as_posix()}"')
        self.assertEqual(code, 0, out)
        rec = json.loads(next((self.d / "results" / "qualification").glob("*/*_qualify.json")).read_text())
        self.assertEqual(rec["host"], cli.__version__)
        verdicts = {k: r.get("pass") for k, r in rec["tests"].items()}
        self.assertEqual({k for k, v in verdicts.items() if v is None}, {"Q9"}, verdicts)   # Q9 only times
        self.assertTrue(all(v for k, v in verdicts.items() if k != "Q9"), verdicts)
        summary = next((self.d / "results" / "qualification").glob("*/*_summary.md")).read_text(encoding="utf-8")
        self.assertIn("**Result: PASS**", summary)
        for k in ("Q10", "Q14", "Q15", "Q16", "Q17"):
            self.assertIn(f"| {k} |", summary)
        code, out = self.run_cli("campaign", str(p))
        self.assertEqual(code, 0, out)
        folder = next(f for f in (self.d / "results").iterdir() if f.name.endswith("_t"))
        st = json.loads((folder / f"{folder.name}_state.json").read_text())
        self.assertEqual(st["status"], "done")
        self.assertTrue(st["qualified"]["Q16"]["pass"])

    def seq_toml(self, name: str, timing: str, extra: str = "", recovery: str = "") -> Path:
        p = self.d / f"{name}.toml"
        p.write_text(f'[campaign]\nname = "{name}"\nseed = 7\ntiming = "{timing}"\naudit_every = 4\n{extra}\n'
                     f'[workload]\npool = "{(self.d / "pool.json").as_posix()}"\n'
                     f'[recovery]\nreset_before_fault = true\nlutram_flipback = true\n{recovery}\n'
                     '[classes.ess]\nmode = "count"\ncount = 3\nobserve = true\n'
                     f'[classes.ff]\nmode = "count"\ncount = 2\nobserve = {"false" if timing == "during" else "0.5"}\n'
                     '[classes.lutram]\nmode = "count"\ncount = 1\nobserve = false\n'
                     '[classes.bram]\nmode = "count"\ncount = 2\nobserve = false\n')
        return p

    def run_sequence(self, files, *more) -> tuple[int, str]:
        c = self.CONTROL
        sets = []
        for k, v in self.files.items():
            sets += ["--set", f'skraft.{k}="{v.as_posix()}"']
        sets += ["--set", f'campaign.results_dir="{(self.d / "results").as_posix()}"', "--set", "workload.vectors=2",
                 "--set", f'qualify.bram_controls=["{c[0]:#010x}:{c[1]}:{c[2]}"]']
        cli.Rig.fw.effects[c] = "sign"
        return self.run_cli("sequence", *map(str, files), *sets, *more)

    def test_sequence_one_command(self):
        """fi.py sequence (host 3.5.0) on the simulated board: the preflight, the golden run, the qualification with a Q11
        pass, both campaigns; a stop is continued by running the same command again, a crashed step is retried."""
        from mldsafi.pool import Pool
        from tests.test_bram_during import HEADER, hold_report
        Pool.build(7, 2, 6, log=lambda s: None).save(self.d / "pool.json")
        hold_report(self.d, 0)                                    # every block-RAM port held ...
        (self.d / "instrumentation_ffs.tsv").write_text(HEADER)   # ... and the build's instrumentation list
        a = self.seq_toml("seq_idle", "idle", "max_faults = 5")
        b = self.seq_toml("seq_during", "during")
        q = "Q0,Q2:2,Q3:2,Q4:2,Q5:2,Q6:2,Q7,Q8,Q9,Q10,Q12:2,Q13:2,Q14:2,Q15:2,Q16:1,Q17"
        code, out = self.run_sequence([a, b], "--q", q, "--background", "1", "--dry")
        self.assertEqual(code, 0, out)
        for s in ("ff without the instrumentation flip-flops", "every block-RAM port held", "1. golden run of the pool: "
                  "NEEDED", "2. qualification: NEEDED", "Q11:1", "3. seq_idle: new", "4. seq_during: new"):
            self.assertIn(s, out)
        self.assertFalse((self.d / "results").exists(), "the dry run wrote something")
        bad = self.seq_toml("seq_bad", "idle", recovery="max_programs = 3").read_text().replace(
            "reset_before_fault = true", "reset_before_fault = false")
        (self.d / "seq_bad.toml").write_text(bad)
        code, out = self.run_sequence([a, self.d / "seq_bad.toml"], "--dry")
        self.assertEqual(code, 8, out)
        self.assertIn("PROBLEM  seq_bad: recovery.reset_before_fault must be true", out)

        code, out = self.run_sequence([a, b], "--q", q, "--background", "1")
        self.assertEqual(code, 6, out)                           # seq_idle stops at its limit: not resumed by itself
        self.assertIn("=== golden run: exit 0", out)
        self.assertIn("=== qualification: exit 0", out)
        self.assertIn("sequence: stopped in seq_idle", out)
        rec = json.loads(next((self.d / "results" / "qualification").glob("*/*_qualify.json")).read_text())
        self.assertTrue(rec["tests"]["Q11"]["pass"] and rec["tests"]["Q16"]["pass"], rec["tests"].get("Q11"))
        logs = list((self.d / "results" / "sequences").glob("*_sequence.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("=== qualification", logs[0].read_text(encoding="utf-8"))

        real, calls = cli.cmd_campaign, []

        def flaky(ns, lg):                                        # the first session fails as a broken link would
            calls.append(ns.resume)
            if len(calls) == 1:
                raise cli.LinkError("simulated: no answer")
            return real(ns, lg)
        cli.cmd_campaign = flaky
        try:
            code, out = self.run_sequence([a, b], "--q", q)
        finally:
            cli.cmd_campaign = real
        self.assertNotIn("=== golden run", out)                  # done once: not again
        self.assertNotIn("=== qualification", out)
        self.assertIn("resuming (1 of 2)", out)
        self.assertEqual(code, 0, out)                           # the last 3 faults of seq_idle, then seq_during
        self.assertIn("sequence: every campaign is done", out)
        for name, n in (("seq_idle", 8), ("seq_during", 8)):
            folder = next(f for f in (self.d / "results").iterdir() if f.name.endswith(name))
            st = json.loads((folder / f"{folder.name}_state.json").read_text())
            self.assertEqual(st["status"], "done", name)
            rows = (folder / f"{folder.name}_results.csv").read_text().splitlines()[1:]
            self.assertGreaterEqual(len(rows), n)
            self.assertEqual(len(list((self.d / "results").glob(f"*_{name}"))), 1, "a second folder was started")
        self.assertEqual(sum(v % 2 for k, v in cli.Rig.fw.flipped.items() if k[0] >> 23 & 7 == 1), 0,
                         "a block-RAM flip was left in place")
        code, out = self.run_sequence([a, b], "--q", q)
        self.assertEqual(code, 0, out)
        self.assertIn("seq_idle: done", out)

    def test_sequence_skips_what_lacks_qualification(self):
        """A test that has not passed holds back only the campaigns that need it: here the during tests were left out,
        so the during campaign is skipped and the idle one runs (exit 1: not everything done)."""
        from mldsafi.pool import Pool
        from tests.test_bram_during import HEADER, hold_report
        Pool.build(7, 2, 6, log=lambda s: None).save(self.d / "pool.json")
        hold_report(self.d, 0)
        (self.d / "instrumentation_ffs.tsv").write_text(HEADER)
        a, b = self.seq_toml("seq_idle", "idle"), self.seq_toml("seq_during", "during")
        code, out = self.run_sequence([b, a], "--q", "Q0,Q2:2,Q3:2,Q5:2,Q6:2,Q7,Q8,Q10,Q14:2,Q15:2,Q16:1,Q17",
                                      "--background", "0")
        self.assertEqual(code, 1, out)
        self.assertIn("seq_during: SKIPPED: needs Q4 not run, Q12 not run, Q13 not run", out)
        self.assertIn("seq_idle: done", out)
        self.assertIn("sequence: done except seq_during", out)
        self.assertFalse(list((self.d / "results").glob("*_seq_during")))

    def test_sequence_smoke(self):
        """fi.py sequence --smoke (run_smoke_test.cmd): the preflight, then ONE session that records the pool's golden run
        first and runs every test with small counts, written to results/smoke. It qualifies nothing (not even copied into
        results/qualification) and runs no campaign; the real run then keeps the golden run and still qualifies."""
        import shutil
        from unittest import mock
        from mldsafi.pool import Pool
        from tests.test_bram_during import HEADER, hold_report
        # the shipped smoke list: every test of the qualification (Q1 is the session's own golden check), small counts
        names = [n for n, _ in cli._parse_q(cli.SMOKE_TESTS)]
        self.assertEqual(sorted(names, key=lambda k: int(k[1:])), [f"Q{i}" for i in range(18) if i != 1])
        self.assertEqual(C.load(None)["qualify"]["smoke"], cli.SMOKE_TESTS)
        Pool.build(7, 2, 6, log=lambda s: None).save(self.d / "pool.json")
        hold_report(self.d, 0)
        (self.d / "instrumentation_ffs.tsv").write_text(HEADER)
        a, b = self.seq_toml("seq_idle", "idle"), self.seq_toml("seq_during", "during")
        q = "Q0,Q2:2,Q3:2,Q4:2,Q5:2,Q6:2,Q7,Q8,Q9,Q10,Q12:2,Q13:2,Q14:2,Q15:2,Q16:1,Q11:1,Q17"
        code, out = self.run_sequence([a, b], "--smoke", "--q", q, "--dry")
        self.assertEqual(code, 0, out)
        for s in ("SMOKE TEST (not a qualification", "the pool's golden run (about 7 min; NEEDED", f"small counts: {q}",
                  "qualifies with the full counts"):
            self.assertIn(s, out)
        self.assertFalse((self.d / "results").exists(), "the dry run wrote something")

        with mock.patch.object(cli, "SMOKE_Q11_KEYS", 1):
            code, out = self.run_sequence([a, b], "--smoke", "--q", q)
        self.assertEqual(code, 0, out)
        for s in ("GOLDEN RUN PASS", "SMOKE TEST PASS", "=== smoke test: exit 0", "sequence --smoke: exit 0: PASS"):
            self.assertIn(s, out)
        res = self.d / "results"
        recs = list((res / "smoke").glob("*/*_qualify.json"))
        self.assertEqual(len(recs), 1)
        rec = json.loads(recs[0].read_text())
        self.assertTrue(rec["smoke"] and "12 vectors" in rec["golden"], rec.get("golden"))
        self.assertTrue(all(r["pass"] for r in rec["tests"].values() if isinstance(r, dict) and "pass" in r))
        self.assertEqual((rec["tests"]["Q11"]["keys"], rec["tests"]["Q11"]["vectors_per_pass"]), (1, 6))
        self.assertIn("# Smoke test", next((res / "smoke").glob("*/*_summary.md")).read_text(encoding="utf-8"))
        self.assertFalse(list(res.glob("qualification/*/*_qualify.json")))
        self.assertFalse(list(res.glob("*_seq_*")), "the smoke test ran a campaign")
        self.assertTrue(Pool.load(self.d / "pool.json").golden)          # kept for the real run

        code, out = self.run_sequence([a, b], "--dry")
        self.assertIn("1. golden run of the pool: done", out)
        self.assertIn("2. qualification: NEEDED", out)
        shutil.copytree(recs[0].parent, res / "qualification" / recs[0].parent.name)   # even there it is not one
        code, out = self.run_sequence([a, b], "--dry")
        self.assertIn("2. qualification: NEEDED", out)

    def test_campaign_files_load(self):
        for name in ("idle_all", "during_all"):
            cfg = C.load_campaign(C.HOST / "campaigns" / f"{name}.toml")
            s = C.class_specs(cfg)
            self.assertEqual(cfg["campaign"]["seed"], 42)
            self.assertEqual(cfg["campaign"]["max_hours"], 64)
            # every class statistical; ff was a census before
            want = {"ess": "formula", "ff": "formula", "lutram": "formula", "bram": "formula"}
            if name == "during_all":   # no flip-flop capture inside a burst (DESIGN.md, D9); bram since host 3.4.0
                self.assertIs(s["ff"]["observe"], False)
            self.assertIs(s["bram"]["observe"], False)   # host 3.5.0: the server masks block-RAM content readback
            self.assertTrue(cfg["campaign"]["require_qualification"])
            self.assertEqual({c: v["mode"] for c, v in s.items()}, want)
            self.assertEqual({v["timing"] for v in s.values()}, {name.split("_")[0]})


if __name__ == "__main__":
    unittest.main()
