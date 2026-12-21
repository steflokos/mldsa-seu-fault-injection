"""Paired idle / during comparison of the twin campaigns (thesis, methodology: "Paired Comparison of the Two Timings").

Reads only the results and the manifest of an idle and a during campaign folder; writes nothing unless --out or --json
is given, and touches neither the board nor the SK-RAFT server, so it can run while a campaign is running (its rows
are then a health check, not results).

A pair is one target bit, keyed (class, frame address, word, bit), with a valid outcome in both folders: the last
attempt of the target, INFRA left out. Plan ids are not used: each campaign numbers its targets in its own order. The
same folder may be given twice for a campaign with timing "both".

Per class, for the strict and the lenient failure definition (stats._lenient_k: an SDC whose only effect is a different
signature that still verifies is not a failure):
  - the 2 x 2 table: a both fail, b idle only, c during only, d neither;
  - f_idle = (a + b) / n, f_during = (a + c) / n and their difference with Newcombe's interval for paired proportions
    (method 10: Wilson score limits combined with the phi coefficient; Newcombe 1998);
  - McNemar's test (McNemar 1947), mid-p version (Fagerland, Lydersen, Laake 2013), and the asymptotic p for
    comparison; the ratio c / b.
The same per failure kind (SDC, DUE_HANG, DUE_CRASH, LATENT, and false accepts), and per module of the flip-flops (from
their net names): exploratory, with Holm-adjusted p (Holm 1979) over the modules with enough discordant pairs.

The thesis reports only the mid-p McNemar test of the table above. Newcombe's interval, the asymptotic p, the ratio
c / b and the Holm adjustment are computed for exploration and cross-checks and are not reported there.

    python -m mldsafi.paired <idle folder> <during folder> [--depth 2] [--min-discordant 10] [--out f.md] [--json f.json]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from .classify import FAILURES, in_rates
from .sampling import t_value
from .stats import confidence_of, wilson

KINDS = ("SDC", "DUE_HANG", "DUE_CRASH", "LATENT")
Key = tuple[str, str, int, int]


# -- statistics --------------------------------------------------------------------------------------------------------
def _log_binom_pmf(i: int, m: int) -> float:
    return math.lgamma(m + 1) - math.lgamma(i + 1) - math.lgamma(m - i + 1) - m * math.log(2.0)


def mcnemar_midp(b: int, c: int) -> float:
    """Two-sided mid-p McNemar test: 2 x (P(X <= k) - P(X = k) / 2), X ~ Bin(b + c, 1/2), k = min(b, c); at most 1."""
    m = b + c
    if m == 0:
        return 1.0
    k = min(b, c)
    logs = [_log_binom_pmf(i, m) for i in range(k + 1)]
    top = max(logs)
    cdf = math.exp(top) * sum(math.exp(x - top) for x in logs)
    return min(1.0, 2.0 * (cdf - 0.5 * math.exp(logs[-1])))


def mcnemar_asymptotic(b: int, c: int) -> float:
    """McNemar's chi-square test without continuity correction, 1 degree of freedom."""
    if b + c == 0:
        return 1.0
    chi2 = (b - c) ** 2 / (b + c)
    return math.erfc(math.sqrt(chi2 / 2.0))


def newcombe_paired(a: int, b: int, c: int, d: int, z: float = 1.96) -> tuple[float, float]:
    """Interval for f_during - f_idle = (c - b) / n, Newcombe (1998) method 10: Wilson limits of both marginal
    proportions, combined with the phi coefficient of the table (0 when a margin is empty)."""
    n = a + b + c + d
    if n == 0:
        return -1.0, 1.0
    p1, p2 = (a + c) / n, (a + b) / n            # during, idle
    l1, u1 = wilson(a + c, n, z)
    l2, u2 = wilson(a + b, n, z)
    den = (a + b) * (c + d) * (a + c) * (b + d)
    phi = (a * d - b * c) / math.sqrt(den) if den > 0 else 0.0
    d1, e1, d2, e2 = p1 - l1, u1 - p1, p2 - l2, u2 - p2
    delta = math.sqrt(max(0.0, d1 * d1 - 2 * phi * d1 * e2 + e2 * e2))
    eps = math.sqrt(max(0.0, e1 * e1 - 2 * phi * e1 * d2 + d2 * d2))
    theta = p1 - p2
    return max(-1.0, theta - delta), min(1.0, theta + eps)


def holm(pvalues: list[float]) -> list[float]:
    """Holm's step-down adjustment (Holm 1979), returned in the input order."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    out = [1.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        out[i] = running
    return out


@dataclass
class Table:
    a: int = 0
    b: int = 0
    c: int = 0
    d: int = 0

    @property
    def n(self) -> int:
        return self.a + self.b + self.c + self.d

    def add(self, idle: bool, during: bool) -> None:
        if idle and during:
            self.a += 1
        elif idle:
            self.b += 1
        elif during:
            self.c += 1
        else:
            self.d += 1

    def result(self, z: float) -> dict:
        n = self.n
        lo, hi = newcombe_paired(self.a, self.b, self.c, self.d, z)
        return {
            **asdict(self), "n": n,
            "f_idle": (self.a + self.b) / n if n else None,
            "f_during": (self.a + self.c) / n if n else None,
            "diff": (self.c - self.b) / n if n else None, "diff_ci": [lo, hi],
            "c_over_b": (self.c / self.b) if self.b else (math.inf if self.c else None),
            "p_midp": mcnemar_midp(self.b, self.c), "p_asymptotic": mcnemar_asymptotic(self.b, self.c),
        }


# -- reading the folders -----------------------------------------------------------------------------------------------
def _find(folder: Path, suffix: str) -> Optional[Path]:
    hits = sorted(p for p in folder.glob(f"*{suffix}") if p.is_file())
    return hits[0] if hits else None


def load_folder(folder: Path) -> tuple[list[dict], dict]:
    """The result rows (file order) and the manifest of a campaign folder (new <stem>_ names or the pilots' plain ones)."""
    folder = Path(folder)
    res = _find(folder, "_results.csv") or (folder / "results.csv")
    if not res.exists():
        raise FileNotFoundError(f"no results file in {folder}")
    with open(res, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    man_p = _find(folder, "_manifest.json") or (folder / "manifest.json")
    manifest = json.loads(man_p.read_text(encoding="utf-8")) if man_p.exists() else {}
    st_p = _find(folder, "_state.json") or (folder / "state.json")
    if st_p.exists():                       # the state file holds the current status (new, running, stopped, done)
        try:
            manifest = {**manifest, "status": json.loads(st_p.read_text(encoding="utf-8")).get("status",
                                                                                              manifest.get("status"))}
        except ValueError:
            pass
    return rows, manifest


def bit_key(r: dict) -> Key:
    return r["cls"], r["far"].lower(), int(r["word"]), int(r["bit"])


def valid_by_bit(rows: Iterable[dict], timing: str) -> dict[Key, dict]:
    """The last attempt of every target at this timing, INFRA, multi-bit (classify.in_rates) and "during-late" left out.
    A during-late row is a fault
    whose stop came after the burst had ended, so it was injected like an idle fault: it belongs to neither timing
    (the host's summary reports it apart, and the top-up replaces it). Until 2026-11-22 it counted as during."""
    last: dict[str, dict] = {}
    for r in rows:
        if r.get("timing", "").replace("-late", "") == timing:
            last[r["id"]] = r
    out: dict[Key, dict] = {}
    for r in last.values():
        if in_rates(r) and not r.get("timing", "").endswith("-late"):
            out[bit_key(r)] = r
    return out


# -- events ------------------------------------------------------------------------------------------------------------
def failure(lenient: bool) -> Callable[[dict], bool]:
    def f(r: dict) -> bool:
        if r["outcome"] not in FAILURES:
            return False
        if lenient and r["outcome"] == "SDC" and r.get("sig_verifies") == "1" and r.get("kinds") == "SIG_WRONG":
            return False
        return True
    return f


def outcome_is(kind: str) -> Callable[[dict], bool]:
    return lambda r: r["outcome"] == kind


def false_accept(r: dict) -> bool:
    return "VER_FALSE_ACCEPT" in (r.get("kinds") or "")


def module_of(net: str, depth: int) -> str:
    """The module path of a flip-flop's net below the accelerator's top (U0), at most `depth` levels."""
    tail = net.split("/U0/", 1)[-1]
    parts = tail.split("/")[:-1]                # the last part is the register itself
    return "/".join(parts[:depth]) if parts else "(top-level registers)"


# -- the comparison ----------------------------------------------------------------------------------------------------
@dataclass
class Report:
    idle: str
    during: str
    z: float
    checks: dict = field(default_factory=dict)
    classes: dict = field(default_factory=dict)
    kinds: dict = field(default_factory=dict)
    modules: list = field(default_factory=list)
    unpaired: dict = field(default_factory=dict)


def compare(idle_rows: list[dict], during_rows: list[dict], idle_man: dict, during_man: dict,
            depth: int = 2, min_discordant: int = 10, idle_name: str = "idle", during_name: str = "during") -> Report:
    conf = confidence_of(idle_man or during_man)
    z = t_value(conf)
    rep = Report(idle_name, during_name, z)
    iv, dv = valid_by_bit(idle_rows, "idle"), valid_by_bit(during_rows, "during")
    keys = sorted(set(iv) & set(dv))

    def same(k: str) -> Optional[bool]:
        x, y = idle_man.get(k), during_man.get(k)
        return None if x is None or y is None else x == y

    pool = lambda m: ((m.get("config") or {}).get("workload") or {})  # noqa: E731
    rep.checks = {
        "same design": same("design_id"), "same seed": same("seed"),
        # the reset before every fault (DESIGN.md, D11): both campaigns must have run with the same rule
        "same reset rule": (bool(((idle_man.get("config") or {}).get("recovery") or {}).get("reset_before_fault"))
                            == bool(((during_man.get("config") or {}).get("recovery") or {}).get("reset_before_fault"))
                            if idle_man and during_man else None),
        "same pool": (pool(idle_man).get("pool"), pool(idle_man).get("pool_seed"))
                     == (pool(during_man).get("pool"), pool(during_man).get("pool_seed")) if idle_man and during_man else None,
        "idle status": idle_man.get("status"), "during status": during_man.get("status"),
        "pairs whose inputs differ": sum(1 for k in keys if iv[k].get("inputs", "") != dv[k].get("inputs", "")),
        "confidence": conf,
    }
    for cls in sorted({k[0] for k in keys}):
        ck = [k for k in keys if k[0] == cls]
        rep.classes[cls] = {}
        for name, ev in (("strict", failure(False)), ("lenient", failure(True))):
            t = Table()
            for k in ck:
                t.add(ev(iv[k]), ev(dv[k]))
            rep.classes[cls][name] = t.result(z)
        rep.kinds[cls] = {}
        for name, ev in [(k, outcome_is(k)) for k in KINDS] + [("VER_FALSE_ACCEPT", false_accept)]:
            t = Table()
            for k in ck:
                t.add(ev(iv[k]), ev(dv[k]))
            rep.kinds[cls][name] = t.result(z)
    ev = failure(False)
    by_mod: dict[str, Table] = defaultdict(Table)
    for k in keys:
        if k[0] == "ff":
            by_mod[module_of(iv[k].get("info", ""), depth)].add(ev(iv[k]), ev(dv[k]))
    mods = [{"module": m, **t.result(z)} for m, t in by_mod.items()]
    tested = [x for x in mods if x["b"] + x["c"] >= min_discordant]
    for x, p in zip(tested, holm([x["p_midp"] for x in tested])):
        x["p_holm"] = p
    rep.modules = sorted(mods, key=lambda x: (x.get("p_holm", 2.0), -(x["b"] + x["c"])))
    cnt_i, cnt_d = Counter(k[0] for k in set(iv) - set(dv)), Counter(k[0] for k in set(dv) - set(iv))
    rep.unpaired = {cls: {"idle only": cnt_i.get(cls, 0), "during only": cnt_d.get(cls, 0)}
                    for cls in sorted(set(cnt_i) | set(cnt_d) | {k[0] for k in keys})}
    return rep


# -- output ------------------------------------------------------------------------------------------------------------
def _f(x: Optional[float], nd: int = 4) -> str:
    return "-" if x is None else f"{x:.{nd}f}"


def _p(x: float) -> str:
    return f"{x:.2e}" if x < 1e-3 else f"{x:.4f}"


def _ratio(x) -> str:
    return "-" if x is None else ("inf" if x == math.inf else f"{x:.2f}")


def to_markdown(rep: Report) -> str:
    pct = f"{100 * rep.checks.get('confidence', 0.95):g} %"
    out = [f"# Paired idle / during comparison\n", f"- idle: `{rep.idle}` ({rep.checks.get('idle status')})",
           f"- during: `{rep.during}` ({rep.checks.get('during status')})"]
    for k in ("same design", "same seed", "same pool", "same reset rule", "pairs whose inputs differ"):
        out.append(f"- {k}: {rep.checks.get(k)}")
    if rep.checks.get("idle status") != "done" or rep.checks.get("during status") != "done":
        out.append("- **a folder is not complete: these numbers are a health check, not results**")
    out.append(f"\n## Per class\n")
    out.append(f"| class | failure | pairs | a both | b idle only | c during only | d neither | f idle | f during | "
               f"f during - f idle ({pct} CI) | c/b | McNemar mid-p | asymptotic p |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for cls, defs in rep.classes.items():
        for name, r in defs.items():
            out.append(f"| {cls} | {name} | {r['n']:,} | {r['a']:,} | {r['b']:,} | {r['c']:,} | {r['d']:,} | "
                       f"{_f(r['f_idle'])} | {_f(r['f_during'])} | {_f(r['diff'])} ({_f(r['diff_ci'][0])} to "
                       f"{_f(r['diff_ci'][1])}) | {_ratio(r['c_over_b'])} | {_p(r['p_midp'])} | {_p(r['p_asymptotic'])} |")
    out.append(f"\n## Per failure kind (an outcome of that kind at each timing)\n")
    out.append("| class | kind | b idle only | c during only | f idle | f during | difference (CI) | mid-p |")
    out.append("|---|---|---|---|---|---|---|---|")
    for cls, ks in rep.kinds.items():
        for name, r in ks.items():
            if r["a"] + r["b"] + r["c"] == 0:
                continue
            out.append(f"| {cls} | {name} | {r['b']:,} | {r['c']:,} | {_f(r['f_idle'])} | {_f(r['f_during'])} | "
                       f"{_f(r['diff'])} ({_f(r['diff_ci'][0])} to {_f(r['diff_ci'][1])}) | {_p(r['p_midp'])} |")
    if rep.modules:
        out.append(f"\n## Flip-flops per module (exploratory; Holm over the modules with enough discordant pairs)\n")
        out.append("| module | pairs | a | b | c | d | f idle | f during | difference (CI) | mid-p | Holm p |")
        out.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for r in (m for m in rep.modules if "p_holm" in m):
            out.append(f"| `{r['module']}` | {r['n']:,} | {r['a']:,} | {r['b']:,} | {r['c']:,} | {r['d']:,} | "
                       f"{_f(r['f_idle'])} | {_f(r['f_during'])} | {_f(r['diff'])} ({_f(r['diff_ci'][0])} to "
                       f"{_f(r['diff_ci'][1])}) | {_p(r['p_midp'])} | {_p(r['p_holm'])} |")
        rest = [m for m in rep.modules if "p_holm" not in m]
        if rest:
            out.append(f"\n{len(rest)} more modules have too few discordant pairs to test ({sum(m['n'] for m in rest):,} "
                       f"pairs); they are in the JSON output.")
    out.append(f"\n## Without a partner (valid at one timing only)\n")
    out.append("| class | idle only | during only |")
    out.append("|---|---|---|")
    for cls, u in rep.unpaired.items():
        out.append(f"| {cls} | {u['idle only']:,} | {u['during only']:,} |")
    return "\n".join(out) + "\n"


def _jsonable(x):
    if isinstance(x, float) and math.isinf(x):
        return "inf"
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_jsonable(v) for v in x]
    return x


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mldsafi.paired", description=__doc__.split("\n\n")[0])
    ap.add_argument("idle", help="results folder of the idle campaign")
    ap.add_argument("during", help="results folder of the during campaign (the same folder for timing 'both')")
    ap.add_argument("--depth", type=int, default=2, help="module levels below the accelerator's top (default 2)")
    ap.add_argument("--min-discordant", type=int, default=10, help="test a module only with b + c at least this")
    ap.add_argument("--out", help="also write the report (Markdown) to this file")
    ap.add_argument("--json", help="also write the numbers (JSON) to this file")
    a = ap.parse_args(argv)
    ir, im = load_folder(Path(a.idle))
    dr, dm = (ir, im) if Path(a.during).resolve() == Path(a.idle).resolve() else load_folder(Path(a.during))
    rep = compare(ir, dr, im, dm, a.depth, a.min_discordant, str(a.idle), str(a.during))
    text = to_markdown(rep)
    sys.stdout.write(text)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    if a.json:
        Path(a.json).write_text(json.dumps(_jsonable(asdict(rep)), indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
