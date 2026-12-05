"""The resume checkpoint of a campaign folder: <stem>_state.json (README.md, "Resume").

results.csv stays the source of truth (one row per attempt, appended and fsynced). The state file holds what results.csv
cannot: the sessions, the reprograms over every session, the passed qualification tests (with the design they passed
on), the audits, the top-up rounds and the fault in flight. The counts it shows are recomputed from results.csv at every
load, so a missing or stale state file is never wrong about what has been injected.

The fault in flight: begin() marks it before the freeze and record() clears it after its row is appended. If a session
ends between the two (power, Ctrl-C at the wrong moment, a crash of the host), the next session finds `inflight` without
a row: the Runner writes an INFRA row for that attempt ("interrupted") and runs the target again.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from .classify import FAILURES, multi_bit

LEFT_OUT = ("INFRA", "MULTI_BIT")   # not valid: no fault for sure, or not a single-bit upset (classify.in_rates)


def _key(r: dict) -> tuple[str, str, str]:
    return r["cls"], r["timing"], "MULTI_BIT" if multi_bit(r) else r["outcome"]


KEPT = ("status", "stop_reason", "sessions", "programs_used", "topup_rounds", "audits", "last_clean_audit",
        "faults_since_audit", "qualified", "inflight")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# Host 3.5.2: Windows refuses to replace a file that another process holds open for a moment (the virus scanner, the
# search indexer: PermissionError, WinError 5). during_all of 2026-12-03 crashed on it once (04:21, the state file,
# rewritten after every fault); the sequence resumed it. Try again for about 10 s before giving up.
REPLACE_WAITS = (0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 2.0, 2.0, 2.0)


def replace_file(tmp: Path, dst: Path, waits=REPLACE_WAITS) -> int:
    """os.replace(tmp, dst), tried again while Windows says the file is in use; returns the number of retries."""
    for i, w in enumerate(waits):
        try:
            os.replace(tmp, dst)
            return i
        except PermissionError:
            time.sleep(w)
    os.replace(tmp, dst)
    return len(waits)


class CampaignState:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.d: dict = {"status": "new", "stop_reason": "", "sessions": [], "programs_used": 0, "topup_rounds": 0,
                        "audits": [], "last_clean_audit": None, "faults_since_audit": 0, "qualified": {},
                        "inflight": None, "rows": 0, "counts": {}, "infra_only": {}}
        self._last: dict[int, tuple[str, str, str]] = {}   # id -> (cls, timing, outcome) of its last row
        self._tries: dict[int, int] = {}

    # -- load / rebuild ------------------------------------------------------------------------------------------------
    @classmethod
    def load_or_rebuild(cls, store, fingerprint: str = "") -> "CampaignState":
        st = cls(store.state_p)
        if st.path.exists():
            try:
                old = json.loads(st.path.read_text(encoding="utf-8"))
                for k in KEPT:
                    if k in old:
                        st.d[k] = old[k]
            except (OSError, ValueError):
                pass  # rebuilt below; the kept fields start empty
        st.derive(store.results())
        if not st.d["qualified"]:
            st.qualified_from_files(store.dir, fingerprint)
        return st

    def derive(self, rows: list[dict]) -> None:
        self._last, self._tries = {}, {}
        for r in rows:
            i = int(r["id"])
            self._last[i] = _key(r)
            self._tries[i] = self._tries.get(i, 0) + 1
        self.d["rows"] = len(rows)
        self._recount()

    def _recount(self) -> None:
        counts: dict[str, dict] = {}
        infra = {}
        for i, (c, tm, o) in self._last.items():
            k = f"{c}|{tm}"
            e = counts.setdefault(k, {"done": 0, "valid": 0, "failures": 0})
            e["done"] += 1
            if o not in LEFT_OUT:
                e["valid"] += 1
                e["failures"] += o in FAILURES
            elif o == "INFRA":
                infra[str(i)] = self._tries[i]
        self.d["counts"] = dict(sorted(counts.items()))
        self.d["infra_only"] = infra

    def qualified_from_files(self, folder: Path, fingerprint: str) -> None:
        """Rebuild the passed tests from the qualify_*.json files of the folder (a folder holds one design)."""
        for p in sorted(Path(folder).glob("qualify_*.json")):
            try:
                res = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for name, r in res.items():
                if isinstance(r, dict) and "pass" in r:
                    self.d["qualified"][name] = {"pass": bool(r["pass"]), "date": p.stem[9:], "fingerprint": fingerprint}

    # -- the per-fault bookkeeping ---------------------------------------------------------------------------------------
    def begin(self, tid: int, attempt: int) -> None:
        self.d["inflight"] = {"id": tid, "attempt": attempt, "ts": _now()}
        self.save()

    def record(self, row: dict) -> None:
        """One appended row: the counts change by this row only (a flip-flop census has ~200,000 targets, so a full
        recount per fault would cost hours); load_or_rebuild() recomputes everything from results.csv anyway."""
        i = int(row["id"])
        prev = self._last.get(i)
        new = _key(row)
        self._last[i] = new
        self._tries[i] = self._tries.get(i, 0) + 1
        counts = self.d["counts"]
        if prev is not None:
            e = counts[f"{prev[0]}|{prev[1]}"]
            e["done"] -= 1
            if prev[2] not in LEFT_OUT:
                e["valid"] -= 1
                e["failures"] -= prev[2] in FAILURES
        e = counts.setdefault(f"{new[0]}|{new[1]}", {"done": 0, "valid": 0, "failures": 0})
        e["done"] += 1
        if new[2] != "INFRA":
            if new[2] != "MULTI_BIT":
                e["valid"] += 1
                e["failures"] += new[2] in FAILURES
            self.d["infra_only"].pop(str(i), None)
        else:
            self.d["infra_only"][str(i)] = self._tries[i]
        self.d["rows"] += 1
        self.d["inflight"] = None
        self.save()

    def end_fault(self) -> None:
        self.d["faults_since_audit"] += 1

    @property
    def inflight(self) -> Optional[dict]:
        return self.d.get("inflight")

    def tries(self, tid: int) -> int:
        return self._tries.get(tid, 0)

    # -- sessions, budget, qualification, audits -------------------------------------------------------------------------
    def session_start(self, info: dict) -> None:
        self.d["sessions"].append({"start": _now(), "end": "", "faults": 0, "programs": 0, **info})
        self.d["status"] = "running"
        self.save()

    def session_end(self, faults: int, reason: str, done: bool) -> None:
        if self.d["sessions"]:
            s = self.d["sessions"][-1]
            s["end"], s["faults"], s["stop"] = _now(), s.get("faults", 0) + faults, reason
        self.d["status"] = "done" if done else "stopped"
        self.d["stop_reason"] = reason
        self.save()

    def set_status(self, status: str, reason: str = "") -> None:
        self.d["status"], self.d["stop_reason"] = status, reason
        self.save()

    def use_program(self) -> None:
        self.d["programs_used"] += 1
        if self.d["sessions"]:
            self.d["sessions"][-1]["programs"] = self.d["sessions"][-1].get("programs", 0) + 1
        self.save()

    def qualify(self, name: str, result: dict, fingerprint: str, server: str = "") -> None:
        self.d["qualified"][name] = {"pass": bool(result.get("pass")), "date": _now(), "fingerprint": fingerprint,
                                     "server": server}
        self.save()

    def passed(self, name: str, fingerprint: str = "") -> bool:
        q = self.d["qualified"].get(name)
        return bool(q and q.get("pass") and (not fingerprint or not q.get("fingerprint")
                                              or q["fingerprint"] == fingerprint))

    def audit(self, entry: dict, clean: bool, last_id: Optional[int]) -> None:
        entry = {"ts": _now(), "after_rows": self.d["rows"], **entry}
        self.d["audits"].append(entry)
        if clean:
            self.d["last_clean_audit"] = {"rows": self.d["rows"], "id": last_id, "ts": entry["ts"]}
        self.d["faults_since_audit"] = 0
        self.save()

    # -- file ----------------------------------------------------------------------------------------------------------
    def save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.d, indent=1, default=str), encoding="utf-8")
        replace_file(tmp, self.path)

    def summary_lines(self) -> list[str]:
        d = self.d
        out = [f"status {d['status']}" + (f" ({d['stop_reason']})" if d["stop_reason"] else ""),
               f"rows {d['rows']}, sessions {len(d['sessions'])}, reprograms {d['programs_used']}, "
               f"top-up rounds {d['topup_rounds']}"]
        la = d["last_clean_audit"]
        bad = [a for a in d["audits"] if not a.get("clean", True)]
        out.append(f"audits {len(d['audits'])} ({len(bad)} with a leftover flip); last clean "
                   + (f"after row {la['rows']} at {la['ts']}" if la else "-"))
        q = ", ".join(f"{k} {'pass' if v['pass'] else 'FAIL'}" for k, v in sorted(d["qualified"].items()))
        out.append(f"qualified: {q or '-'}")
        if d["inflight"]:
            out.append(f"in flight: id {d['inflight']['id']} attempt {d['inflight']['attempt']} since {d['inflight']['ts']}")
        return out
