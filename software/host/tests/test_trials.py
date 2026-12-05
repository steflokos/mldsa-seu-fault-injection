"""fi.py trials (host 3.3.0): the differential test against the reference on the simulated board."""
from __future__ import annotations

import argparse
import csv
import json
import tempfile
import unittest
from pathlib import Path

from mldsafi import trials as TR
from mldsafi.cli import Log, cmd_trials

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here


class TestTrials(unittest.TestCase):
    def run_trials(self, n: int, corrupt_at: int = -1):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, d, extra_sets=[f'campaign.results_dir="{(d / "res").as_posix()}"'])
        if corrupt_at >= 0:   # the board's signature of one trial differs from the reference in one byte
            orig, count = rig.board.sign, {"n": 0}

            def sign(*args, **kw):
                s = orig(*args, **kw)
                if count["n"] == corrupt_at:
                    s["sig"] = bytes([s["sig"][0] ^ 1]) + s["sig"][1:]
                count["n"] += 1
                return s
            rig.board.sign = sign
        a = argparse.Namespace(n=n, seed=7, skraft=False)
        log = Log()
        rc = cmd_trials(a, cfg, log, rig=rig)
        log.close()
        out = next((d / "res").glob("*_trials"))
        with open(out / "trials.csv", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        return rc, rows, json.loads((out / "summary.json").read_text(encoding="utf-8"))

    def test_all_pass(self):
        rc, rows, s = self.run_trials(9)
        self.assertEqual(rc, 0)
        self.assertEqual((s["trials"], s["passed"], s["failed"]), (9, 9, 0))
        self.assertTrue(s["boundary_passed"])
        self.assertEqual([r["case"] for r in rows[:4]], ["boundary m1 c0", "boundary m1024 c255", "boundary m1 c255",
                                                         "boundary m1024 c0"])
        self.assertEqual(rows[7]["rnd"], "zero")                 # every eighth trial is deterministic
        self.assertTrue(all(r["neg_agree"] == "1" and r["ref_accepts_neg"] == "0" for r in rows))
        self.assertEqual(len({r["key_seed"] for r in rows}), 9)  # a fresh key pair per trial
        self.assertIn("design_id", s)

    def test_wrong_signature_fails(self):
        rc, rows, s = self.run_trials(5, corrupt_at=4)
        self.assertEqual(rc, 1)
        self.assertEqual((s["passed"], s["failed"]), (4, 1))
        self.assertEqual((rows[4]["sig_equal"], rows[4]["ref_accepts_board_sig"], rows[4]["ok"]), ("0", "0", "0"))

    def test_inputs_are_reproducible(self):
        import random
        a = [TR.draw(i, random.Random(3)) for i in range(1)]
        b = [TR.draw(i, random.Random(3)) for i in range(1)]
        self.assertEqual(a, b)
        r = random.Random(3)
        ds = [TR.draw(i, r) for i in range(40)]
        self.assertTrue(all(1 <= len(x["msg"]) <= 1024 and 0 <= len(x["ctx"]) <= 255 for x in ds))


if __name__ == "__main__":
    unittest.main()
