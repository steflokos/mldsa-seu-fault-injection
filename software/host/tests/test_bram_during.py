"""Host 3.4.0 (2026-12-01): block RAM at during timing on a build with every block-RAM port held, and the flip-flop class
without the FI build's instrumentation registers (instrumentation_ffs.tsv of scripts/check_doreg_routed.tcl)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mldsafi import config as C
from mldsafi.campaign import Runner, Store, StopRun, bram_during_check, build_populations, plan_campaign
from mldsafi.targets import LL, Populations

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here

HEADER = "kind\tcell\tsite\tbel\tlatch\tq_net\n"


def hold_report(d: Path, skipped_doreg: int) -> None:
    (Path(d) / "bram_hold_pass.rpt").write_text(
        f"BRAM hold pass\n  block RAM cells:          1\n  ports skipped, DO_REG = 1: {skipped_doreg}\n")


class TestBramDuringConfig(unittest.TestCase):
    def test_config_accepts_bram_during(self):
        for timing in ("during", "both"):
            cfg = C.load(None, [f'classes.bram.timing="{timing}"', "classes.bram.mode=\"count\"", "classes.bram.count=1",
                                'campaign.name="t"', "campaign.seed=1"])
            self.assertEqual(C.class_specs(cfg)["bram"]["timing"], timing)

    def test_ff_capture_still_refused_during(self):
        with self.assertRaises(ValueError):
            C.class_specs(C.load(None, ['classes.ff.timing="during"', "classes.ff.observe=0.01"]))

    def test_build_check(self):
        with tempfile.TemporaryDirectory() as d:
            ll = Path(d) / "x.ll"
            ll.write_text("")
            cfg = C.load(None, [f'skraft.ll="{ll.as_posix()}"'])
            self.assertIn("no hold-pass report", bram_during_check(cfg))
            hold_report(d, 94)
            self.assertIn("94 block-RAM ports", bram_during_check(cfg))
            hold_report(d, 0)
            self.assertEqual(bram_during_check(cfg), "")


class TestBramDuringRun(unittest.TestCase):
    def rig(self, d: Path, extra=()):
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, d, timing="during", extra_sets=list(extra))
        rig.prepare()
        return cfg, fw, skr, rig, logs

    def test_refused_on_a_build_with_unheld_ports(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d))
            for skipped in (None, 94):
                if skipped is not None:
                    hold_report(d, skipped)
                with self.assertRaises(StopRun) as e:
                    plan_campaign(rig, Store(Path(d) / "c"), {"bram": {"mode": "count", "count": 1, "timing": "during",
                                                                       "observe": True}}, 5, "by-class",
                                  Path(d) / "cache")
                self.assertIn("every block-RAM port held", str(e.exception))

    def test_bram_during_injected_in_the_freeze_and_flipped_back_blind(self):
        """Host 3.5.0: the flip is injected inside the running burst's freeze and nothing reads the block-RAM column (the
        server masks it); after the burst one inject_at flips it back. A table bit that holds 1 (as the twiddle ROMs:
        a masked read shows it as 0) is not left flipped."""
        from tests.sim import is_bram
        with tempfile.TemporaryDirectory() as d:
            hold_report(d, 0)
            cfg, fw, skr, rig, logs = self.rig(Path(d))
            store = Store(Path(d) / "c")
            ts = plan_campaign(rig, store, {"bram": {"mode": "count", "count": 2, "timing": "during", "observe": False}},
                               5, "by-class", Path(d) / "cache")
            self.assertEqual({t.timing for t in ts}, {"during"})
            fw.effects = {ts[0].key(): "verify", ts[1].key(): "none"}
            skr.bram_init = {t.key() for t in ts}
            inside = []
            orig = skr.inject_at

            def inject_at(far, word, bit, cls):
                inside.append(fw.burst is not None)   # True = a burst is running (stopped inside it)
                return orig(far, word, bit, cls)
            skr.inject_at = inject_at
            Runner(rig, store, "during", logs.append).run()
            rows = {int(r["id"]): r for r in store.results()}
            for t in ts:
                r = rows[t.id]
                self.assertIn(r["timing"], ("during", "during-late"))
                self.assertEqual((r["obs"], r["repair"], r["restored"], r["persisted"]), ("", "flipback", "", ""), r)
                self.assertEqual(fw.flipped.get(t.key(), 0) % 2, 0)    # nothing left flipped
            self.assertTrue(any(inside), "no block-RAM injection inside the running burst")
            self.assertEqual([x for x in skr.log_reads if is_bram(x[0])], [], "a block-RAM column was read")
            self.assertEqual(rows[ts[1].id]["outcome"], "MASKED")
            self.assertEqual(skr.programs, 0)


class TestQ12Q13(unittest.TestCase):
    """The two during gates of host 3.4.0 on the simulated board."""

    def rig_and_plan(self, d: Path):
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, d, timing="during")
        rig.prepare()
        hold_report(d, 0)
        (Path(d) / "instrumentation_ffs.tsv").write_text(HEADER)   # a build with a hold pass has its list
        store = Store(Path(d) / "q")
        ts = plan_campaign(rig, store, {"bram": {"mode": "count", "count": 3, "timing": "during", "observe": False},
                                        "ff": {"mode": "count", "count": 2, "timing": "during", "observe": False}},
                           5, "by-class", Path(d) / "cache")
        return cfg, fw, skr, rig, logs, store, ts

    def test_pass_on_a_clean_board(self):
        from mldsafi import qualify as Q
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts = self.rig_and_plan(Path(d))
            from tests.sim import is_bram
            r12 = Q.q12_bram_during(rig, ts, 30, logs.append)
            self.assertTrue(r12["pass"], r12)
            self.assertEqual((r12["cycles"], r12["failed"]), (30, 0))
            self.assertEqual([x for x in skr.log_reads if is_bram(x[0])], [], "Q12 read a block-RAM column")
            r13 = Q.q13_ff_during(rig, ts, 30, logs.append)
            self.assertTrue(r13["pass"], r13)
            self.assertEqual(sum(n % 2 for n in fw.flipped.values()), 0)   # nothing left flipped

    def test_q13_fails_when_the_injection_disturbs_the_design(self):
        """As server 1.0.3: every flip-flop inject_at also damages live state elsewhere (here a dummy bit whose effect
        fails the next signing once)."""
        from mldsafi import qualify as Q
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts = self.rig_and_plan(Path(d))
            orig, k = skr.inject_at, iter(range(10 ** 6))

            def inject_at(far, word, bit, cls):
                if cls == "ff":
                    dummy = (0x7FFFFF00, 0, next(k) % 32 + 32 * (next(k) % 4))
                    fw.effects[dummy] = "transient"
                    orig(*dummy, "ff")
                return orig(far, word, bit, cls)
            skr.inject_at = inject_at
            r13 = Q.q13_ff_during(rig, ts, 20, logs.append)
            self.assertFalse(r13["pass"])
            self.assertGreater(r13["failed"], 0)

    def test_hold_back(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts = self.rig_and_plan(Path(d))
            cfg["campaign"]["require_q12"] = cfg["campaign"]["require_q13"] = True
            r = Runner(rig, store, "during", logs.append)
            keep, held = r.hold_back(ts)
            self.assertEqual(keep, [])
            self.assertEqual(sorted(held.values()), [2, 3])
            r.state.qualify("Q12", {"pass": True}, "")
            keep, held = r.hold_back(ts)
            self.assertEqual({t.cls for t in keep}, {"bram"})
            r.state.qualify("Q13", {"pass": True}, "")
            self.assertEqual(len(r.hold_back(ts)[0]), len(ts))

    def test_double_flip_control_needs_no_q13(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts = self.rig_and_plan(Path(d))
            cfg["campaign"]["require_q13"] = True
            cfg["campaign"]["injection"] = "double_flip"
            keep, held = Runner(rig, store, "during", logs.append).hold_back([t for t in ts if t.cls == "ff"])
            self.assertEqual((len(keep), held), (2, {}))

    def test_qualification_of_another_server_does_not_count(self):
        import json
        from mldsafi.campaign import find_qualification, qualification_dir
        with tempfile.TemporaryDirectory() as d:
            fp = {"bit": "x"}
            for i, (server, ok) in enumerate((("1.0.3", False), ("1.1.0", True))):
                p = qualification_dir(Path(d)) / f"2026-12-0{i + 1}_0000_x" / f"2026-12-0{i + 1}_0000_x_qualify.json"
                p.parent.mkdir(parents=True)
                # host 3.5.3: Q13 stops inside a burst, so only records of 3.5.3 or later count (campaign.DURING_TESTS)
                p.write_text(json.dumps({"design_fingerprint": fp, "server": server, "created": f"2026-12-0{i + 1}",
                                         "host": "3.5.3", "tests": {"Q13": {"pass": ok}}}))
            self.assertFalse(find_qualification(Path(d), fp, server="1.0.3")["tests"]["Q13"]["pass"])
            self.assertTrue(find_qualification(Path(d), fp, server="1.1.0")["tests"]["Q13"]["pass"])
            self.assertIsNone(find_qualification(Path(d), fp, server="2.0.0"))


class TestInstrumentationExclusion(unittest.TestCase):
    B_REG = ("SLICE_X1Y0", f"{TH.ACC}/b_reg[0]")

    def test_populations(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.ll"
            p.write_text(TH.LL_TEXT)
            ll = LL.load(p, Path(d), log=lambda s: None)
            plain = Populations(ll, TH.REGION, None, log=lambda s: None)
            cut = Populations(ll, TH.REGION, None, log=lambda s: None, instrumentation={self.B_REG})
            self.assertEqual((plain.count("ff"), cut.count("ff")), (2, 1))
            self.assertEqual((cut.excluded["ff_instrumentation"], cut.excluded["ff_hold_pass"]), (1, 1))
            self.assertEqual(cut.raw_count("ff"), plain.raw_count("ff"))   # Q8 compares the count before exclusions

    def write_list(self, d: Path, rows) -> None:
        (Path(d) / "instrumentation_ffs.tsv").write_text(
            HEADER + "".join(f"hold\t{TH.ACC}/u/bram_hold_reg_{i}\t{s}\tBFF\tBQ\t{n}\n" for i, (s, n) in enumerate(rows)))

    def test_build_populations_with_the_list(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, Path(d))
            self.write_list(d, [self.B_REG])
            pops, counts = build_populations(rig, ["ff"], Path(d) / "cache")
            self.assertEqual(pops.count("ff"), 1)
            self.assertEqual(counts["ff"]["rules"], "2026-12-01")
            self.assertEqual(counts["ff"]["instrumentation"]["accelerator"], 1)

    def test_population_without_ff_uses_the_list_too(self):
        """Review S13: a top-up of ess or bram rebuilds the populations without "ff"; its ff must still leave out the
        instrumentation registers, and a missing list must not stop it."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, Path(d))
            self.write_list(d, [self.B_REG])
            with_ff, _ = build_populations(rig, ["ff"], Path(d) / "cache")
            without_ff, _ = build_populations(rig, ["lutram"], Path(d) / "cache")
            self.assertEqual(without_ff.count("ff"), with_ff.count("ff"))
            self.assertEqual(without_ff.excluded["ff_instrumentation"], 1)
            (Path(d) / "instrumentation_ffs.tsv").unlink()
            hold_report(d, 0)
            pops, _ = build_populations(rig, ["lutram"], Path(d) / "cache")   # no StopRun without ff
            self.assertEqual(pops.excluded["ff_instrumentation"], 0)

    def test_list_from_another_build_stops(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, Path(d))
            self.write_list(d, [self.B_REG, ("SLICE_X9Y9", f"{TH.ACC}/not_in_this_ll")])
            with self.assertRaises(StopRun) as e:
                build_populations(rig, ["ff"], Path(d) / "cache")
            self.assertIn("not from this build", str(e.exception))

    def test_missing_list_with_a_hold_pass_stops(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, Path(d))
            hold_report(d, 0)
            with self.assertRaises(StopRun) as e:
                build_populations(rig, ["ff"], Path(d) / "cache")
            self.assertIn("check_doreg_routed.tcl", str(e.exception))
            # without a hold pass (a build without one) the old rule applies
            (Path(d) / "bram_hold_pass.rpt").unlink()
            pops, _ = build_populations(rig, ["ff"], Path(d) / "cache")
            self.assertEqual(pops.count("ff"), 2)


if __name__ == "__main__":
    unittest.main()
