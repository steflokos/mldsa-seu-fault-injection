"""Host 3.5.0 (2026-12-02): the qualification both campaigns need on SK-RAFT 1.0.11 and the start gate. Nothing is
decided from a block-RAM readback (the server masks it since 1.0.5); Q10 proves a block-RAM flip and its blind
flip-back by behaviour, Q12 and Q14 that every class's injection routine is transparent, Q15 that the configuration
readback the host relies on is true, Q16 that the campaigns' own per-fault code works end to end, Q17 that programming
works inside a session; a campaign does not start until the tests it needs have passed."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mldsafi import cli
from mldsafi import config as C
from mldsafi import qualify as Q
from mldsafi.campaign import (COMMON_TESTS, Runner, Store, find_qualification, plan_campaign, qualification_dir,
                              qualification_missing, required_tests, spec_cells)
from mldsafi.controls import parse_controls

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here
from tests.sim import is_bram
from tests.test_bram_during import HEADER, hold_report

ALL = {"ess": 3, "ff": 2, "lutram": 1, "bram": 4}      # every bit of the simulated region
CONTROL = (TH.F_BRAM, 20, 0)                            # .ll bit 4: BIT0 of the simulated block RAM


def controls():
    return parse_controls([f"{CONTROL[0]:#010x}:{CONTROL[1]}:{CONTROL[2]}"])


def bram_reads(skr) -> list:
    return [x for x in skr.log_reads if is_bram(x[0])]


class QualCase(unittest.TestCase):
    """The simulated rig of test_host with every class planned (as cmd_qualify draws its targets)."""

    def setup_rig(self, d, extra=(), pool=False):
        d = Path(d)
        sets = list(extra)
        if pool:
            from mldsafi.pool import Pool
            path = d / "pool.json"
            Pool.build(7, 2, 6, log=lambda s: None).save(path)
            sets.append(f'workload.pool="{path.as_posix()}"')
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(None, d, extra_sets=sets)
        rig.prepare()
        hold_report(d, 0)                           # a build with every block-RAM port held ...
        (d / "instrumentation_ffs.tsv").write_text(HEADER)   # ... has its list of instrumentation flip-flops
        store = Store(d / "q")
        ts = plan_campaign(rig, store, dict(ALL), 5, "by-class", d / "cache")
        runner = Runner(rig, store, "idle", logs.append, cache_dir=d / "cache")
        return cfg, fw, skr, rig, logs, store, ts, runner

    def no_flip_left(self, fw):
        self.assertEqual(sum(v % 2 for v in fw.flipped.values()), 0, "a flip was left in place")


# -- the start gate ----------------------------------------------------------------------------------------------------
class TestGate(QualCase):
    def test_required_tests(self):
        cfg = C.load()
        common = list(COMMON_TESTS)
        key = lambda k: int(k[1:])   # noqa: E731
        idle = {(c, "idle") for c in ("ess", "ff", "lutram", "bram")}
        during = {(c, "during") for c in ("ess", "ff", "lutram", "bram")}
        self.assertEqual(required_tests(idle, cfg), sorted(common + ["Q10", "Q14"], key=key))
        self.assertEqual(required_tests(during, cfg), sorted(common + ["Q4", "Q10", "Q12", "Q13", "Q14"], key=key))
        dbl = C.load(None, ['campaign.injection="double_flip"'])
        self.assertEqual(required_tests({("ff", "during")}, dbl), sorted(common + ["Q4"], key=key))
        self.assertEqual(qualification_missing(lambda k: {"Q16": False}.get(k, True if k != "Q17" else None),
                                               idle, cfg), ["Q16 FAIL", "Q17 not run"])

    def test_campaign_files_need_everything(self):
        """idle_all and during_all: what the qualification must have passed before each starts."""
        need = {}
        for name in ("idle_all", "during_all"):
            cfg = C.load_campaign(C.HOST / "campaigns" / f"{name}.toml")
            need[name] = required_tests(spec_cells(C.class_specs(cfg)), cfg)
        base = ["Q0", "Q1", "Q2", "Q3", "Q5", "Q6", "Q7", "Q8", "Q10", "Q14", "Q15", "Q16", "Q17"]
        self.assertEqual(sorted(need["idle_all"]), sorted(base))
        self.assertEqual(sorted(need["during_all"]), sorted(base + ["Q4", "Q12", "Q13"]))
        default = {n for n, _ in cli._parse_q(C.load()["qualify"]["tests"])} | {"Q1"}   # Q1 runs in prepare()
        self.assertFalse(set(need["during_all"]) - default, "the default selftest --qualify leaves out a needed test")
        self.assertFalse(set(need["idle_all"]) - {n for n, _ in cli._parse_q(cli.DEFAULT_TESTS)} - {"Q1"})

    def test_records_of_an_earlier_host_do_not_count(self):
        fp = {"bit": "x"}
        with tempfile.TemporaryDirectory() as d:
            for i, host in enumerate(("3.4.1", None, "3.5.3")):
                stem = f"2026-12-0{i + 1}_0000_x"
                p = qualification_dir(Path(d)) / stem / f"{stem}_qualify.json"
                p.parent.mkdir(parents=True)
                rec = {"design_fingerprint": fp, "server": "1.0.11", "created": stem,
                       "tests": {"Q10": {"pass": host is None or host < "3.5"}, "Q16": {"pass": host == "3.5.3"}}}
                if host:
                    rec["host"] = host
                p.write_text(json.dumps(rec))
                q = find_qualification(Path(d), fp, server="1.0.11")
                if host != "3.5.3":
                    self.assertIsNone(q, host)          # 3.4.1 passed Q10 by reading the masked block RAM: not used
            self.assertEqual((q["tests"]["Q10"]["pass"], q["tests"]["Q16"]["pass"], len(q["sources"])), (False, True, 1))

    def test_in_burst_tests_count_from_host_353(self):
        """Host 3.5.3 (review 2026-12-03, S01): in a record of host 3.5.0-3.5.2 the tests that stop inside a burst (Q4, Q12,
        Q13, Q14, Q16) do not count, its other tests do; a later 3.5.3 record of only those tests completes it."""
        from mldsafi.campaign import DURING_TESTS
        fp = {"bit": "x"}
        with tempfile.TemporaryDirectory() as d:
            for stem, host, names in (("2026-12-02_2220_x", "3.5.1", ("Q0", "Q4", "Q10", "Q12", "Q13", "Q14", "Q16")),
                                      ("2026-12-03_0900_x", "3.5.3", DURING_TESTS)):
                p = qualification_dir(Path(d)) / stem / f"{stem}_qualify.json"
                p.parent.mkdir(parents=True)
                p.write_text(json.dumps({"design_fingerprint": fp, "server": "1.0.11", "created": stem, "host": host,
                                         "tests": {k: {"pass": True} for k in names}}))
                q = find_qualification(Path(d), fp, server="1.0.11")
                if host == "3.5.1":
                    self.assertEqual(sorted(q["tests"]), ["Q0", "Q10"])
            self.assertEqual(sorted(q["tests"]), sorted(["Q0", "Q10", *DURING_TESTS]))
            self.assertTrue(all(q["tests"][k]["source"].endswith("2026-12-03_0900_x_qualify.json")
                                for k in DURING_TESTS))
            self.assertEqual(len(q["sources"]), 2)

    def test_runner_does_not_start_until_qualified(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d, ["campaign.require_qualification=true"])
            res = runner.run()
            self.assertTrue(res["stopped"], res)
            for k in ("Q0 not run", "Q10 not run", "Q14 not run", "Q15 not run", "Q16 not run", "Q17 not run"):
                self.assertIn(k, res["reason"])
            self.assertEqual((store.results(), skr.injects), ([], 0), "something ran before the gate")
            need = required_tests({(t.cls, "idle") for t in ts}, cfg)
            for k in need:
                runner.state.qualify(k, {"pass": k != "Q16"}, "")
            res = Runner(rig, store, "idle", logs.append, state=runner.state).run()
            self.assertTrue(res["stopped"] and "Q16 FAIL" in res["reason"], res)
            runner.state.qualify("Q16", {"pass": True}, "")
            res = Runner(rig, store, "idle", logs.append, state=runner.state).run()
            self.assertFalse(res["stopped"], res)
            self.assertEqual(len(store.results()), len(ts))
            # every ess and bram flip undone (a flip-flop's is not: the design overwrites it, and the reset clears it)
            self.assertEqual(sum(fw.flipped.get(t.key(), 0) % 2 for t in ts if t.cls in ("ess", "bram")), 0)


class TestBramConfig(unittest.TestCase):
    def test_bram_observe_refused(self):
        with self.assertRaises(ValueError) as e:
            C.class_specs(C.load(None, ['classes.bram.mode="count"', "classes.bram.count=1", "classes.bram.observe=true"]))
        self.assertIn("masks block-RAM content readback", str(e.exception))

    def test_bram_unobserved_by_default(self):
        cfg = C.load(None, ['classes.bram.mode="count"', "classes.bram.count=1", 'classes.ess.mode="count"',
                            "classes.ess.count=1"])
        s = C.class_specs(cfg)
        self.assertIs(s["bram"]["observe"], False)
        self.assertIsNot(s["ess"]["observe"], False)


# -- Q10 ---------------------------------------------------------------------------------------------------------------
class TestQ10(QualCase):
    def test_pass(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            fw.effects = {CONTROL: "sign"}
            skr.bram_init = {CONTROL}                 # the table bit holds 1: a masked read shows 0
            r = Q.q10_bram(rig, runner, controls(), logs.append)
            self.assertTrue(r["pass"], r)
            self.assertEqual((r["failed_main"], r["persisted"], r["restored"]), (1, 1, 1))
            self.assertTrue(r["readback"]["masked"])  # informative: the 1.0.11 mask
            self.assertEqual(r["readback"]["target_reads"], 0)
            self.assertEqual(skr.programs, 0)
            self.no_flip_left(fw)

    def test_pass_with_a_hang_a_reset_does_not_clear(self):
        """A twiddle bit that wedges the accelerator (2026-11-20_1841_idle_all #186629): fails, still fails after a
        reset, clean after one flip-back."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            fw.effects = {CONTROL: "stuck"}
            r = Q.q10_bram(rig, runner, controls(), logs.append)
            self.assertTrue(r["pass"], r)
            self.assertEqual(skr.programs, 0)
            self.no_flip_left(fw)

    def test_fails_when_the_flipback_does_not_take(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            fw.effects = {CONTROL: "sign"}
            skr.no_flipback = {CONTROL}
            r = Q.q10_bram(rig, runner, controls(), logs.append)
            self.assertFalse(r["pass"])
            self.assertEqual((r["restored"], r["rows"][0]["recovery"]), (0, "program"))
            self.assertEqual(skr.programs, 1)        # programmed away: the board is clean for the next tests
            self.assertTrue(rig.check().clean)
            self.no_flip_left(fw)

    def test_fails_when_the_flip_has_no_effect(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            fw.effects = {}
            r = Q.q10_bram(rig, runner, controls(), logs.append)
            self.assertFalse(r["pass"])
            self.assertEqual((r["failed_main"], r["persisted"]), (0, 0))

    def test_no_control(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            self.assertFalse(Q.q10_bram(rig, runner, [], logs.append)["pass"])


# -- Q12 and Q14 -------------------------------------------------------------------------------------------------------
class TestDoubleFlips(QualCase):
    def disturb(self, skr, fw, cls):
        """Every inject_at of `cls` also damages live state elsewhere (a dummy bit whose flip fails the next signing),
        as server 1.0.3's flip-flop injection did (2026-11-27)."""
        orig, k = skr.inject_at, iter(range(10 ** 6))

        def inject_at(far, word, bit, c):
            if c == cls:
                dummy = (0x7FFFFF00, 0, next(k) % 32 + 32 * (next(k) % 4))
                fw.effects[dummy] = "transient"
                orig(*dummy, "ff")
            return orig(far, word, bit, c)
        skr.inject_at = inject_at

    def test_q14_pass(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            r = Q.q14_double_flips(rig, ts, 6, logs.append)
            self.assertTrue(r["pass"], r)
            self.assertEqual(set(r["cells"]), {f"{c} {t}" for c, t in Q.Q14_CELLS})
            self.assertEqual((r["cycles"], r["failed"]), (6 * len(Q.Q14_CELLS), 0))
            self.assertEqual(bram_reads(skr), [])
            self.no_flip_left(fw)

    def test_q14_fails_when_an_injection_disturbs_the_design(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            self.disturb(skr, fw, "lutram")
            r = Q.q14_double_flips(rig, ts, 6, logs.append)
            self.assertFalse(r["pass"])
            self.assertGreater(r["cells"]["lutram idle"]["failed"], 0)
            self.assertEqual(r["cells"]["ess idle"]["failed"], 0)

    def other_bits_once(self, skr, fw, t, outside_column=False):
        """The first inject_at of target t also flips another configuration bit, which fails every signing while it stays:
        in t's own frame (visible in the column, as the minor-7 events of server 1.0.3 and 1.0.11) or, with
        outside_column, in the next column (damage the column readback cannot see)."""
        orig, done = skr.inject_at, []
        other = (t.far + (0x80 if outside_column else 0), (t.word + 1) % 123, t.bit)
        fw.effects[other] = "sign"

        def inject_at(far, word, bit, c):
            if (far, word, bit) == (t.far, t.word, t.bit) and not done:
                done.append(1)
                orig(*other, "ess")
            return orig(far, word, bit, c)
        skr.inject_at = inject_at
        return other

    def test_q14_other_bits_repaired_by_the_frame_rung(self):
        """2026-12-02: one ess double flip (minor 7) left other bits of its column changed and every burst after it
        failed. Host 3.5.1 sees the column not restored, repairs it with the frame rung, and goes on: one failure, not a
        cascade; visible and repaired, so the cell passes (below NOT_RESTORED_MAX)."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            t = next(x for x in ts if x.cls == "ess")
            self.other_bits_once(skr, fw, t)
            r = Q.q14_double_flips(rig, ts, 60, logs.append, runner)
            c = r["cells"]["ess idle"]
            self.assertEqual((c["failed"], c["not_restored"], c["failed_hidden"], c["recovered"]), (1, 1, 0, {"frame": 1}))
            self.assertEqual(c["errors"][0]["other_bits"], 1)
            self.assertTrue(r["pass"], r)
            self.assertEqual((r["failed"], r["not_restored"], skr.programs), (1, 1, 0))
            self.assertTrue(any("column not restored (1 other bits); recovered: frame" in s for s in logs), logs[-5:])
            self.no_flip_left(fw)
            row = Q._cell(r, "Q14")[2]
            self.assertIn("ess idle 1/60 (1 column not restored, repaired: frame 1)", row)

    def test_q14_damage_readback_cannot_see_fails_without_cascade(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            t = next(x for x in ts if x.cls == "ess")
            self.other_bits_once(skr, fw, t, outside_column=True)
            r = Q.q14_double_flips(rig, ts, 6, logs.append, runner)
            c = r["cells"]["ess idle"]
            self.assertFalse(r["pass"])
            self.assertEqual((c["failed"], c["failed_hidden"], c["not_restored"], c["recovered"]), (1, 1, 0, {"program": 1}))
            self.assertEqual(skr.programs, 1)
            self.assertEqual(r["failed"], 1)                       # every other cell and cycle clean after programming
            # without a runner (no programming) the cell stops instead of failing every cycle after it
            (Path(d) / "b").mkdir()
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(Path(d) / "b")
            t = next(x for x in ts if x.cls == "ess")
            self.other_bits_once(skr, fw, t, outside_column=True)
            r = Q.q14_double_flips(rig, ts, 6, logs.append)
            self.assertIn("not brought back clean", r["cells"]["ess idle"]["stopped"])
            self.assertEqual(r["cells"]["ess idle"]["cycles"], 1)

    def test_q14_too_many_columns_not_restored_fails(self):
        """Every ess inject_at also changes another bit of its column: visible and repaired each time, but far above
        NOT_RESTORED_MAX, so the server's configuration injection is not clean."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            orig = skr.inject_at

            def inject_at(far, word, bit, c):
                if c == "ess" and fw.flipped.get((far, word, bit), 0) % 2 == 0:
                    orig(far, (word + 2) % 123, bit, "ess")
                return orig(far, word, bit, c)
            skr.inject_at = inject_at
            r = Q.q14_double_flips(rig, ts, 6, logs.append, runner)
            self.assertFalse(r["cells"]["ess idle"]["pass"])
            self.assertEqual(r["cells"]["ess idle"]["not_restored"], 6)
            self.assertEqual(r["cells"]["ess idle"]["recovered"], {"frame": 6})

    def test_q14_needs_every_class(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            r = Q.q14_double_flips(rig, [t for t in ts if t.cls != "lutram"], 2, logs.append)
            self.assertFalse(r["pass"])
            self.assertIn("error", r["cells"]["lutram idle"])

    def test_q12_fails_when_a_block_ram_injection_disturbs_the_burst(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            self.disturb(skr, fw, "bram")
            r = Q.q12_bram_during(rig, ts, 8, logs.append)
            self.assertFalse(r["pass"])
            self.assertGreater(r["failed"], 0)


# -- Q15 ---------------------------------------------------------------------------------------------------------------
class TestQ15(QualCase):
    def test_pass(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            r = Q.q15_readback(rig, runner, ts, n=5, log=logs.append, cache_dir=Path(d) / "cache")
            self.assertTrue(r["pass"], r)
            a, b, c = r["columns"], r["audit"], r["capture"]
            self.assertEqual((a["columns"], a["seen"], a["restored"], a["written_back"], a["checks_clean"]),
                             (2, 2, 2, 2, 2))   # the sim's ess bits sit in two columns
            self.assertTrue(b["found_exact"] and b["left_after_flipback"] == 0, b)
            self.assertEqual((c["targets"], c["seen"]), (2, 2))
            self.assertEqual(skr.programs, 0)
            self.no_flip_left(fw)

    def test_fails_when_configuration_readback_is_masked(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            cols = {t.far >> 7 for t in ts if t.cls == "ess"}
            skr.cram_masked = {f for f in skr.far_list if f >> 7 in cols}
            r = Q.q15_readback(rig, runner, ts, n=5, log=logs.append, cache_dir=Path(d) / "cache")
            self.assertFalse(r["pass"])
            self.assertEqual(r["columns"]["seen"], 0)
            self.assertFalse(r["audit"]["found_exact"])

    def test_needs_ess_and_ff(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            self.assertFalse(Q.q15_readback(rig, runner, [t for t in ts if t.cls != "ff"], log=logs.append)["pass"])


# -- Q16 ---------------------------------------------------------------------------------------------------------------
class TestQ16(QualCase):
    def golden(self, rig, logs):
        from mldsafi.pool import golden_run
        golden_run(rig.board, rig.pool, rig.gk, logs.append)
        rig.cur_set = None
        rig.reinit()

    def test_pass(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d, pool=True)
            self.golden(rig, logs)
            fw.effects = {CONTROL: "sign"}
            skr.bram_init = {CONTROL}
            counts = store.manifest()["counts"]
            r = Q.q16_end_to_end(rig, ts, controls(), n=2, log=logs.append, out_dir=Path(d),
                                 cache_dir=Path(d) / "cache", counts=counts)
            self.assertTrue(r["pass"], r)
            per = sum(min(2, ALL[c]) for c in ALL)
            # the control at idle and at during: 2 control faults
            self.assertEqual((r["faults"], r["planned"], r["controls"]), (2 * (per + 1), 2 * (per + 1), 2))
            self.assertEqual(r["outcomes"]["control idle"], {"SDC": 1})
            self.assertTrue(r["final_check_clean"])
            self.assertEqual(r["audit_bits"], 0)
            self.assertIn("bram during", r["s_per_fault"])
            self.assertEqual(set(r["campaign_hours"]), {"idle_all", "during_all"})
            rows = Store(Path(d) / "q16", "q16").results()
            self.assertEqual(Path(r["file"]), Store(Path(d) / "q16", "q16").results_p)
            self.assertEqual(len(rows), r["faults"])
            self.assertTrue(all(x["pre"] == "reset" for x in rows))
            self.assertTrue(all(x["repair"] == "flipback" for x in rows if x["cls"] == "bram"))
            self.assertTrue(all(x["repair"] == "flipback-after" for x in rows if x["cls"] == "lutram"))
            self.assertTrue(any(x["obs"] == "SEEN" for x in rows if x["cls"] == "ff"))   # one captured at idle
            self.assertTrue(all(x["obs"] == "SEEN" and x["restored"] == "1" for x in rows if x["cls"] == "ess"))
            self.assertEqual(bram_reads(skr), [])
            self.assertEqual(skr.programs, 0)
            # the campaign files' settings were only for Q16
            self.assertFalse(cfg["recovery"]["reset_before_fault"] or cfg["recovery"]["lutram_flipback"])
            self.assertTrue(rig.check().clean)

    def test_fails_when_a_control_is_not_flipped_back(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d, pool=True)
            self.golden(rig, logs)
            fw.effects = {CONTROL: "sign"}
            skr.no_flipback = {CONTROL}
            r = Q.q16_end_to_end(rig, ts, controls(), n=1, log=logs.append, out_dir=Path(d),
                                 cache_dir=Path(d) / "cache")
            self.assertFalse(r["pass"])
            self.assertIn("needed programming", {p["kind"] for p in r["problems"]})

    def test_fails_when_a_fault_leaves_state_behind(self):
        """A flip-flop fault whose effect survives its post-check (residue): the next fault's start is not clean."""
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d, pool=True)
            self.golden(rig, logs)
            fw.effects = {CONTROL: "sign"}
            ess = [t for t in ts if t.cls == "ess"][-1]
            skr.no_flipback = {ess.key()}
            r = Q.q16_end_to_end(rig, ts, controls(), n=1, log=logs.append, out_dir=Path(d),
                                 cache_dir=Path(d) / "cache")
            self.assertFalse(r["pass"])
            self.assertIn("ess flip-back not restored", {p["kind"] for p in r["problems"]})

    def test_needs_the_pool_and_its_golden_run(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            self.assertIn("pool", Q.q16_end_to_end(rig, ts, controls(), log=logs.append, out_dir=Path(d))["error"])
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d, pool=True)
            self.assertIn("golden", Q.q16_end_to_end(rig, ts, controls(), log=logs.append, out_dir=Path(d))["error"])


# -- Q17, Q9 -----------------------------------------------------------------------------------------------------------
class TestQ17Q9(QualCase):
    def test_q17_programs_and_comes_back(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            r = Q.q17_program(rig, runner, logs.append)
            self.assertTrue(r["pass"], r)
            self.assertEqual((skr.programs, r["gate"]), (1, 1))

    def test_q9_times_every_class(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs, store, ts, runner = self.setup_rig(d)
            r = Q.q9_timing(rig, ts, 4)
            for k in ("inject_cram_ms", "inject_ff_ms", "inject_lutram_ms", "inject_bram_ms", "full_read_s",
                      "capture_s", "reset_before_fault_ms"):
                self.assertIn(k, r)
            self.no_flip_left(fw)

    def test_qualify_draws(self):
        need = cli.qualify_draws({n for n, _ in cli._parse_q(cli.DEFAULT_TESTS)})
        self.assertEqual(set(need), {"ess", "ff", "lutram", "bram"})
        self.assertTrue(all(v >= 1000 for v in need.values()), need)


if __name__ == "__main__":
    unittest.main()
