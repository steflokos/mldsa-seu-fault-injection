"""Offline tests of the deployment-rate calculator (mldsafi/rates.py, scenarios/README.md): the thesis's upset-rate
table, failure fractions read from a campaign folder exactly as the host's summary computes them, the scenario
arithmetic (flip-flop timing mix, P_meet, per use, checks), the shipped scenario files, and a simulated campaign
written by `fi.py campaign` used as a measurement."""
from __future__ import annotations

import contextlib
import copy
import csv
import io
import json
import math
import tempfile
import unittest
from pathlib import Path

from mldsafi import cli, rates as R
from mldsafi.stats import final_rates

from .test_campaign_files import SimRigFactory
from .test_host import LL_TEXT

HOST = Path(__file__).resolve().parents[1]
SCEN = HOST / "scenarios" / "scenarios.toml"


def inputs() -> dict:
    return R.load_toml(HOST / "scenarios" / "inputs.toml")


def ctx_with(cfg: dict, inp: dict | None = None, campaigns: dict | None = None) -> R.Context:
    return R.Context(cfg, inp or inputs(), HOST / "scenarios", campaigns or {})


BOUND = {k: "bound" for k in R.VF_KEYS}


class TestValAndFormat(unittest.TestCase):
    def test_envelope(self):
        a, b = R.Val(2, 1, 3), R.Val(10, 5, 20)
        self.assertEqual(a * b, R.Val(20, 5, 60))
        self.assertEqual(a + b, R.Val(12, 6, 23))
        self.assertEqual(sum([a, b], R.Val.exact(0)), R.Val(12, 6, 23))
        self.assertEqual(a.inverse(), R.Val(0.5, 1 / 3, 1.0))      # low and high swap
        self.assertEqual(R.rel_val(100, (-0.18, 0.18)), R.Val(100, 82, 118))

    def test_format(self):
        self.assertEqual(R.fmt(1537.2), "1,537")
        self.assertEqual(R.fmt(3.315e-14), "3.32e-14")
        self.assertEqual(R.fmt(1.5e9), "1.5e9")
        self.assertEqual(R.fmt_dur(650_618), "74.2 years")
        self.assertEqual(R.fmt_dur(0.011 / 3600), "0.011 s")


class TestThesisUpsetTable(unittest.TestCase):
    """05_evaluation.tex tab:upset-rate: vendor neutron cross-section x region bits x 13 n/cm2/h. Since 2026-11-20 the
    ess population is 44,519,491 (without the .ll state bits and the frames' middle words, DESIGN.md D10): 1,476 FIT
    at sea level. The thesis table still shows the old 46,373,723 bits (1,537 FIT) until it is updated."""

    def card(self, factor: float, devices: int = 1) -> tuple[R.Context, dict]:
        inp = inputs()
        inp["environment"]["t"] = {"label": "test", "factors": {"neutron": factor}}
        return ctx_with({"vf": BOUND}, inp), {"environment": "t", "devices": devices}

    def test_sea_level(self):
        ctx, card = self.card(1.0)
        r = R.compute("t", card, ctx)
        by = {c["cls"]: c for c in r["classes"]}
        self.assertEqual(round(by["ess"]["upsets"].mid * 1e9), 1476)
        self.assertEqual(round(by["bram"]["upsets"].mid * 1e9), 330)
        self.assertAlmostEqual(by["ess"]["upsets"].lo / by["ess"]["upsets"].mid, 0.82)
        self.assertAlmostEqual(1 / by["ess"]["upsets"].mid / R.HOURS_PER_YEAR, 77.3, places=1)
        self.assertEqual(r["status"], "placeholder f")

    def test_altitude_and_fleet(self):
        ctx, card = self.card(500.0)
        ess = R.compute("t", card, ctx)["classes"][0]
        self.assertAlmostEqual(ess["upsets"].mid * 1e9 / 7.38e5, 1, places=2)
        self.assertAlmostEqual(1 / ess["upsets"].mid / 24, 56.4, delta=0.5)      # 56 days
        ctx, card = self.card(1.0, 1000)
        r = R.compute("t", card, ctx)
        self.assertAlmostEqual(r["fleet_mttf_h"].mid, r["mttf_h"].mid / 1000)


def write_campaign(folder: Path, rows: list[dict], counts: dict, workload: dict | None = None) -> Path:
    folder.mkdir(parents=True)
    stem = folder.name
    fields = ["id", "cls", "timing", "attempt", "outcome", "pattern", "kinds", "sig_verifies"]
    with open(folder / f"{stem}_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    m = {"stem": stem, "counts": counts,
         "config": {"sampling": {"confidence": 0.95}, "workload": workload or {"signs": 8, "verifies": 8}}}
    with open(folder / f"{stem}_results.csv", newline="", encoding="utf-8") as f:
        m["final"] = final_rates(list(csv.DictReader(f)), m)
    (folder / f"{stem}_manifest.json").write_text(json.dumps(m), encoding="utf-8")
    return folder


ROWS = ([{"id": str(i), "cls": "ess", "timing": "idle", "outcome": "MASKED"} for i in range(6)]
        + [{"id": "6", "cls": "ess", "timing": "idle", "outcome": "SDC", "kinds": "SIG_WRONG", "sig_verifies": "1"},
           {"id": "7", "cls": "ess", "timing": "idle", "outcome": "MASKED", "attempt": "1"},
           {"id": "7", "cls": "ess", "timing": "idle", "outcome": "SDC", "kinds": "VER_FALSE_REJECT", "attempt": "2"},
           {"id": "8", "cls": "ess", "timing": "idle", "outcome": "DUE_HANG"},
           {"id": "9", "cls": "ess", "timing": "idle", "outcome": "INFRA"},
           {"id": "10", "cls": "ff", "timing": "during", "outcome": "SDC", "kinds": "SIG_WRONG", "sig_verifies": "0"},
           {"id": "11", "cls": "ff", "timing": "during", "outcome": "MASKED"},
           {"id": "12", "cls": "ff", "timing": "during-late", "outcome": "SDC", "kinds": "SIG_WRONG"},
           {"id": "13", "cls": "ff", "timing": "idle", "outcome": "MASKED"},
           {"id": "14", "cls": "ff", "timing": "idle", "outcome": "LATENT"}])


class TestCampaignFractions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = write_campaign(Path(self.tmp.name) / "2026-12-01_1200_t", ROWS,
                                     {"ess": {"host": 1000, "server": 1000}, "ff": {"host": 50, "server": 50}})
        self.camp = R.Campaign("m", self.folder)

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_as_the_host_summary(self):
        fin = self.camp.manifest["final"]
        for failure, field, ci in (("strict", "vf", "ci"), ("lenient", "vf_lenient", "ci_lenient")):
            v, info = self.camp.fraction("ess", "idle", failure)
            self.assertAlmostEqual(v.mid, fin["ess|idle"][field], places=5)
            self.assertAlmostEqual(v.lo, fin["ess|idle"][ci][0], places=5)
            self.assertAlmostEqual(v.hi, fin["ess|idle"][ci][1], places=5)
            self.assertNotIn("mismatch", info)
        v, info = self.camp.fraction("ess", "idle", "strict")
        self.assertEqual((info["k"], info["valid"], info["infra"]), (3, 9, 1))   # last attempt of id 7 counts

    def test_failure_definitions(self):
        f = lambda d: self.camp.fraction("ess", "idle", d)[1]["k"]   # noqa: E731
        self.assertEqual((f("strict"), f("lenient"), f("sdc"), f("sdc_lenient"), f("due")), (3, 2, 2, 1, 1))
        self.assertEqual((f("false_reject"), f("false_accept"), f("invalid_signature")), (1, 0, 0))
        v, info = self.camp.fraction("ff", "during", "strict")
        self.assertEqual((info["k"], info["valid"], info["late"]), (1, 2, 1))   # during-late rows are not during

    def test_measured_scenario(self):
        vf = {"ess": "m:ess|idle", "lutram": "bound", "bram": "bound", "ff_idle": "m:ff|idle",
              "ff_during": "m:ff|during"}
        ctx = ctx_with({"vf": vf}, campaigns={"m": self.camp})
        card = {"environment": "sea_level", "duty": 0.25, "workload": "verify"}
        r = R.compute("t", card, ctx)
        ff = next(c for c in r["classes"] if c["cls"] == "ff")
        self.assertAlmostEqual(ff["f"].mid, 0.25 * 0.5 + 0.75 * 0.5)
        self.assertEqual((ff["N"], r["classes"][0]["N"]), (50, 1000))           # populations from the manifest
        self.assertIn("manifest of 2026-12-01_1200_t", ff["N_source"])
        self.assertTrue(any("verify-only run" in n for n in r["notes"]), r["notes"])
        r = R.compute("t", card, ctx, "false_accept")
        self.assertTrue(any("cannot occur" in n for n in r["notes"]), r["notes"])

    def test_bad_specs(self):
        ctx = ctx_with({"vf": BOUND}, campaigns={"m": self.camp})
        for spec in ("x:ess|idle", "prior:none", "m:bram|idle", "nonsense"):
            with self.assertRaises(ValueError, msg=spec):
                R.resolve_vf(spec, "strict", ctx)


class TestScenarioArithmetic(unittest.TestCase):
    def test_meet_use_and_checks(self):
        ctx = ctx_with({"vf": {**BOUND, "ess": 0.5}})
        card = {"environment": "sea_level", "devices": 2, "mission_hours": 1000, "duty": 0.0, "ops_per_hour": 10,
                "repair": {"kind": "power_cycle", "period_h": 0.2}, "use_window_s": 36, "target": {"fit": 10}}
        r = R.compute("t", card, ctx)
        self.assertAlmostEqual(r["p_meet"], 1 - math.exp(-1))
        ess = r["classes"][0]
        self.assertAlmostEqual(ess["fail"].mid, ess["upsets"].mid * 0.5 * r["p_meet"])
        ff = next(c for c in r["classes"] if c["cls"] == "ff")
        self.assertEqual(ff["p_meet"], 1.0)                                      # flip-flops are not persistent
        lam = sum(c["fail"].mid for c in r["classes"])
        self.assertAlmostEqual(r["fit"].mid, lam * 1e9)
        self.assertAlmostEqual(r["fleet_events"].mid, lam * 2 * 1000)
        self.assertAlmostEqual(r["p_use"].mid, sum(c["upsets"].mid * c["f"].mid for c in r["classes"]) * 0.01)
        self.assertAlmostEqual(r["target_ratio"].mid, r["fit"].mid / 10)
        self.assertAlmostEqual(r["ops_per_upset"], 1.0)

    def test_coexisting_upsets_and_missing_inputs(self):
        ctx = ctx_with({"vf": BOUND})
        r = R.compute("t", {"environment": "geo", "mission_hours": 131_490, "repair": {"kind": "none"}}, ctx)
        self.assertTrue(any("single-upset model" in n for n in r["notes"]), r["notes"])
        r = R.compute("t", {"environment": "leo", "repair": {"kind": "scrub", "period_s": 0.022}}, ctx)
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(len(r["missing"]), 2)

    def test_cards(self):
        cards = R.scenario_cards({"scenario": {"a": {"x": 1, "y": 2}, "b": {"base": "a", "y": 3}}})
        self.assertEqual(cards["b"], {"x": 1, "y": 3})
        with self.assertRaises(ValueError):
            R.scenario_cards({"scenario": {"a": {"base": "b"}, "b": {"base": "a"}}})
        with self.assertRaises(ValueError):
            R.compute("t", {"environment": "sea_level"}, ctx_with({"vf": BOUND}), "nope")


class TestShippedScenarios(unittest.TestCase):
    def test_all_cards_run(self):
        with tempfile.TemporaryDirectory() as d:
            results, out = R.run(SCEN, out_dir=Path(d))
            self.assertTrue((out / "rates.md").exists())
            data = json.loads((out / "rates.json").read_text(encoding="utf-8"))
        names = [r["name"] for r in results]
        self.assertEqual(names[0], "A1")
        self.assertEqual(len(data), len(names))
        status = {r["name"]: r["status"] for r in results}
        self.assertEqual(status["S1"], "incomplete")                             # LEO rates are an open point
        # measured once [measurements] names campaigns; placeholders (bound) while it is empty (the 2026-11-22 campaigns
        # were archived on 2026-12-02 and the reruns are pending)
        want = "measured" if R.load_toml(SCEN).get("measurements") else "placeholder f"
        self.assertTrue(all(s == want for n, s in status.items() if n != "S1"), status)
        by = {r["name"]: r for r in results}
        self.assertAlmostEqual(by["A3"]["fleet_fit"].mid / (by["A1"]["fit"].mid * 1e6), 1, places=12)
        self.assertGreater(by["A2_3000"]["fit"].mid, by["A2_1600"]["fit"].mid)
        self.assertGreater(by["D1n"]["ops_per_upset"], 1e8 * by["D1"]["ops_per_upset"])

    def test_cli_refuses_bad_input(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(R.main([str(SCEN), "--only", "Z9"]), 8)
            self.assertEqual(R.main([str(SCEN), "--vf", "xx=bound"]), 8)
        self.assertIn("configuration:", out.getvalue())


class TestWithSimulatedCampaign(unittest.TestCase):
    """A campaign written by `fi.py campaign` on the simulated board, then used as a measurement."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old_rig, self.old_cache = cli.Rig, cli.CACHE
        cli.Rig, cli.CACHE = SimRigFactory(), self.d / "cache"

    def tearDown(self):
        cli.Rig, cli.CACHE = self.old_rig, self.old_cache
        self.tmp.cleanup()

    def test_campaign_folder_as_measurement(self):
        files = {}
        for k, name in (("bit", "x.bit"), ("ll", "x.ll"), ("ebd", "x.ebd"), ("xdc", "x.xdc")):
            files[k] = self.d / name
            files[k].write_text(LL_TEXT if k == "ll" else k)
        sk = "\n".join(f'{k} = "{v.as_posix()}"' for k, v in files.items())
        p = self.d / "c.toml"
        p.write_text(f'[campaign]\nname = "t"\nseed = 7\nrequire_qualification = false\nresults_dir = "{(self.d / "results").as_posix()}"\n'
                     f'[skraft]\n{sk}\n[workload]\nvectors = 2\n'
                     '[classes.ess]\nmode = "count"\ncount = 3\nobserve = true\n'
                     '[classes.ff]\nmode = "count"\ncount = 2\ntiming = "idle"\nobserve = false\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["campaign", str(p)])
        self.assertEqual(code, 0, out.getvalue())
        folder = next(f for f in (self.d / "results").iterdir() if f.name.endswith("_t"))

        scen = self.d / "s.toml"
        cfg = (SCEN.read_text(encoding="utf-8")
               .replace('inputs = "inputs.toml"', f'inputs = "{(HOST / "scenarios" / "inputs.toml").as_posix()}"'))
        scen.write_text(cfg, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            # lutram and bram set here too: the simulated campaign has neither, and scenarios.toml now points [vf] at the
            # real idle campaign (2026-11-21)
            # --measure during as well: scenarios.toml names the real during campaign by a path relative to itself,
            # which does not resolve from this copy (2026-11-22)
            code = R.main([str(scen), "--only", "A1,D1", "--measure", f"idle={folder}", "--measure", f"during={folder}",
                           "--vf", "ess=idle:ess|idle",
                           "--vf", "ff_idle=idle:ff|idle", "--vf", "ff_during=idle:ff|idle",
                           "--vf", "lutram=bound", "--vf", "bram=bound", "--out", str(self.d / "o")])
        self.assertEqual(code, 0, out.getvalue())
        data = json.loads((self.d / "o" / "rates.json").read_text(encoding="utf-8"))
        a1 = data[0]
        self.assertEqual(a1["vf_info"]["ess"]["kind"], "measured")
        self.assertEqual(a1["vf_info"]["ess"]["valid"], 3)
        self.assertEqual(a1["vf_info"]["ess"]["campaign"], folder.name)
        m = json.loads(next(folder.glob("*_manifest.json")).read_text())
        self.assertEqual(a1["classes"][0]["N"], m["counts"]["ess"]["host"])
        self.assertAlmostEqual(a1["vf"]["ess"]["mid"], m["final"]["ess|idle"]["vf"], places=5)
        self.assertEqual(a1["status"], "placeholder f")                         # lutram and bram are still bounds
        md = (self.d / "o" / "rates.md").read_text(encoding="utf-8")
        self.assertIn(f"`idle` = {folder.name}", md)


if __name__ == "__main__":
    unittest.main()
