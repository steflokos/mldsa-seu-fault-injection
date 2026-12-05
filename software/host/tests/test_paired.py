"""The paired idle / during comparison (mldsafi.paired): the statistics, and the pairing on synthetic result folders."""
from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import tempfile
import unittest
from pathlib import Path

from mldsafi import paired as P

FIELDS = ["id", "cls", "far", "word", "bit", "info", "attempt", "timing", "outcome", "kinds", "sig_verifies", "inputs"]
NET = "hw_fi_i/mldsa_accelerator_2_0/U0/{}/x_reg[3]"
A, B = "grp_dataflow_fu_864/modA_U0", "grp_k_verify_1_fu_693/modB_U0"


def row(id_, cls, far, outcome, timing, net="", attempt=1, kinds="", sv="", inputs="k1:1.2.3.4"):
    return {"id": str(id_), "cls": cls, "far": far, "word": "5", "bit": "7", "info": NET.format(net) if net else "",
            "attempt": str(attempt), "timing": timing, "outcome": outcome, "kinds": kinds, "sig_verifies": sv,
            "inputs": inputs}


def write_folder(folder: Path, stem: str, rows: list[dict], status: str = "done") -> Path:
    folder.mkdir(parents=True)
    with open(folder / f"{stem}_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    man = {"design_id": "abc", "seed": 42, "status": "stopped",
           "config": {"sampling": {"confidence": 0.95}, "workload": {"pool": "p.json", "pool_seed": 1}}}
    (folder / f"{stem}_manifest.json").write_text(json.dumps(man), encoding="utf-8")
    (folder / f"{stem}_state.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return folder


IDLE = [
    row(1, "ff", "0x1", "SDC", "idle", A),                                   # F1 both
    row(2, "ff", "0x2", "MASKED", "idle", A, inputs="k2:1.2.3.4"),           # F2 during only; inputs differ
    row(3, "ff", "0x3", "DUE_HANG", "idle", B),                              # F3 idle only
    row(4, "ff", "0x4", "MASKED", "idle", B),                                # F4 neither
    row(5, "ff", "0x5", "INFRA", "idle", A, attempt=1),                      # F5: INFRA, then a valid retry
    row(5, "ff", "0x5", "MASKED", "idle", A, attempt=2),
    row(6, "ff", "0x6", "SDC", "idle", A),                                   # F6 idle only, no partner
    row(7, "ess", "0xE1", "SDC", "idle", kinds="VER_FALSE_ACCEPT"),          # E1 idle only, a false accept
    row(8, "ess", "0xE2", "MASKED", "idle"),                                 # E2: its during injection failed
]
DURING = [
    row(11, "ff", "0x1", "SDC", "during", A),
    row(12, "ff", "0x2", "SDC", "during", A, inputs="k9:1.2.3.4"),
    row(13, "ff", "0x3", "MASKED", "during", B),
    row(14, "ff", "0x4", "MASKED", "during-late", B),                       # F4: late, so no partner (since 2026-11-22)
    row(15, "ff", "0x5", "SDC", "during", A, kinds="SIG_WRONG", sv="1"),     # lenient: a valid signature
    row(17, "ff", "0x7", "MASKED", "during", A),                             # F7 during only, no partner
    row(18, "ess", "0xE1", "MASKED", "during"),
    row(19, "ess", "0xE2", "INFRA", "during"),
]


class TestStatistics(unittest.TestCase):
    def test_midp(self):
        self.assertAlmostEqual(P.mcnemar_midp(0, 5), 1 / 32)               # 2 (1/32 - 1/64)
        self.assertAlmostEqual(P.mcnemar_midp(1, 9), 12 / 1024)            # 2 (11/1024 - 5/1024)
        self.assertAlmostEqual(P.mcnemar_midp(9, 1), 12 / 1024)
        self.assertAlmostEqual(P.mcnemar_midp(3, 3), 1.0)
        self.assertEqual(P.mcnemar_midp(0, 0), 1.0)
        p = P.mcnemar_midp(20_000, 20_500)                                 # large counts stay finite and fast
        self.assertTrue(0.0 < p < 0.1)

    def test_asymptotic(self):
        self.assertAlmostEqual(P.mcnemar_asymptotic(10, 20), math.erfc(math.sqrt(100 / 30 / 2)))
        self.assertEqual(P.mcnemar_asymptotic(0, 0), 1.0)

    def test_newcombe(self):
        for a, b, c, d in ((40, 5, 30, 925), (0, 0, 0, 50), (12, 9, 2, 21), (0, 3, 0, 0), (100, 0, 0, 0)):
            n = a + b + c + d
            lo, hi = P.newcombe_paired(a, b, c, d)
            diff = (c - b) / n
            self.assertTrue(-1.0 <= lo <= diff <= hi <= 1.0, (a, b, c, d, lo, diff, hi))
        lo, hi = P.newcombe_paired(40, 5, 30, 925)                          # swapping b and c mirrors the interval
        lo2, hi2 = P.newcombe_paired(40, 30, 5, 925)
        self.assertAlmostEqual(lo, -hi2)
        self.assertAlmostEqual(hi, -lo2)
        # the pairing narrows the interval: positive correlation against a table with the same margins and phi = 0
        lo_c, hi_c = P.newcombe_paired(40, 5, 30, 925)
        self.assertLess(hi_c - lo_c, 2 * 1.96 * math.sqrt((70 / 1000 * 930 / 1000 + 45 / 1000 * 955 / 1000) / 1000))

    def test_holm(self):
        adj = P.holm([0.01, 0.04, 0.03, 0.005])
        for x, y in zip(adj, [0.03, 0.06, 0.06, 0.02]):
            self.assertAlmostEqual(x, y)
        self.assertEqual(P.holm([]), [])

    def test_module_of(self):
        self.assertEqual(P.module_of(NET.format(A), 2), A)
        self.assertEqual(P.module_of(NET.format(A), 1), "grp_dataflow_fu_864")
        self.assertEqual(P.module_of("hw_fi_i/mldsa_accelerator_2_0/U0/ap_CS_fsm_reg[0]", 2), "(top-level registers)")


class TestPairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.idle = write_folder(d / "i", "2026-11-22_0000_idle_all", IDLE)
        self.during = write_folder(d / "d", "2026-11-22_0100_during_all", DURING, status="stopped")

    def tearDown(self):
        self.tmp.cleanup()

    def rep(self, min_discordant=1):
        ir, im = P.load_folder(self.idle)
        dr, dm = P.load_folder(self.during)
        return P.compare(ir, dr, im, dm, depth=2, min_discordant=min_discordant)

    def test_tables(self):
        r = self.rep()
        s, l = r.classes["ff"]["strict"], r.classes["ff"]["lenient"]
        self.assertEqual((s["a"], s["b"], s["c"], s["d"]), (1, 1, 2, 0))
        self.assertEqual((l["a"], l["b"], l["c"], l["d"]), (1, 1, 1, 1))
        self.assertAlmostEqual(s["f_idle"], 2 / 4)
        self.assertAlmostEqual(s["f_during"], 3 / 4)
        self.assertAlmostEqual(s["diff"], 1 / 4)
        self.assertEqual(s["c_over_b"], 2.0)
        e = r.classes["ess"]["strict"]
        self.assertEqual((e["n"], e["b"], e["c"]), (1, 1, 0))
        self.assertEqual(r.kinds["ess"]["VER_FALSE_ACCEPT"]["b"], 1)
        self.assertEqual(r.kinds["ff"]["DUE_HANG"]["b"], 1)
        self.assertEqual(r.kinds["ff"]["SDC"]["c"], 2)

    def test_checks_and_unpaired(self):
        r = self.rep()
        self.assertEqual(r.checks["pairs whose inputs differ"], 1)
        self.assertTrue(r.checks["same design"] and r.checks["same seed"] and r.checks["same pool"])
        self.assertEqual((r.checks["idle status"], r.checks["during status"]), ("done", "stopped"))
        self.assertEqual(r.unpaired["ff"], {"idle only": 2, "during only": 1})    # F6, and F4 (its during is late)
        self.assertEqual(r.unpaired["ess"], {"idle only": 1, "during only": 0})

    def test_modules(self):
        r = self.rep()
        mods = {m["module"]: m for m in r.modules}
        self.assertEqual((mods[A]["a"], mods[A]["b"], mods[A]["c"]), (1, 0, 2))
        self.assertEqual((mods[B]["b"], mods[B]["d"]), (1, 0))
        self.assertTrue(all("p_holm" in m for m in r.modules))
        r2 = self.rep(min_discordant=3)
        self.assertTrue(all("p_holm" not in m for m in r2.modules))

    def test_cli(self):
        out_md, out_js = Path(self.tmp.name) / "r.md", Path(self.tmp.name) / "r.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = P.main([str(self.idle), str(self.during), "--min-discordant", "1", "--out", str(out_md),
                           "--json", str(out_js)])
        self.assertEqual(code, 0)
        text = buf.getvalue()
        self.assertIn("## Per class", text)
        self.assertIn("health check, not results", text)          # the during folder is not done
        self.assertIn(f"`{A}`", text)                              # a tested module is listed
        self.assertEqual(out_md.read_text(encoding="utf-8"), text)
        js = json.loads(out_js.read_text(encoding="utf-8"))
        self.assertEqual(js["classes"]["ff"]["strict"]["c"], 2)

    def test_same_folder_for_timing_both(self):
        both = write_folder(Path(self.tmp.name) / "b", "2026-11-22_0200_both", IDLE[:4] + DURING[:4])
        rows, man = P.load_folder(both)
        r = P.compare(rows, rows, man, man)
        s = r.classes["ff"]["strict"]
        self.assertEqual((s["a"], s["b"], s["c"], s["d"]), (1, 1, 1, 0))      # F4's during row is late


if __name__ == "__main__":
    unittest.main()
