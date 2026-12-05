"""Q11, the no-injection run (mldsafi.qualify.q11_noinject), on the simulated board with a small input pool."""
from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from mldsafi import qualify as Q
from mldsafi.campaign import Runner, Store
from mldsafi.cli import run_qualify
from mldsafi.pool import Pool, golden_run

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here


class TestQ11(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = Pool.build(7, 2, 6, log=lambda s: None)   # 2 keys x 6 vectors; workload.vectors = 2: 3 sets per key

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def rig(self, pool=True, golden=True):
        path = self.d / "pool.json"
        self.pool.save(path)
        sets = ["campaign.audit_every=1000"] + ([f'workload.pool="{path.as_posix()}"'] if pool else [])
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, self.d, extra_sets=sets)
        rig.prepare()
        if pool and golden:
            golden_run(rig.board, rig.pool, rig.gk, logs.append)
            rig.cur_set = None
            rig.reinit()
        runner = Runner(rig, Store(self.d / "q"), "idle", logs.append, cache_dir=self.d / "cache")
        return fw, skr, rig, runner, logs

    def test_clean(self):
        fw, skr, rig, runner, logs = self.rig()
        runner.start_audit()
        r = Q.q11_noinject(rig, 2, logs.append, out_dir=self.d / "out", audit=runner.audit)
        self.assertTrue(r["pass"], r)
        self.assertEqual((r["vector_runs"], r["sets"], r["vectors_per_pass"], r["sets_per_pass"]), (24, 12, 12, 6))
        sh = r["shams"]
        self.assertEqual((sh["capture"], sh["idle"] + sh["during"] + sh["capture"]), (2, 12))   # one capture per pass
        self.assertEqual((sh["idle"], sh["during"]), (5, 5))
        self.assertEqual((r["cycles"]["exact"], r["cycles"]["outside_tol"], r["cycles"]["vectors_unstable"]), (24, 0, 0))
        self.assertEqual(r["audit"], {"reads": 2, "bits": 0, "passes_with_diff": []})
        self.assertEqual((r["board"]["boots"], r["board"]["resets_by_q11"]), (0, 0))
        self.assertAlmostEqual(r["upper_95"]["per_vector_run"], 3 / 24)
        self.assertEqual(sum(1 for _ in skr.fw.flipped.values() if _ % 2), 0)  # nothing was injected
        with open(self.d / "out" / "q11_vectors.csv", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 24)
        self.assertTrue(all(x["ok"] == "1" and x["sign_cycles"] == "123000" and x["dev"] == "0" for x in rows))
        with open(self.d / "out" / "q11_sets.csv", encoding="utf-8") as f:
            sets = list(csv.DictReader(f))
        self.assertEqual(len(sets), 12)
        self.assertTrue(all(x["main_ok"] == "1" and x["check_ok"] == "1" for x in sets))

    def test_a_spontaneous_upset_is_found(self):
        """A configuration bit that changes by itself after the audit's golden read: the bursts fail in that pass, the
        audit finds and restores the bit, the next pass is clean, and Q11 does not pass."""
        fw, skr, rig, runner, logs = self.rig()
        runner.start_audit()
        key = (sorted(TH.REGION)[0], 5, 3)
        fw.effects = {key: "sign"}
        fw.flipped[key] = 1
        r = Q.q11_noinject(rig, 2, logs.append, audit=runner.audit)
        self.assertFalse(r["pass"])
        self.assertEqual(r["failed"]["vector_runs"], 12)          # every vector of pass 1
        self.assertEqual(r["audit"], {"reads": 2, "bits": 1, "passes_with_diff": [1]})
        self.assertEqual(r["per_pass"][1]["failed"], 0)          # restored by the audit: pass 2 is clean
        self.assertNotIn("upper_95", r)
        self.assertTrue(any("audit" in e for e in r["errors"]))

    def test_cycle_counts_that_move(self):
        fw, skr, rig, runner, logs = self.rig()
        fw.sign_cycles += 500                                    # every sign now takes 500 cycles more than its golden
        r = Q.q11_noinject(rig, 1, logs.append)
        self.assertFalse(r["pass"])
        self.assertEqual((r["cycles"]["outside_tol"], r["cycles"]["max_dev"], r["failed"]["vector_runs"]), (12, 500, 0))
        self.assertEqual(r["audit"], "off")
        r = Q.q11_noinject(rig, 1, logs.append, tol=1000)
        self.assertTrue(r["pass"], r)

    def test_needs_the_pool_and_its_golden_run(self):
        fw, skr, rig, runner, logs = self.rig(pool=False)
        self.assertIn("input pool", Q.q11_noinject(rig, 1, logs.append)["error"])
        fw, skr, rig, runner, logs = self.rig(golden=False)
        self.assertIn("golden run", Q.q11_noinject(rig, 1, logs.append)["error"])

    def test_the_report(self):
        fw, skr, rig, runner, logs = self.rig()
        store = Store(self.d / "qual", "2026-11-21_0000_test")
        times = {}
        res = run_qualify(rig, runner, store, "Q0,Q3:20,Q11:2", logs.append, times=times)
        self.assertEqual(set(times), {"Q0", "Q3", "Q11"})
        rec = {"created": "2026-11-21 01:00:00", "started": "2026-11-21 00:00:00", "design_id": "abc", "server": "sim",
               "firmware": "fw", "host": "3.1.2", "spec": "Q0,Q3:20,Q11:2", "seconds": times, "total_s": 3600,
               "tests": res}
        md = Q.write_summary(self.d / "s.md", rec, "2026-11-21_0000_test").read_text(encoding="utf-8")
        self.assertIn("**Result: PASS**", md)
        self.assertIn("| Q3 | clock stopped and started between bursts (idle), then a burst | 20 | 0 | pass | 0.15 |", md)
        self.assertIn("| Q11 | the whole input pool with the campaign's per-fault sequence, no injection | 24 | 0 | pass | 0.12 |",
                      md)
        self.assertIn("## Q11: the no-injection run", md)
        self.assertIn("- Passes: 2 of 2, 12 vectors and 6 sets per pass", md)
        self.assertIn("exact 24 of 24 (100.0%)", md)
        self.assertEqual(sum(1 for line in md.splitlines() if line.startswith("| 1 |") or line.startswith("| 2 |")), 2)
        res["Q3"] = {"pass": False, "cycles": 20, "failed": 1}
        md = Q.write_summary(self.d / "s.md", rec, "x").read_text(encoding="utf-8")
        self.assertIn("**Result: FAIL (Q3)**", md)
        self.assertIn("| 20 | 1 | FAIL | - |", md)        # no bound once something failed

    def test_through_the_qualification(self):
        fw, skr, rig, runner, logs = self.rig()
        store = Store(self.d / "qual", "2026-11-21_0000_test")
        res = run_qualify(rig, runner, store, "Q11:1", logs.append)
        self.assertTrue(res["Q11"]["pass"], res["Q11"])
        self.assertTrue((store.dir / "q11_vectors.csv").exists())
        self.assertTrue(runner.state.passed("Q11"))


if __name__ == "__main__":
    unittest.main()
