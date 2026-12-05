"""recovery.reset_before_fault (DESIGN.md, D11; host 3.2.0) on the simulated board: the reset and the clean check burst
before every fault, Q6 repeated, and Q11 with the reset before every set."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mldsafi import config as C
from mldsafi import qualify as Q
from mldsafi.campaign import Runner, Store, plan_campaign
from mldsafi.pool import Pool, golden_run

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here

ON = ["recovery.reset_before_fault=true"]


class TestResetBeforeFault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_two_ff(self, extra):
        """Two flip-flop faults: the first leaves hidden state (sim "residue"), the second is masked by itself."""
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=extra)
        rig.prepare()
        store = Store(self.d / "camp")
        ts = plan_campaign(rig, store, {"ff": 2}, 3, "by-class", self.d / "cache")
        order = [t.id for t in store.plan()]
        first, second = (next(t for t in ts if t.id == i) for i in order)
        fw.effects = {first.key(): "residue", second.key(): "none"}
        boots0 = fw.boots
        res = Runner(rig, store, "idle", logs.append).run()
        rows = {int(r["id"]): r for r in store.results()}
        return res, rows[first.id], rows[second.id], fw.boots - boots0

    def test_residue_reaches_the_next_fault_without_the_reset(self):
        res, a, b, boots = self.run_two_ff([])
        self.assertEqual(res["faults"], 2)
        self.assertEqual(a["outcome"], "MASKED")              # its own main burst and post-check are clean
        self.assertEqual(b["outcome"], "SDC")                 # the first fault's state fails the second fault
        self.assertEqual((a.get("pre", ""), b.get("pre", "")), ("", ""))

    def test_reset_before_fault_keeps_faults_apart(self):
        res, a, b, boots = self.run_two_ff(ON)
        self.assertEqual(res["faults"], 2)
        self.assertEqual((a["outcome"], b["outcome"]), ("MASKED", "MASKED"))
        self.assertEqual((a["pre"], b["pre"]), ("reset", "reset"))
        self.assertGreaterEqual(float(b["t_pre_ms"]), 0.0)
        self.assertEqual(boots, 2)                            # one reset per fault, nothing else rebooted
        self.assertEqual((a["recovery"], b["recovery"]), ("", ""))

    def test_board_that_needs_programming_before_a_fault(self):
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=ON)
        rig.prepare()
        store = Store(self.d / "camp")
        ts = plan_campaign(rig, store, {"ff": 1}, 3, "by-class", self.d / "cache")
        stray = (0x00ABCDE0, 1, 2)                            # a flip a reset cannot clear, left by something earlier
        fw.effects = {ts[0].key(): "none", stray: "stuck"}
        fw.flipped[stray] = 1
        Runner(rig, store, "idle", logs.append).run()
        row = store.results()[0]
        self.assertEqual((row["pre"], row["outcome"]), ("reset+program", "MASKED"))
        self.assertEqual(skr.programs, 1)

    def test_board_that_does_not_come_back_stops_before_injecting(self):
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=ON)
        rig.prepare()
        store = Store(self.d / "camp")
        plan_campaign(rig, store, {"ff": 1}, 3, "by-class", self.d / "cache")

        class NotClean:
            clean = False
        rig.fresh = lambda k=None, ms=None: NotClean()
        runner = Runner(rig, store, "idle", logs.append)
        injects0 = skr.injects
        res = runner.run()
        self.assertTrue(res["stopped"])
        self.assertIn("did not come back clean", res["reason"])
        self.assertEqual(store.results(), [])                 # nothing was injected, so no row
        self.assertEqual(skr.injects, injects0)
        self.assertIsNone(runner.state.inflight)              # a resume runs it as a first attempt

    def run_lutram(self, extra, effect="none"):
        # observer off, as in the campaign files: the board cannot read LUT-RAM back (the simulated one can)
        d = Path(tempfile.mkdtemp(dir=self.d))                     # a folder per call: a test may call this twice
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, d, extra_sets=list(extra) + ["observer.enabled=false"])
        rig.prepare()
        store = Store(d / "camp")
        ts = plan_campaign(rig, store, {"lutram": 1}, 3, "by-class", d / "cache")
        fw.effects = {ts[0].key(): effect}
        Runner(rig, store, "idle", logs.append).run()
        return store.results()[0], fw.flipped.get(ts[0].key(), 0) % 2, skr

    def test_lutram_flipback_after_the_post_check(self):
        row, left, skr = self.run_lutram(ON + ["recovery.lutram_flipback=true"])
        self.assertEqual((row["outcome"], row["repair"], left), ("MASKED", "flipback-after", 0))
        row, left, skr = self.run_lutram(ON)                        # off: the flip stays, as before host 3.2.0
        self.assertEqual((row["outcome"], row["repair"], left), ("MASKED", "none", 1))

    def test_no_second_lutram_flipback_after_the_repair(self):
        # with an observer that sees LUT-RAM (the simulated board), the repair step flips it back; no second flip
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=ON + ["recovery.lutram_flipback=true"])
        rig.prepare()
        store = Store(self.d / "camp")
        ts = plan_campaign(rig, store, {"lutram": 1}, 3, "by-class", self.d / "cache")
        fw.effects = {ts[0].key(): "none"}
        Runner(rig, store, "idle", logs.append).run()
        self.assertEqual((store.results()[0]["repair"], fw.flipped[ts[0].key()] % 2), ("flipback", 0))

    def test_lutram_flipback_keeps_the_outcome(self):
        # a LUT-RAM fault that fails its first S once: the flip-back comes after the post-check, so the outcome stands
        row, left, skr = self.run_lutram(ON + ["recovery.lutram_flipback=true"], effect="transient")
        self.assertEqual((row["outcome"], row["pattern"], row["repair"], left), ("SDC", "TRANSIENT", "flipback-after", 0))

    def test_no_lutram_flipback_after_a_programming(self):
        # a hang a reset does not clear: the ladder programs the device, which restores the LUT-RAM; no blind flip after it
        row, left, skr = self.run_lutram(ON + ["recovery.lutram_flipback=true"], effect="stuck")
        self.assertEqual((row["outcome"], row["recovery"], row["repair"]), ("DUE_HANG", "program", "none"))
        self.assertEqual((left, skr.programs), (0, 1))

    def test_config_refuses_a_non_boolean(self):
        with self.assertRaises(ValueError):
            C.load(None, ['recovery.reset_before_fault="yes"'])
        with self.assertRaises(ValueError):
            C.load(None, ['recovery.lutram_flipback=1'])
        self.assertTrue(C.reset_before_fault(C.load(None, ON)))
        self.assertFalse(C.reset_before_fault(C.load(None, [])))

    def test_q6_repeated(self):
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d)
        rig.prepare()
        boots0 = fw.boots
        r = Q.q6_reset(rig, 5)
        self.assertTrue(r["pass"], r)
        self.assertEqual((r["resets"], r["failed"], r["not_forced"], r["no_boot"]), (5, 0, 0, 0))
        self.assertEqual(fw.boots - boots0, 5)
        self.assertEqual(Q._cell(r, "Q6")[:2], (5, 0))


class TestResetBeforeFaultWithPool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = Pool.build(7, 2, 6, log=lambda s: None)   # 2 keys x 6 vectors; workload.vectors = 2

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rig(self, extra=()):
        path = self.d / "pool.json"
        self.pool.save(path)
        sets = ["campaign.audit_every=1000", f'workload.pool="{path.as_posix()}"'] + list(extra)
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=sets)
        rig.prepare()
        golden_run(rig.board, rig.pool, rig.gk, logs.append)
        rig.cur_set = None
        rig.reinit()
        return fw, skr, rig, logs

    def test_campaign_loads_each_fault_inputs_after_the_reset(self):
        fw, skr, rig, logs = self.rig(ON)
        store = Store(self.d / "camp")
        ts = plan_campaign(rig, store, {"ff": 2, "ess": 2}, 5, "shuffle", self.d / "cache")
        fw.effects = {t.key(): "none" for t in ts}
        boots0 = fw.boots
        res = Runner(rig, store, "idle", logs.append).run()
        rows = store.results()
        self.assertEqual(res["faults"], 4)
        self.assertTrue(all(r["pre"] == "reset" and r["outcome"] == "MASKED" for r in rows), rows)
        self.assertTrue(all(r["inputs"].startswith("k") for r in rows))
        self.assertEqual(fw.boots - boots0, 4)
        last = rows[-1]["inputs"]
        k, ms = last[1:].split(":")
        self.assertEqual(rig.cur_set, (int(k), tuple(int(m) for m in ms.split("."))))   # the last fault's own set

    def test_q11_with_the_reset_before_every_set(self):
        fw, skr, rig, logs = self.rig(ON)
        runner = Runner(rig, Store(self.d / "q"), "idle", logs.append, cache_dir=self.d / "cache")
        runner.start_audit()
        r = Q.q11_noinject(rig, 2, logs.append, out_dir=self.d / "out", audit=runner.audit)
        self.assertTrue(r["pass"], r)
        self.assertTrue(r["reset_before_fault"])
        self.assertEqual(r["sets"], 12)
        self.assertEqual((r["board"]["routine_resets"], r["board"]["boots"], r["board"]["resets_by_q11"]), (12, 12, 0))
        self.assertEqual(r["failed"]["pre_checks"], 0)
        self.assertIn("each after a reset (D11)", Q._cell(r, "Q11")[2])


if __name__ == "__main__":
    unittest.main()
