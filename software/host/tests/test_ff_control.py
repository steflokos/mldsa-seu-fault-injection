"""campaign.injection = "double_flip" (host 3.3.0): the in-burst flip-flop control on the simulated board."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from mldsafi.campaign import Runner, Store, plan_campaign

import tests.test_host as TH   # the module, not its TestCase classes: those would run again here


class TestControlRun(unittest.TestCase):
    def run_ff(self, timing: str, injection: str, effect: str = "transient"):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            sets = [f'campaign.injection="{injection}"', "recovery.reset_before_fault=true"]
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, d, timing=timing, extra_sets=sets)
            rig.prepare()
            store = Store(d / "camp")
            ts = plan_campaign(rig, store, {"ff": 2}, 42, "by-class", d / "cache")
            fw.effects = {ts[0].key(): effect, ts[1].key(): "none"}
            calls: dict[tuple, int] = {}   # inject_at calls per bit (a reset clears the sim's flip-flop flips)
            orig = skr.inject_at

            def counted(far, word, bit, cls):
                calls[(far, word, bit)] = calls.get((far, word, bit), 0) + 1
                return orig(far, word, bit, cls)
            skr.inject_at = counted
            Runner(rig, store, timing, logs.append).run()
            rows = {int(r["id"]): r for r in store.results()}
            flips = {t.id: calls.get(t.key(), 0) for t in ts}
            return ts, rows, flips

    def test_single_flip_fails(self):
        ts, rows, flips = self.run_ff("idle", "flip")
        self.assertEqual(rows[ts[0].id]["outcome"], "SDC")
        self.assertEqual(rows[ts[0].id]["injection"], "flip")
        self.assertEqual(flips[ts[0].id], 1)                # a flip-flop gets no repair: the next reset clears it

    def test_double_flip_leaves_no_fault(self):
        for timing in ("idle", "during"):
            for effect in ("transient", "sign", "hang"):
                with self.subTest(timing=timing, effect=effect):
                    ts, rows, flips = self.run_ff(timing, "double_flip", effect)
                    r = rows[ts[0].id]
                    self.assertEqual(r["outcome"], "MASKED", r)
                    self.assertEqual(r["injection"], "double_flip")
                    self.assertEqual(r["obs"], "")            # no observer on a double flip
                    self.assertEqual(flips[ts[0].id], 2)      # inject_at twice, nothing else touched the bit
                    self.assertTrue(r["timing"].startswith(timing))

    def test_same_bits_as_during_all(self):
        """The ff stream is prefix-stable: an ff-only plan draws the same bits as the ff part of a plan with more classes,
        which is what pairs the control with during_all bit for bit."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cfg, fw, skr, rig, logs = TH.TestCampaign.make(self, d, timing="during")
            rig.prepare()
            only = plan_campaign(rig, Store(d / "a"), {"ff": 2}, 42, "by-class", d / "cache")
            mixed = plan_campaign(rig, Store(d / "b"), {"ess": 3, "ff": 3, "lutram": 1}, 42, "by-class", d / "cache")
            ff_mixed = [t for t in mixed if t.cls == "ff"]
            key = lambda t: t.pos   # noqa: E731
            self.assertEqual([t.key() for t in sorted(only, key=key)],
                             [t.key() for t in sorted(ff_mixed, key=key)][:2])


if __name__ == "__main__":
    unittest.main()
