"""Host 3.5.2: the state file and the manifest are replaced again while Windows says the file is in use (another process,
such as the virus scanner, holds it open for a moment: PermissionError, WinError 5). during_all of 2026-12-03 crashed on
it once at 04:21 (state.replace_file)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mldsafi import state as S
from mldsafi.campaign import Store
from mldsafi.state import CampaignState

REAL_REPLACE = S.os.replace


def held(times: int):
    """An os.replace that says 'Access is denied' the first `times` calls (the file held by another process)."""
    calls = []

    def replace(a, b):
        calls.append((a, b))
        if len(calls) <= times:
            raise PermissionError(13, "Access is denied")
        REAL_REPLACE(a, b)
    return replace, calls


class TestReplaceFile(unittest.TestCase):
    def test_tried_again(self):
        with tempfile.TemporaryDirectory() as d:
            tmp, dst = Path(d) / "a.json.tmp", Path(d) / "a.json"
            tmp.write_text("new")
            dst.write_text("old")
            fake, calls = held(2)
            with mock.patch.object(S.os, "replace", fake), mock.patch.object(S.time, "sleep") as sl:
                self.assertEqual(S.replace_file(tmp, dst), 2)
            self.assertEqual(dst.read_text(), "new")
            self.assertFalse(tmp.exists())
            self.assertEqual(len(calls), 3)
            self.assertEqual([c.args[0] for c in sl.call_args_list], [0.05, 0.1])

    def test_gives_up_after_about_10_s(self):
        self.assertAlmostEqual(sum(S.REPLACE_WAITS), 9.85)
        with tempfile.TemporaryDirectory() as d:
            tmp, dst = Path(d) / "a.json.tmp", Path(d) / "a.json"
            tmp.write_text("new")
            fake, calls = held(99)
            with mock.patch.object(S.os, "replace", fake), mock.patch.object(S.time, "sleep"), \
                    self.assertRaises(PermissionError):
                S.replace_file(tmp, dst)
            self.assertEqual(len(calls), len(S.REPLACE_WAITS) + 1)

    def test_state_and_manifest_survive_a_held_file(self):
        with tempfile.TemporaryDirectory() as d:
            st = CampaignState.__new__(CampaignState)
            st.path, st.d = Path(d) / "c_state.json", {"rows": 7}
            store = Store(Path(d) / "c", "c")
            for write, path, want in ((st.save, st.path, {"rows": 7}),
                                      (lambda: store.write_manifest({"stem": "c"}), store.manifest_p, {"stem": "c"})):
                fake, calls = held(3)
                with mock.patch.object(S.os, "replace", fake), mock.patch.object(S.time, "sleep"):
                    write()
                self.assertEqual(len(calls), 4)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), want)


if __name__ == "__main__":
    unittest.main()
