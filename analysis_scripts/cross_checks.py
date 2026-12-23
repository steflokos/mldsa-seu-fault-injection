"""Further numbers of the thesis results, from the campaign data only: no board, no new campaign.

Reads the seed-42 idle / during results (the rows of the rates, as vulnerability_factors.py selects them), their plans, the
pool (pool_42_64x64.json, golden cycles of the FI build) and the FI build's instrumentation list. Writes
out/cross_checks.json and out/cross_checks.md.

  1. where the essential-bit failures sit: the first failing operation (signing or verification hardware), the column
     type of the frame (from the frames per column of the sampled addresses) and the clock-region row;
  2. host stop requests and estimated activity shares across assumed delays (Section 3.3.5);
  3. the duty-cycle sensitivity: the bursts keep the accelerator busy a share beta of the time, so the during VF is a
     mix of busy and gap instants; f_busy = (f_during - (1 - beta) f_idle) / beta and its effect on the d = 1 rate;
  4. which checks of Verify_internal can reject the tampered signature of each vector (N operation);
  5. whether the two campaigns ran the same bits in related orders;
  6. reconciliations: the instrumentation flip-flops inside the region, the McNemar p of the block-RAM FIFOs.

Run:  cd analysis_scripts;  ..\\software\\host\\.venv\\Scripts\\python.exe -I cross_checks.py
"""
from __future__ import annotations

import csv
import json
import math
import statistics as st
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
TH = HERE.parent
HOST = TH / "software" / "host"
sys.path.insert(0, str(HOST))
from mldsafi.classify import in_rates  # noqa: E402
from mldsafi.paired import holm, mcnemar_midp, module_of  # noqa: E402
from mldsafi.stats import last_rows, wilson  # noqa: E402

RES = TH / "data"
IDLE, DUR = "campaign_idle", "campaign_during"
POOL = HOST / "pools" / "pool_42_64x64.json"
GOLDEN = "fw3 Nov 15 2026 09:52:38|493f6d798d7a98c3"
INSTR = TH / "data" / "builds" / "fi" / "impl_1" / "instrumentation_ffs.tsv"
FAIL = ("SDC", "DUE_HANG", "DUE_CRASH", "LATENT")
OVH = 10_580            # firmware cycles per operation (out/vulnerability_factors.json: overhead_per_op_cycles 10,578)
CLK = 1e5               # cycles per ms (100 MHz)
KERNEL = {"grp_dataflow_fu_864": "sign", "grp_k_verify_1_fu_693": "verify"}
# failure_rates.py: populations and cross-sections
N_BITS = {"ess": 44_770_068, "ff": 163_153, "lutram": 1_658_880, "bram": 5_732_352}
SIG_CRAM, SIG_BRAM, PHI = 2.55e-15, 4.43e-15, 13.0

out: dict = {}
md: list[str] = []


def say(s: str = "") -> None:
    print(s)
    md.append(s)


def load(stem: str) -> tuple[list[dict], list[dict]]:
    rows = list(csv.DictReader(open(RES / stem / f"{stem}_results.csv", encoding="utf-8")))
    plan = list(csv.DictReader(open(RES / stem / f"{stem}_plan.csv", encoding="utf-8")))
    return rows, plan


def rate_rows(rows: list[dict]) -> list[dict]:
    """The rows of the rates (vulnerability_factors.per_class): last attempt, in_rates, not during-late. File order."""
    keep = {r["id"]: r for r in last_rows(rows) if in_rates(r) and not r["timing"].endswith("-late")}
    seen, outl = set(), []
    for r in rows:              # file order of the last attempts
        if r["id"] in keep and r["id"] not in seen and keep[r["id"]] is r:
            outl.append(r)
            seen.add(r["id"])
    return outl


def fails(r: dict) -> bool:
    return r["outcome"] in FAIL


def far_fields(far: int) -> tuple[int, int, int, int]:
    return (far >> 23) & 7, (far >> 17) & 63, (far >> 7) & 1023, far & 127


def grp(sub: list[dict], total_fail: int | None = None, total_n: int | None = None) -> dict:
    n, k = len(sub), sum(map(fails, sub))
    lo, hi = wilson(k, n) if n else (float("nan"), float("nan"))
    d = {"n": n, "k": k, "vf": k / n if n else None, "ci": [lo, hi]}
    if total_fail:
        d["share_of_failures"] = k / total_fail
    if total_n:
        d["share_of_sample"] = n / total_n
    return d


def pct(x: float | None, nd: int = 1) -> str:
    return "-" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{100 * x:.{nd}f}"


R_ALL, PLAN = {}, {}
for t, stem in (("idle", IDLE), ("during", DUR)):
    R_ALL[t], PLAN[t] = load(stem)
V = {t: rate_rows(R_ALL[t]) for t in R_ALL}
pool = json.loads(POOL.read_text(encoding="utf-8"))
G = pool["golden"][GOLDEN]

say("# Review additions (computed " + "from results/, the pool and the FI build's instrumentation list)")
say()
say(f"Rows of the rates: idle {len(V['idle']):,}, during {len(V['during']):,}.")

# ---------------------------------------------------------------------------------------------------------------------
# 1. essential bits: where the failures sit
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 1. Essential bits: where the failures sit\n")
# column type from the largest minor address seen in a column (over all sampled addresses of both campaigns, every row
# of clock regions): CLB columns have 12 frames (minor 0-11) and hold every sampled flip-flop and LUT-RAM site; the
# 58-frame columns sit between CLB columns (the CLB-INT-CLB tile pattern of UltraScale): interconnect; columns of at
# most 4 frames: block-RAM, DSP and clock columns (their interconnect is in the neighbouring INT column).
maxminor: dict[int, int] = defaultdict(int)
clb_by_site: set[int] = set()
for t in V:
    for r in R_ALL[t]:
        bt, row, col, mi = far_fields(int(r["far"], 16))
        if bt != 0:
            continue
        maxminor[col] = max(maxminor[col], mi)
        if r["cls"] in ("ff", "lutram") and r["site"].startswith("SLICE"):
            clb_by_site.add(col)


def coltype(col: int) -> str:
    m = maxminor[col]
    if m >= 12:
        return "interconnect (58 frames)"
    if m >= 4:
        return "CLB (12 frames)"
    return "narrow (<= 4 frames)"


ct_check = Counter(coltype(c) for c in clb_by_site)
say(f"Column types: {Counter(coltype(c) for c in maxminor)} columns; the columns of the sampled flip-flop and LUT-RAM "
    f"sites are {dict(ct_check)}.")
out["column_types"] = {"columns": dict(Counter(coltype(c) for c in maxminor)), "ff_lutram_site_columns": dict(ct_check),
                       "rule": "largest sampled minor >= 12: 58-frame column; 4-11: CLB; <= 3: narrow"}

ess_out: dict = {}
for t in ("idle", "during"):
    ess = [r for r in V[t] if r["cls"] == "ess"]
    kf = sum(map(fails, ess))
    d: dict = {"all": grp(ess)}
    # (a) the first failing operation of the burst: S = signing (or logic both kernels share: signing runs first),
    # V / N = verification hardware only
    ff_ = [r for r in ess if fails(r) and r.get("first_fail") not in ("", None)]
    op = Counter("SVN"[int(r["first_fail"]) % 3] for r in ff_)
    d["first_op"] = {"n_with_first_fail": len(ff_), "n_fail": kf, "S": op["S"], "V": op["V"], "N": op["N"],
                     "no_first_fail": kf - len(ff_),
                     "no_first_fail_outcomes": dict(Counter(r["outcome"] for r in ess
                                                            if fails(r) and r.get("first_fail") in ("", None)))}
    # (b) column type, (c) clock-region row
    by_ct, by_row = defaultdict(list), defaultdict(list)
    for r in ess:
        bt, row, col, mi = far_fields(int(r["far"], 16))
        by_ct[coltype(col)].append(r)
        by_row[row].append(r)
    d["column_type"] = {k: grp(v, kf, len(ess)) for k, v in sorted(by_ct.items())}
    d["clock_region_row"] = {str(k): grp(v, kf, len(ess)) for k, v in sorted(by_row.items())}
    # first failing op per column type
    d["column_type_first_op"] = {k: dict(Counter("SVN"[int(r["first_fail"]) % 3] for r in v
                                                 if fails(r) and r.get("first_fail") not in ("", None)))
                                 for k, v in sorted(by_ct.items())}
    ess_out[t] = d
    say(f"### {t}: {len(ess):,} essential-bit faults, {kf:,} failures (VF {pct(kf / len(ess), 2)} %)\n")
    say(f"First failing operation: S {op['S']:,} ({pct(op['S'] / len(ff_))} %), V {op['V']:,} "
        f"({pct(op['V'] / len(ff_))} %), N {op['N']:,} ({pct(op['N'] / len(ff_))} %) of {len(ff_):,} with a first "
        f"failure; {kf - len(ff_)} without one ({d['first_op']['no_first_fail_outcomes']}).\n")
    say("| column type | faults | share of sample | failures | VF (95% CI) | share of failures | first op S/V/N |")
    say("|---|---:|---:|---:|---|---:|---|")
    for k, g in d["column_type"].items():
        fo = d["column_type_first_op"][k]
        say(f"| {k} | {g['n']:,} | {pct(g['share_of_sample'])} % | {g['k']:,} | {pct(g['vf'])} ({pct(g['ci'][0])}-"
            f"{pct(g['ci'][1])}) % | {pct(g['share_of_failures'])} % | {fo.get('S', 0)}/{fo.get('V', 0)}/{fo.get('N', 0)} |")
    say("\n| clock-region row | faults | failures | VF (95% CI) | share of failures |")
    say("|---:|---:|---:|---|---:|")
    for k, g in d["clock_region_row"].items():
        say(f"| {k} | {g['n']:,} | {g['k']:,} | {pct(g['vf'])} ({pct(g['ci'][0])}-{pct(g['ci'][1])}) % | "
            f"{pct(g['share_of_failures'])} % |")
    say()
out["essential"] = ess_out

# flip-flops for comparison: kernel shares of the sample and of the failures
ffk = {}
for t in ("idle", "during"):
    s = [r for r in V[t] if r["cls"] == "ff"]
    kern = defaultdict(list)
    for r in s:
        kern[KERNEL.get(module_of(r["info"], 1), "other")].append(r)
    kf = sum(map(fails, s))
    ffk[t] = {k: grp(v, kf, len(s)) for k, v in sorted(kern.items())}
out["ff_kernels"] = ffk
say("Flip-flops by kernel (sample share / failure share): " + "; ".join(
    f"{t}: " + ", ".join(f"{k} {pct(g['share_of_sample'])}/{pct(g['share_of_failures'])} %" for k, g in ffk[t].items())
    for t in ffk))

# ---------------------------------------------------------------------------------------------------------------------
# 2. Host timestamps and estimated activity at the stop
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 2. Host timestamps and estimated activity at the stop\n")


def golden_timeline(inp: str) -> list[tuple[str, int]]:
    """Approximate each operation's firmware work by one interval before it."""
    k, ms = inp[1:].split(":")
    intervals = []
    for m in ms.split("."):
        e = G[f"{k}:{m}"]
        for op in ("sign", "verify", "neg"):
            intervals.extend([("firmware", OVH), (op, e[op + "_cycles"])])
    return intervals


def reconstruct_timing(rows: list[dict]) -> tuple[list[float], dict]:
    """Compare pooled time with one estimated stop per burst for each delay scenario."""
    # Rig.during_at describes the earlier latency estimate. d_ms already includes
    # the scheduler's lead adjustment. Add only the assumed communication delay.
    counts = {us: Counter() for us in range(600, 1501, 50)}
    cycles = Counter()
    fractions = []
    for r in rows:
        elapsed = 0
        ends, labels = [], []
        for activity, duration in golden_timeline(r["inputs"]):
            cycles[activity] += duration
            elapsed += duration
            ends.append(elapsed)
            labels.append(activity)
        # Half-open intervals. Keep estimates outside the burst in the denominator.
        labels.append("outside")
        request = round(float(r["d_ms"]) * CLK)
        fractions.append(request / elapsed)
        for us, freq in counts.items():
            stop = request + round(us * CLK / 1000)
            freq[labels[bisect_right(ends, stop)]] += 1

    total = sum(cycles.values())
    activities = ("sign", "firmware", "verify", "neg", "outside")
    return fractions, {
        "n": len(rows), "cycles_per_ms": CLK, "firmware_cycles_before_each_op": OVH,
        "reference_delay_us": 1000,
        "time_share": {a: cycles[a] / total for a in activities},
        "estimated_counts_by_delay_us": {str(us): {a: freq[a] for a in activities} for us, freq in counts.items()},
    }


dur = V["during"]
if not dur or any(not r.get("d_ms") or not r.get("inputs") for r in dur):
    raise ValueError("Timing reconstruction requires a timestamp and inputs for every valid during trial")
frac, timing = reconstruct_timing(dur)
out["burst_timing"] = timing
edges = [i / 10 for i in range(11)]
hist = [sum(edges[i] <= x < edges[i + 1] for x in frac) for i in range(10)]
hist[-1] += sum(x >= 1.0 for x in frac)
q = st.quantiles(frac, n=4)
out["stop_instants"] = {"n": len(frac), "deciles_of_burst": hist, "min": min(frac), "max": max(frac),
                        "quartiles": q, "share_first_half": sum(x < 0.5 for x in frac) / len(frac),
                        "share_first_quarter": sum(x < 0.25 for x in frac) / len(frac),
                        "note": "Host d_ms divided by the estimated burst duration, before adding any assumed delay."}
say(f"{len(frac):,} during trials. Host request time as a fraction of the golden burst: min {min(frac):.3f}, "
    f"quartiles {q[0]:.3f} / {q[1]:.3f} / {q[2]:.3f}, max {max(frac):.3f}; "
    f"{pct(out['stop_instants']['share_first_quarter'])} % in the first quarter, "
    f"{pct(out['stop_instants']['share_first_half'])} % in the first half.\n")
say("| decile of the burst | " + " | ".join(f"{i}0-{i + 1}0 %" for i in range(10)) + " |")
say("|---|" + "---:|" * 10)
say("| faults | " + " | ".join(f"{h:,}" for h in hist) + " |")

scenarios = timing["estimated_counts_by_delay_us"]
reference = scenarios[str(timing["reference_delay_us"])]
say(f"\nEstimated stops use host timestamps, golden cycles and {OVH:,} firmware cycles before each operation. "
    "Each scenario adds a fixed delay of 0.60 to 1.50 ms in 0.05 ms steps. The board did not record stop cycles. "
    "Time shares pool all cycles. Stop shares count each trial once, including estimates beyond the burst.\n")
say("| Activity | Time (%) | Stops at 1 ms | Share (%) | Share across delays (%) |")
say("|---|---:|---:|---:|---:|")
for activity, share in timing["time_share"].items():
    shares = [c[activity] / len(dur) for c in scenarios.values()]
    say(f"| {activity} | {pct(share, 2)} | {reference[activity]:,} | {pct(reference[activity]/len(dur), 2)} "
        f"| {pct(min(shares), 2)} to {pct(max(shares), 2)} |")

# ---------------------------------------------------------------------------------------------------------------------
# 3. busy-only sensitivity of the during VF
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 3. Duty cycle: the busy share of the bursts and a busy-only VF\n")
beta = 1 - timing["time_share"]["firmware"]
A = json.loads((HERE / "out" / "vulnerability_factors.json").read_text(encoding="utf-8"))
sens = {}
for c in ("ess", "ff", "lutram", "bram"):
    fi, fd = A["idle"]["classes"][c]["vf"], A["during"]["classes"][c]["vf"]
    fb = (fd - (1 - beta) * fi) / beta
    sens[c] = {"f_idle": fi, "f_during": fd, "f_busy": fb}
for g in ("fifo", "array", "forward", "inverse"):
    fi, fd = A["bram_tables"][g]["vf"], A["bram_tables_during"][g]["vf"]
    sens["bram_" + g] = {"f_idle": fi, "f_during": fd, "f_busy": (fd - (1 - beta) * fi) / beta}


def fit(bits: float, sigma: float) -> float:
    return bits * sigma * PHI * 1e9


bram_fit = {k: fit(N_BITS["bram"], SIG_BRAM) * sens["bram"][k] for k in ("f_idle", "f_during", "f_busy")}
state_fit = {k: sum(fit(N_BITS[c], SIG_CRAM) * sens[c][k] for c in ("ff", "lutram")) for k in ("f_idle", "f_during", "f_busy")}
out["duty"] = {"beta": beta, "beta_note": "busy cycles / (busy + 12 x 10,580) over the during faults' bursts (golden)",
               "vf": sens, "bram_fit_sea_level": bram_fit, "ff_lutram_fit_at_cram_sigma": state_fit}
say(f"Busy share of the bursts beta = {beta:.3f} (golden cycles of the during faults' vectors, 10,580 cycles of firmware "
    f"per operation).\n")
say("| class | VF idle | VF during | busy-only VF |")
say("|---|---:|---:|---:|")
for c, v in sens.items():
    say(f"| {c} | {pct(v['f_idle'], 2)} % | {pct(v['f_during'], 2)} % | {pct(v['f_busy'], 2)} % |")
say(f"\nBlock-RAM content at sea level: {bram_fit['f_idle']:.2f} FIT (idle), {bram_fit['f_during']:.2f} (during), "
    f"{bram_fit['f_busy']:.2f} (busy-only). Flip-flops + distributed RAM at the CRAM cross-section: "
    f"{state_fit['f_idle']:.3f} / {state_fit['f_during']:.3f} / {state_fit['f_busy']:.3f} FIT.")

# ---------------------------------------------------------------------------------------------------------------------
# 4. the tampered signatures (N): which checks of Verify_internal can reject them
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 4. The tampered signatures (N): which checks reject them\n")
GAMMA1, BETA_P, OMEGA, K = 1 << 17, 78, 80, 4      # ML-DSA-44: gamma1, beta = tau * eta, omega, k
C_T, Z_B = 32, 2304
H0 = C_T + Z_B


def hint_unpack(y: bytes, strict: bool):
    """FIPS 204 Alg. 21 HintBitUnpack. strict=False drops the three malformed-input checks (what a decoder without the
    check would compute): returns the hint as a tuple of index sets, or None (strict: malformed)."""
    h = [set() for _ in range(K)]
    index = 0
    for i in range(K):
        cnt = y[OMEGA + i]
        if strict and (cnt < index or cnt > OMEGA):
            return None
        first = index
        while index < cnt:
            if index >= len(y):
                return None
            if strict and index > first and y[index - 1] >= y[index]:
                return None
            h[i].add(y[index])
            index += 1
        if not strict:
            index = max(index, cnt)
    if strict:
        for i in range(index, OMEGA):
            if y[i] != 0:
                return None
    return tuple(frozenset(s) for s in h)


def classify_neg(v: dict) -> tuple[str, str]:
    """(where the flipped bit lies, which checks reject the tampered signature)."""
    sig = bytes.fromhex(v["sig"])
    b = (v["neg_mask"]).bit_length() - 1
    byte = v["neg_off"] + b // 8
    bit = b % 8
    if byte < C_T:
        return "c~", "c~ comparison only"
    if byte < H0:
        pos = (byte - C_T) * 8 + bit          # bit position in the z encoding (BitPack, little-endian bits)
        coef, fb = divmod(pos, 18)
        zb = sig[C_T:H0]
        val = 0
        start = coef * 18
        for j in range(18):
            q_ = start + j
            val |= ((zb[q_ // 8] >> (q_ % 8)) & 1) << j
        z_old = GAMMA1 - val
        z_new = GAMMA1 - (val ^ (1 << fb))
        bound = GAMMA1 - BETA_P
        assert abs(z_old) < bound
        return "z", ("norm check and c~ comparison" if abs(z_new) >= bound else "c~ comparison only")
    y_old = sig[H0:]
    y = bytearray(y_old)
    y[byte - H0] ^= 1 << bit
    j = byte - H0
    used = y_old[OMEGA + K - 1]                # the last cumulative count: index bytes in use
    where = ("hint count" if j >= OMEGA else "hint index (used)" if j < used else "hint index (padding)")
    h_old = hint_unpack(y_old, True)
    assert h_old is not None
    strict = hint_unpack(bytes(y), True)
    lenient = hint_unpack(bytes(y), False)
    if strict is None:
        return where, ("hint-encoding check only" if lenient == h_old else "hint-encoding check and c~ comparison")
    return where, "c~ comparison only" if strict != h_old else "none (same hint)"


neg = Counter()
neg_where = Counter()
vec_class = {}
for k, vs in enumerate(pool["vectors"]):
    for m, v in enumerate(vs):
        w, c = classify_neg(v)
        neg[(w, c)] += 1
        neg_where[c] += 1
        vec_class[f"{k}:{m}"] = c
nv = sum(neg.values())
# executed N operations: four per fault, over the rows of the rates of both campaigns
exe = Counter()
burst_has_hint_only = 0
n_bursts = 0
for t in V:
    for r in V[t]:
        if not r.get("inputs"):
            continue
        k, ms = r["inputs"][1:].split(":")
        cs = [vec_class[f"{k}:{m}"] for m in ms.split(".")]
        exe.update(cs)
        n_bursts += 1
        burst_has_hint_only += any(c == "hint-encoding check only" for c in cs)
ne = sum(exe.values())
out["neg"] = {"pool": {f"{w} | {c}": n for (w, c), n in sorted(neg.items())}, "pool_n": nv,
              "pool_by_checks": dict(neg_where), "executed_by_checks": dict(exe), "executed_n": ne,
              "bursts": n_bursts, "bursts_with_hint_only_vector": burst_has_hint_only}
say(f"Pool: {nv:,} vectors (one tampered signature each).\n")
say("| flipped field | checks that reject | vectors | share |")
say("|---|---|---:|---:|")
for (w, c), n in sorted(neg.items()):
    say(f"| {w} | {c} | {n:,} | {pct(n / nv)} % |")
say(f"\nExecuted N operations (rows of the rates, both campaigns): {ne:,}; " + ", ".join(
    f"{c} {pct(n / ne)} %" for c, n in exe.most_common()) + f". Bursts with at least one N that only the hint-encoding "
    f"check rejects: {burst_has_hint_only:,} of {n_bursts:,} ({pct(burst_has_hint_only / n_bursts)} %).")
say("No tampered signature is rejected by the norm check alone: every z flip that leaves the bound also changes c~'.")

# ---------------------------------------------------------------------------------------------------------------------
# 5. order of the two campaigns
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 5. Order of the faults in the two campaigns\n")


def tkey(r: dict) -> tuple:
    return r["cls"], r["far"].lower(), int(r["word"]), int(r["bit"])


def ranks(xs: list[float]) -> list[float]:
    o = sorted(range(len(xs)), key=lambda i: xs[i])
    rk = [0.0] * len(xs)
    for j, i in enumerate(o):
        rk[i] = float(j)
    return rk


def pearson(a: list[float], b: list[float]) -> float:
    ma, mb = st.fmean(a), st.fmean(b)
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb)


def trend(y: list[int]) -> tuple[float, float]:
    """Cochran-Armitage over positions 0..n-1 (as failure_rates.py)."""
    n = len(y)
    x = list(range(n))
    ybar, xbar = sum(y) / n, sum(x) / n
    sxx = sum((xi - xbar) ** 2 for xi in x)
    num = sum((xi - xbar) * yi for xi, yi in zip(x, y))
    var = ybar * (1 - ybar) * sxx
    z = num / math.sqrt(var) if var > 0 else 0.0
    return z, math.erfc(abs(z) / math.sqrt(2))


pos = {t: {tkey(r): i for i, r in enumerate(V[t])} for t in V}
res = {t: {tkey(r): r for r in V[t]} for t in V}
order = {}
for c in ("ess", "ff", "lutram", "bram"):
    common = [k for k in pos["idle"] if k[0] == c and k in pos["during"]]
    a = [pos["idle"][k] for k in common]
    b = [pos["during"][k] for k in common]
    rho = pearson(ranks(a), ranks(b))
    d: dict = {"n_common": len(common), "spearman": rho}
    for t, other in (("idle", "during"), ("during", "idle")):
        own = sorted(common, key=lambda k: pos[t][k])
        z_own, p_own = trend([int(fails(res[t][k])) for k in own])
        z_x, p_x = trend([int(fails(res[other][k])) for k in own])
        d[f"order_{t}"] = {"trend_own": [z_own, p_own], f"trend_{other}_outcomes": [z_x, p_x]}
    order[c] = d
    say(f"{c:6s}: {len(common):,} bits in both; Spearman rho of their positions {rho:+.3f}; "
        f"idle order: idle trend p {d['order_idle']['trend_own'][1]:.3f}, during outcomes p "
        f"{d['order_idle']['trend_during_outcomes'][1]:.3f}; during order: during trend p "
        f"{d['order_during']['trend_own'][1]:.3f}, idle outcomes p {d['order_during']['trend_idle_outcomes'][1]:.3f}")
out["order"] = order

# ---------------------------------------------------------------------------------------------------------------------
# 6. reconciliations
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 6. Reconciliations\n")
instr = list(csv.DictReader(open(INSTR, encoding="utf-8"), delimiter="\t"))
in_acc = Counter(r["kind"] for r in instr if "/mldsa_accelerator_" in r["cell"])
out_acc = Counter(r["kind"] for r in instr if "/mldsa_accelerator_" not in r["cell"])
out["instrumentation"] = {"rows": len(instr), "accelerator": dict(in_acc), "outside": dict(out_acc),
                          "accelerator_n": sum(in_acc.values()), "outside_n": sum(out_acc.values())}
say(f"Instrumentation flip-flops: {len(instr):,} in the list; {sum(in_acc.values()):,} in the accelerator "
    f"{dict(in_acc)}, {sum(out_acc.values()):,} outside it (mailboxes) {dict(out_acc)}.")
# The paired comparison table splits the block RAM into the twiddle-factor tables (forward + inverse) and the FIFOs and working arrays
pg = A["paired_bram_group"]
tb = {x: sum(pg[g]["strict"][x] for g in ("forward", "inverse")) for x in ("b", "c")}
fa = {x: sum(pg[g]["strict"][x] for g in ("fifo", "array")) for x in ("b", "c")}
p_t, p_fa = mcnemar_midp(tb["b"], tb["c"]), mcnemar_midp(fa["b"], fa["c"])
h2 = holm([p_t, p_fa])
pk = A["paired_ff_kernel"]
kp = {g: pk[g]["strict"]["p_midp"] for g in ("sign", "verify", "other")}
hk = dict(zip(kp, holm(list(kp.values()))))
out["paired_bram_split"] = {"tables": [tb["b"], tb["c"], p_t], "fifo_arrays": [fa["b"], fa["c"], p_fa],
                    "holm_tables_fifo_arrays": h2, "kernels_midp": kp, "kernels_holm": hk}
say(f"Paired comparison table, block RAM split: tables b {tb['b']} c {tb['c']} mid-p {p_t:.2f}; FIFOs and arrays b {fa['b']} "
    f"c {fa['c']} mid-p {p_fa:.2e}; Holm over the two: {h2[0]:.2f} and {h2[1]:.2e}. Kernels, mid-p "
    + ", ".join(f"{g} {v:.2e}" for g, v in kp.items()) + "; Holm over three: "
    + ", ".join(f"{g} {v:.2e}" for g, v in hk.items()) + ".")

# ---------------------------------------------------------------------------------------------------------------------
# 7. performance of the revised accelerator and the cost of rehashing M' in every iteration of the signing loop
# ---------------------------------------------------------------------------------------------------------------------
say("\n## 7. Cycles per operation and the per-iteration rehash of M'\n")
ITER = HERE / "out" / "sign_iterations.json"
if ITER.exists():
    iters = json.loads(ITER.read_text(encoding="utf-8"))
else:   # count the iterations of the rejection loop with the reference (dilithium-py), once; checks the signature too
    from mldsafi import ref
    ML = ref._ml()
    count = [0]
    orig = ML._expand_mask_vector

    def counting(*a, **kw):
        count[0] += 1
        return orig(*a, **kw)
    ML._expand_mask_vector = counting
    iters = {}
    for k, vs in enumerate(pool["vectors"]):
        sk = bytes.fromhex(pool["keys"][k]["sk"])
        for m, v in enumerate(vs):
            count[0] = 0
            sig = ref.sign(sk, bytes.fromhex(v["msg"]), bytes.fromhex(v["ctx"]), bytes.fromhex(v["rnd"]))
            assert sig.hex() == v["sig"], (k, m)
            iters[f"{k}:{m}"] = count[0]
    ML._expand_mask_vector = orig
    (HERE / "out").mkdir(exist_ok=True)
    ITER.write_text(json.dumps(iters), encoding="utf-8")


def lstsq(X: list[list[float]], y: list[float]) -> list[float]:
    """Ordinary least squares by the normal equations (Gauss-Jordan; a handful of columns)."""
    n = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) for j in range(n)] + [sum(r[i] * t for r, t in zip(X, y))] for i in range(n)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(A[r][c]))
        A[c], A[piv] = A[piv], A[c]
        for r in range(n):
            if r != c:
                f_ = A[r][c] / A[c][c]
                A[r] = [a - f_ * b for a, b in zip(A[r], A[c])]
    return [A[i][n] / A[i][i] for i in range(n)]


X, Y, Lm = [], [], []
for k, vs in enumerate(pool["vectors"]):
    for m, v in enumerate(vs):
        it = iters[f"{k}:{m}"]
        L = 2 + len(v["ctx"]) // 2 + len(v["msg"]) // 2       # bytes of M'
        X.append([1.0, it, it * L, L])
        Y.append(G[f"{k}:{m}"]["sign_cycles"])
        Lm.append(L)
coef = lstsq(X, Y)
res_ = [y - sum(c * x for c, x in zip(coef, row)) for row, y in zip(X, Y)]
rmse = math.sqrt(sum(e * e for e in res_) / len(res_))
it_all = list(iters.values())
mean_it = st.fmean(it_all)
mean_L = st.fmean(Lm)
rehash_share = st.fmean(coef[2] * x[1] * x[3] / y for x, y in zip(X, Y))
ver = [g["verify_cycles"] for g in G.values()]
sgn = [g["sign_cycles"] for g in G.values()]
out["performance"] = {"sign_cycles": {"min": min(sgn), "median": st.median(sgn), "mean": st.fmean(sgn), "max": max(sgn)},
                      "verify_cycles": {"min": min(ver), "median": st.median(ver), "max": max(ver)},
                      "iterations": {"mean": mean_it, "max": max(it_all), "hist": dict(sorted(Counter(it_all).items()))},
                      "fit_cycles": {"const": coef[0], "per_iteration": coef[1], "per_iteration_per_byte": coef[2],
                                     "per_byte": coef[3], "rmse": rmse},
                      "rehash_share_of_signing_cycles_mean": rehash_share, "mean_mprime_bytes": mean_L}
say(f"Signing: {min(sgn):,} to {max(sgn):,} cycles (median {st.median(sgn):,.0f}, mean {st.fmean(sgn):,.0f}); "
    f"verification {min(ver):,} to {max(ver):,} (median {st.median(ver):,.0f}); 100 MHz. Iterations of the loop: mean "
    f"{mean_it:.2f}, max {max(it_all)}.")
say(f"Fit over the 4,096 vectors: sign cycles = {coef[0]:,.0f} + {coef[1]:,.0f} x iterations + {coef[2]:.2f} x "
    f"iterations x |M'| + {coef[3]:.2f} x |M'| (RMSE {rmse:,.0f} cycles). The rehash of M' costs {coef[2]:.2f} cycles "
    f"per byte and iteration: {coef[2] * 1281:,.0f} cycles per iteration for the longest M' (1,281 bytes), on average "
    f"{100 * rehash_share:.1f} % of the signing cycles.")

(HERE / "out").mkdir(exist_ok=True)
(HERE / "out" / "cross_checks.json").write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
(HERE / "out" / "cross_checks.md").write_text("\n".join(md) + "\n", encoding="utf-8")
print("\nwrote out/cross_checks.json and out/cross_checks.md")
