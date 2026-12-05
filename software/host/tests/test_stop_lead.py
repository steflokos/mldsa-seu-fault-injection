"""Host 3.5.3 (2026-12-03): the during stop reaches the board inside the burst.

In a during run of host 3.5.1 the stop landed 0.6-1.5 ms after the host's moment, and 12.5 % of the faults hit
after the burst had ended, unflagged. Host 3.5.3 draws
the moment skraft.stop_lead_ms earlier (Rig.during_at), checks with the clock still stopped whether the burst's report was
already sent (Rig.late_probe, Skr.frozen's before_thaw), and counts in-burst qualification records and during campaign
folders only from host 3.5.3, so the sequence reruns those tests and the during campaign and keeps idle_all."""
from __future__ import annotations

import csv
import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from mldsafi import __version__, cli
from mldsafi import config as C
from mldsafi.campaign import DURING_TESTS, MainRun, Rig, Store
from mldsafi.link import Link
from mldsafi.observer import Observer
from mldsafi.skr import Skr

import tests.test_host as TH
from tests.sim import FakeSerial
import tests.test_campaign_files as TCF   # the module, not its TestCase classes: those would run again here
from tests.test_host import F_BRAM, F_SOC, REGION, SimSkr


def frozen_of(skr, fail: bool = False):
    """A frozen step as the campaign's: the injection inside Skr.frozen (here nothing, or an error)."""
    def step():
        with skr.frozen():
            if fail:
                raise RuntimeError("simulated: the injection failed")
    return step


# -- the moment of the stop ----------------------------------------------------------------------------------------------
class TestDuringAt(unittest.TestCase):
    def rig(self, burst_ms: float, lead_ms=None, window=(0.05, 0.95)):
        sk = {"during_window": list(window)}
        if lead_ms is not None:
            sk["stop_lead_ms"] = lead_ms
        return SimpleNamespace(cfg={"skraft": sk}, burst_s=burst_ms / 1e3)

    def test_defaults(self):
        sk = C.load()["skraft"]
        self.assertEqual((sk["stop_lead_ms"], sk["late_check_ms"]), (1.5, 2.0))
        self.assertEqual(sk["during_window"], [0.05, 0.95])

    def test_no_lead_is_the_old_draw(self):
        """lead 0 (and a frozen configuration without the key) draws what host 3.5.2 drew: U(lo, hi) x B."""
        for lead in (None, 0.0):
            a, b = random.Random(42), random.Random(42)
            r = self.rig(5.0, lead)
            for _ in range(200):
                self.assertAlmostEqual(Rig.during_at(r, a), b.uniform(0.05, 0.95) * 5e-3, places=12)

    def test_lead_moves_the_window_earlier(self):
        """lead 1.5 ms, B 5 ms: U(max(0, 0.25 - 1.5), 4.75 - 1.5) ms = U(0, 3.25) ms."""
        rng, r = random.Random(1), self.rig(5.0, 1.5)
        xs = [Rig.during_at(r, rng) for _ in range(5000)]
        self.assertGreaterEqual(min(xs), 0.0)
        self.assertLessEqual(max(xs), 3.25e-3 + 1e-12)
        self.assertGreater(max(xs), 3.2e-3)
        self.assertLess(min(xs), 0.05e-3)
        r = self.rig(40.0, 1.5)                                  # a long burst: U(2 - 1.5, 38 - 1.5) ms
        xs = [Rig.during_at(r, rng) for _ in range(5000)]
        self.assertGreaterEqual(min(xs), 0.5e-3 - 1e-12)
        self.assertLessEqual(max(xs), 36.5e-3 + 1e-12)

    def test_burst_shorter_than_the_lead(self):
        """The window would end before the ack: the stop is sent at once (moment 0), never a negative wait."""
        rng = random.Random(3)
        self.assertEqual({Rig.during_at(self.rig(1.0, 1.5), rng) for _ in range(50)}, {0.0})

    def test_one_draw_per_stop(self):
        """The random stream is used as before (one uniform per stop), so the targets and inputs drawn after a stop
        are the ones host 3.5.2 would have drawn."""
        a, b = random.Random(9), random.Random(9)
        for burst in (5.0, 1.0, 40.0):
            Rig.during_at(self.rig(burst, 1.5), a)
            b.random()
            self.assertEqual(a.random(), b.random())

    def test_validated(self):
        for key in ("stop_lead_ms", "late_check_ms"):
            for bad in ("-1", "25", "true", '"1"'):
                with self.assertRaises(ValueError, msg=f"{key}={bad}"):
                    C.load(None, [f"skraft.{key}={bad}"])
            self.assertEqual(C.load(None, [f"skraft.{key}=0"])["skraft"][key], 0)


# -- the check with the clock stopped ------------------------------------------------------------------------------------
class TestLateProbe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, Path(self.tmp.name), timing="during")
        rig.prepare()
        self.fw, self.skr, self.rig = fw, skr, rig

    def tearDown(self):
        self.tmp.cleanup()

    def test_stop_inside_the_burst(self):
        mr = self.rig.run_main(at=self.rig.during_at(random.Random(5)), frozen=frozen_of(self.skr))
        self.assertFalse(mr.late)
        self.assertEqual((mr.late_before, mr.late_freeze, mr.late_how), (False, False, ""))
        self.assertIsNotNone(mr.report)
        self.assertIsNone(self.skr.before_thaw)

    def test_report_sent_before_the_stop_reached_the_board(self):
        """The stop arrives just after the burst ended: the host's check before the stop saw nothing, the report came
        while the clock was stopped (the case of S01 that host 3.5.1 did not see)."""
        self.skr.late_at_stop = True
        mr = self.rig.run_main(at=self.rig.during_at(random.Random(5)), frozen=frozen_of(self.skr))
        self.assertTrue(mr.late)
        self.assertEqual((mr.late_before, mr.late_freeze, mr.late_how), (False, True, "freeze"))
        self.assertIsNotNone(mr.report)                          # the link stays in step
        self.skr.late_at_stop = False
        self.assertFalse(self.rig.run_main(at=0.0, frozen=frozen_of(self.skr)).late)

    def test_report_there_before_the_stop(self):
        mr = self.rig.run_main(at=self.rig.burst_s * 3, frozen=frozen_of(self.skr))   # past the last burst
        self.assertTrue(mr.late)
        self.assertEqual(mr.late_how, "before")

    def test_the_probe_waits_late_check_ms(self):
        """The probe reads skraft.late_check_ms after the stop (the USB-UART latency timer delivers what was sent)."""
        out = MainRun()
        self.rig.cfg["skraft"]["late_check_ms"] = 5.0
        probe = self.rig.late_probe(out)
        t = time.perf_counter()
        probe(t)
        self.assertGreaterEqual(time.perf_counter() - t, 5e-3)
        self.assertIs(out.late_freeze, False)

    def test_probe_disarmed_after_an_error(self):
        with self.assertRaises(RuntimeError):
            self.rig.run_main(at=self.rig.during_at(random.Random(5)), frozen=frozen_of(self.skr, fail=True))
        self.assertIsNone(self.skr.before_thaw)
        self.assertTrue(self.fw.clock, "the clock was left stopped")
        mr = self.rig.run_main()                                 # idle: no stop, no probe
        self.assertFalse(mr.late)
        self.assertIsNone(mr.late_freeze)

    def test_skr_frozen_runs_the_probe_with_the_clock_stopped(self):
        """The real Skr.frozen: the probe runs once, after the body, before the thaw, with the moment of the stop; not
        after an error in the body; and it is disarmed either way."""
        s = Skr.__new__(Skr)
        calls = []
        s.freeze = lambda: calls.append("freeze")
        s.thaw = lambda: calls.append("thaw")
        s.before_thaw = lambda t: calls.append(("probe", isinstance(t, float)))
        with s.frozen():
            calls.append("inject")
        self.assertEqual(calls, ["freeze", "inject", ("probe", True), "thaw"])
        self.assertIsNone(s.before_thaw)
        with s.frozen():
            pass
        self.assertEqual(calls[-2:], ["freeze", "thaw"])        # not armed: no probe
        calls.clear()
        s.before_thaw = lambda t: calls.append("probe")
        with self.assertRaises(RuntimeError):
            with s.frozen():
                raise RuntimeError("x")
        self.assertEqual(calls, ["freeze", "thaw"])


# -- the campaign rows ---------------------------------------------------------------------------------------------------
class LateOnce(SimSkr):
    """The first during stop reaches the board just after its burst ended."""
    late_left = 1

    def freeze(self) -> None:
        self.late_at_stop = self.fw.burst is not None and self.late_left > 0
        if self.late_at_stop:
            self.late_left -= 1
        super().freeze()


class LateOnceFactory(TCF.SimRigFactory):
    def __call__(self, cfg, log):
        fw = self.fw
        skr = LateOnce(fw, sorted(REGION | {F_BRAM, F_SOC}))
        rig = Rig(cfg, log, link=Link(serial_obj=FakeSerial(fw), timeout=1.0), skr=skr)

        def open_skraft(program=True):
            rig.observer = Observer(skr, cfg, log)
        rig.open_skraft = open_skraft
        return rig


class CliCase(unittest.TestCase):
    """The helpers of test_campaign_files.TestCliCampaign (the simulated rig inside the CLI), without its tests."""
    _base = TCF.TestCliCampaign
    setUp, tearDown, toml, run_cli = _base.setUp, _base.tearDown, _base.toml, _base.run_cli
    seq_toml, run_sequence, CONTROL = _base.seq_toml, _base.run_sequence, _base.CONTROL


GATES_OFF = "require_q4 = false\nrequire_q12 = false\nrequire_q13 = false"   # [campaign]: no in-burst gate


class TestCampaignRows(CliCase):
    def test_a_late_stop_is_marked_and_replaced(self):
        cli.Rig = LateOnceFactory()
        code, out = self.run_cli("campaign", str(self.toml(GATES_OFF)))
        self.assertEqual(code, 0, out)
        folder = next(f for f in (self.d / "results").iterdir() if f.name.endswith("_t"))
        store = Store(folder)
        self.assertEqual(store.manifest()["config"]["skraft"]["stop_lead_ms"], 1.5)   # frozen with the campaign
        with open(store.results_p, newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f)
            self.assertIn("late", rd.fieldnames)
            self.assertIn("burst_pred_ms", rd.fieldnames)
            rows = list(rd)
        ff = [r for r in rows if r["cls"] == "ff"]
        late = [r for r in ff if r["timing"] == "during-late"]
        self.assertEqual(len(late), 1, [(r["timing"], r["late"]) for r in ff])
        self.assertEqual(late[0]["late"], "freeze")
        ok = [r for r in ff if r["timing"] == "during"]
        self.assertEqual(len(ok), 1, out)
        # not a valid during row: the top-up draws a replacement (the simulated region has only these 2 flip-flops)
        self.assertIn("top-up round 1: {'ff': 1}", out)
        self.assertTrue(all(r["late"] == "" for r in ok))
        self.assertTrue(all(float(r["burst_pred_ms"]) > 0 for r in ff))
        self.assertTrue(all(r["burst_pred_ms"] == "" for r in rows if r["cls"] == "ess"))   # idle: not drawn


# -- what the sequence reruns --------------------------------------------------------------------------------------------
class TestRules(unittest.TestCase):
    def test_only_tests(self):
        spec = "Q0,Q2:200,Q3:100,Q4:500,Q5:100,Q6:100,Q7,Q8,Q9,Q10,Q12:500,Q13:500,Q14:300,Q15,Q16:25,Q17"
        missing = [f"{t} not run" for t in DURING_TESTS]
        self.assertEqual(cli._only_tests(spec, missing), "Q4:500,Q12:500,Q13:500,Q14:300,Q16:25")
        self.assertEqual(cli._only_tests("Q0,q4:5", ["Q4 FAIL", "Q13 not run"]), "q4:5,Q13")
        self.assertEqual(C.load()["qualify"]["tests"], spec, "the default list changed: update this test")

    def test_campaign_folder_host_rule(self):
        fp = {"bit": "x"}
        with tempfile.TemporaryDirectory() as d:
            rd = Path(d)

            def folder(stem: str, host: str, name: str = "during_all"):
                Store(rd / f"{stem}_{name}", stem=f"{stem}_{name}").write_manifest(
                    {"design_fingerprint": fp, "host": host, "config": {"campaign": {"name": name}}})
                return rd / f"{stem}_{name}"

            old = folder("2026-12-03_0328", "3.5.1")
            idle = folder("2026-12-02_2307", "3.5.1", "idle_all")
            self.assertEqual(cli._campaign_folder(rd, "during_all", fp), old)        # an idle-only rule would keep it
            self.assertIsNone(cli._campaign_folder(rd, "during_all", fp, during=True))
            self.assertEqual(cli._campaign_folder(rd, "idle_all", fp, during=False), idle)
            new = folder("2026-12-03_1200", "3.5.3")
            self.assertEqual(cli._campaign_folder(rd, "during_all", fp, during=True), new)
            folder("2026-12-04_0900", "3.5.2")                                      # later, but before the fix
            self.assertEqual(cli._campaign_folder(rd, "during_all", fp, during=True), new)


class TestSequenceRerun(CliCase):
    def test_rerun_of_during_only(self):
        """Both campaigns and the qualification done by host 3.5.1 (as the seed-42 runs): the sequence keeps the idle
        campaign and the tests that do not stop inside a burst, reruns only Q4, Q12, Q13, Q14, Q16 with the list's
        counts (no Q11 background again) and starts a new during campaign; the old during folder is not resumed or
        topped up."""
        from mldsafi.pool import Pool
        from tests.test_bram_during import HEADER, hold_report
        Pool.build(7, 2, 6, log=lambda s: None).save(self.d / "pool.json")
        hold_report(self.d, 0)
        (self.d / "instrumentation_ffs.tsv").write_text(HEADER)
        a, b = self.seq_toml("seq_idle", "idle"), self.seq_toml("seq_during", "during")
        q = ["--set", 'qualify.tests="Q0,Q2:2,Q3:2,Q4:2,Q5:2,Q6:2,Q7,Q8,Q9,Q10,Q12:2,Q13:2,Q14:2,Q15:2,Q16:1,Q17"']
        code, out = self.run_sequence([a, b], *q, "--background", "1")
        self.assertEqual(code, 0, out)
        res = self.d / "results"

        # what the seed-42 runs look like to host 3.5.3: everything made by 3.5.1, no stop lead in the frozen config
        for p in list(res.glob("*_seq_*/*_manifest.json")) + list(res.glob("qualification/*/*_qualify.json")):
            m = json.loads(p.read_text())
            m["host"] = "3.5.1"
            if p.parent.name.endswith("seq_during"):
                for k in ("stop_lead_ms", "late_check_ms"):
                    m["config"]["skraft"].pop(k, None)
            p.write_text(json.dumps(m))
        # made hours before (here the same minute): a record of the minute's stem would be overwritten by the new one
        for f in [next(res.glob("*_seq_during"))] + list((res / "qualification").iterdir()):
            f.rename(f.with_name("2026-12-02_2307_" + f.name.split("_", 2)[2]))
        old = next(res.glob("*_seq_during"))

        code, out = self.run_sequence([a, b], *q, "--dry")
        self.assertEqual(code, 0, out)
        for s in ("1. golden run of the pool: done", "2. qualification: NEEDED: `selftest --qualify --q "
                  "Q4:2,Q12:2,Q13:2,Q14:2,Q16:1` (", "3. seq_idle: done", "4. seq_during: new",
                  "only the tests without a record that counts"):
            self.assertIn(s, out)
        self.assertNotIn("Q11", out.split("2. qualification")[1].split("\n")[0])

        code, out = self.run_cli("campaign", "--resume", str(old), "--topup")
        self.assertEqual(code, 8, out)
        self.assertIn("was started before host 3.5.3", out)

        code, out = self.run_sequence([a, b], *q)
        self.assertEqual(code, 0, out)
        self.assertNotIn("=== golden run", out)
        self.assertIn("=== qualification: exit 0", out)
        recs = sorted(res.glob("qualification/*/*_qualify.json"))
        self.assertEqual(len(recs), 2)
        new = json.loads(recs[-1].read_text())
        self.assertEqual(new["host"], __version__)
        ran = {k for k, v in new["tests"].items() if isinstance(v, dict) and "pass" in v}
        self.assertEqual(ran - {"Q1"}, set(DURING_TESTS))
        self.assertTrue(all(new["tests"][t]["pass"] for t in DURING_TESTS))
        self.assertEqual(len(list(res.glob("*_seq_idle"))), 1, "the idle campaign was started again")
        during = sorted(res.glob("*_seq_during"))
        self.assertEqual(len(during), 2)
        fresh = Store(next(f for f in during if f != old))
        self.assertEqual(fresh.manifest()["host"], __version__)
        self.assertEqual(json.loads(next(old.glob("*_state.json")).read_text())["status"], "done")

        code, out = self.run_sequence([a, b], *q, "--dry")
        self.assertIn("2. qualification: complete", out)
        self.assertIn("4. seq_during: done", out)


if __name__ == "__main__":
    unittest.main()
