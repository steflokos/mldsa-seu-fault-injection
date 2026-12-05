"""Host 3.5.1: a multi-bit injection (the observer saw the target bit AND other bits of the column change, SEEN+OTHER) is
not a single-bit upset. It keeps its outcome in results.csv but is left out of every rate like INFRA, and the top-up
draws a replacement (classify.multi_bit / in_rates)."""
from __future__ import annotations

import csv
import json
import tempfile
import types
import unittest
from unittest import mock
from pathlib import Path

from mldsafi import config as C
from mldsafi import paired as P
from mldsafi import rates as R
from mldsafi.campaign import Store, plan_campaign
from mldsafi.classify import in_rates, multi_bit
from mldsafi.state import CampaignState
from mldsafi.stats import final_rates, summarize

from .test_campaign_files import SimCase

FIELDS = ["id", "cls", "far", "word", "bit", "timing", "attempt", "outcome", "pattern", "kinds", "sig_verifies", "obs",
          "pair"]


def row(i, outcome, obs="SEEN", cls="ess", timing="idle", **kw) -> dict:
    return {"id": str(i), "cls": cls, "far": f"{0x1000 + i:#010x}", "word": "3", "bit": "5", "timing": timing,
            "attempt": "1", "outcome": outcome, "obs": obs, "pattern": "", "kinds": "", **kw}


ROWS = [row(0, "MASKED"), row(1, "MASKED"), row(2, "SDC", kinds="SIG_WRONG"),
        row(3, "SDC", "SEEN+OTHER", kinds="SIG_WRONG"),      # multi-bit: its failure must not count
        row(4, "MASKED", "SEEN+OTHER"),                       # multi-bit: its MASKED must not count either
        row(5, "INFRA", "")]


class TestRule(unittest.TestCase):
    def test_multi_bit(self):
        self.assertTrue(multi_bit({"cls": "ess", "obs": "SEEN+OTHER"}))
        self.assertTrue(multi_bit({"cls": "lutram", "obs": "SEEN+OTHER"}))
        self.assertFalse(multi_bit({"cls": "ff", "obs": "SEEN+OTHER"}))   # the capture judges the target bit alone
        for obs in ("SEEN", "NOT_SEEN", "ELSEWHERE", "", None):
            self.assertFalse(multi_bit({"cls": "ess", "obs": obs}), obs)

    def test_in_rates(self):
        self.assertTrue(in_rates({"cls": "ess", "outcome": "SDC", "obs": "SEEN"}))
        self.assertTrue(in_rates({"cls": "bram", "outcome": "MASKED"}))      # no observer: counts
        self.assertFalse(in_rates({"cls": "ess", "outcome": "SDC", "obs": "SEEN+OTHER"}))
        self.assertFalse(in_rates({"cls": "ess", "outcome": "INFRA"}))
        self.assertFalse(in_rates({"cls": "ess", "outcome": ""}))


class TestRates(unittest.TestCase):
    def test_final_rates(self):
        f = final_rates(ROWS)["ess|idle"]
        self.assertEqual((f["n"], f["valid"], f["k"], f["multi_bit"]), (6, 3, 1, 2))
        self.assertAlmostEqual(f["vf"], 1 / 3, places=4)
        self.assertEqual(f["outcomes"], {"MASKED": 2, "SDC": 1, "INFRA": 1})   # the multi-bit rows apart
        text = summarize(ROWS)
        self.assertIn("multi-bit (left out)", text)
        self.assertIn("| ess | idle | 6 | 2 | 1 | 0 | 0 | 0 | 1 | 2 | 3 |", text)

    def test_paired(self):
        idle = P.valid_by_bit(ROWS, "idle")
        self.assertEqual(sorted(int(r["id"]) for r in idle.values()), [0, 1, 2])
        pairs = [row(0, "MASKED", pair="0"), row(1, "SDC", "SEEN+OTHER", pair="1", kinds="SIG_WRONG"),
                 row(2, "MASKED", timing="during", pair="0"), row(3, "SDC", timing="during", pair="1", kinds="SIG_WRONG")]
        text = summarize(pairs)
        self.assertIn("| ess | 1 | 0 | 0 | 0 | 1 |", text)   # pair 1 is left out: its idle injection was multi-bit

    def test_rates_fraction(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "2026-12-02_2200_t"
            folder.mkdir()
            with open(folder / f"{folder.name}_results.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, FIELDS)
                w.writeheader()
                for r in ROWS:
                    w.writerow({k: r.get(k, "") for k in FIELDS})
            m = {"stem": folder.name, "counts": {"ess": {"host": 1000, "server": 1000}},
                 "config": {"sampling": {"confidence": 0.95}, "workload": {"signs": 8, "verifies": 8}},
                 "final": final_rates(ROWS)}
            (folder / f"{folder.name}_manifest.json").write_text(json.dumps(m), encoding="utf-8")
            v, info = R.Campaign("m", folder).fraction("ess", "idle", "strict")
            self.assertEqual((info["k"], info["valid"], info["infra"], info["multi_bit"]), (1, 3, 1, 2))
            self.assertNotIn("mismatch", info)

    def test_live_counts(self):
        st = CampaignState.__new__(CampaignState)
        st.d = {"counts": {}, "infra_only": {}, "rows": 0}
        st.derive(ROWS)
        self.assertEqual(st.d["counts"]["ess|idle"], {"done": 6, "valid": 3, "failures": 1})
        self.assertEqual(st.d["infra_only"], {"5": 1})


class TestTopup(SimCase):
    test_idle_campaign = test_during_and_infra = test_watchdog_crash = None  # inherited from TestCampaign: not again

    def test_topup_replaces_multi_bit(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 2}})
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs, cache=Path(d) / "cache")
            orig = r.run_fault
            bad = ts[0].id

            def run_fault(t, attempt):
                out = orig(t, attempt)
                if t.id == bad:           # the observer saw other bits of the column change too
                    out["obs"] = "SEEN+OTHER"
                return out
            r.run_fault = run_fault
            res = r.run()
            self.assertFalse(res["stopped"], res)
            plan = store.plan()
            self.assertEqual(len(plan), 3)                # one target drawn as its replacement
            rows = store.results()
            self.assertEqual(sum(1 for x in rows if in_rates(x)), 2)
            self.assertEqual([x["id"] for x in rows if multi_bit(x)], [str(bad)])
            self.assertEqual(len(rows), 3)                # the multi-bit target is not run again
            self.assertEqual(r.deficits(), {})
            self.assertEqual(r.state.d["counts"]["ess|idle"]["valid"], 2)



# -- host 3.5.1: a failed BSCAN write is tried again; a rig that fails every injection stops the run --------------------
class FakeBscanError(Exception):
    pass


class FakeDev:
    def __init__(self, fail: int):
        self.fail, self.value, self.writes = fail, 1, 0

    def write_bscan(self, prim, v):
        self.writes += 1
        if self.writes <= self.fail:
            raise FakeBscanError("failed to write bscan register 1: grpcServer: failed to write on BSCAN user register.")
        self.value = v

    def read_bscan(self, prim):
        return bytes([self.value])


def skr_with(fail: int):
    from mldsafi.skr import Skr
    logs = []
    s = Skr({"skraft": {"gate_retries": 5}}, {}, logs.append)
    s.dev, s.U1 = FakeDev(fail), None
    s._sk = types.SimpleNamespace(BscanError=FakeBscanError)
    return s, logs


class TestGate(unittest.TestCase):
    def test_bscan_error_tried_again(self):
        s, logs = skr_with(2)
        with mock.patch("mldsafi.skr.time.sleep") as sl:
            s.freeze()
        self.assertEqual((s.gate_read(), s.dev.writes), (0, 3))
        self.assertEqual([c.args[0] for c in sl.call_args_list], [0.1, 0.30000000000000004])
        self.assertIn("on try 3", logs[-1])

    def test_bscan_error_every_time(self):
        from mldsafi.skr import GateError
        s, _ = skr_with(99)
        with mock.patch("mldsafi.skr.time.sleep"), self.assertRaises(GateError) as cm:
            s.thaw()
        self.assertEqual(s.dev.writes, 5)
        self.assertIn("BSCAN user register", str(cm.exception))


class TestInfraInARow(SimCase):
    test_idle_campaign = test_during_and_infra = test_watchdog_crash = None  # inherited from TestCampaign: not again

    def test_stops_and_the_sequence_resumes_it(self):
        from mldsafi.cli import SEQUENCE_RETRY
        with tempfile.TemporaryDirectory() as d:
            cfg, fw, skr, rig, logs = self.rig(Path(d), {"ess": {"mode": "count", "count": 3}},
                                               extra=("campaign.max_infra_in_a_row=2",))
            store = Store(Path(d) / "c", "c")
            ts = plan_campaign(rig, store, C.class_specs(cfg), 5, "by-class", Path(d) / "cache")
            r = self.runner(rig, store, logs, cache=Path(d) / "cache")
            orig, broken = r.run_fault, {t.id for t in ts[1:]}   # one good fault, then the server fails every time

            def run_fault(t, attempt):
                if t.id in broken:
                    return {"id": t.id, "cls": t.cls, "far": f"{t.far:#010x}", "word": t.word, "bit": t.bit,
                            "attempt": attempt, "timing": "idle", "outcome": "INFRA", "error": "BscanError: simulated",
                            "t_total_ms": 1.0}
                return orig(t, attempt)
            r.run_fault = run_fault
            res = r.run()
            self.assertTrue(res["stopped"])
            self.assertTrue(res["reason"].startswith("INFRA in a row: 2 targets"), res["reason"])
            self.assertTrue(res["reason"].startswith(SEQUENCE_RETRY))
            self.assertIn("BscanError: simulated", res["reason"])
            rows = store.results()
            self.assertEqual(len({x["id"] for x in rows}), 3)          # the good one and 2 broken targets
            self.assertEqual(sum(x["outcome"] == "INFRA" for x in rows), 6)   # 3 attempts each



class TestSequenceSeed(unittest.TestCase):
    def test_qualification_draws_with_the_campaign_seed(self):
        import argparse
        from mldsafi.cli import _qualify_cfg
        host = Path(__file__).resolve().parents[1]
        cfg0 = C.load_campaign(host / "campaigns" / "idle_all.toml", [])
        q = _qualify_cfg(argparse.Namespace(config=None, set=[], port=None), cfg0)
        self.assertEqual(cfg0["campaign"]["seed"], 42)
        self.assertEqual(q["campaign"]["seed"], 42)
        self.assertEqual(C.load_campaign(host / "campaigns" / "during_all.toml", [])["campaign"]["seed"], 42)


if __name__ == "__main__":
    unittest.main()
