"""Every number of the thesis results that is not a plain VF: the seed-42 campaigns data/campaign_idle (host 3.5.1) and
data/campaign_during (host 3.5.3), SK-RAFT 1.0.11, the FI build (design 493f6d798d7a98c3).

Reads out/vulnerability_factors.json (run vulnerability_factors.py first) and the raw rows.
Writes out/failure_rates.json and prints a report. Stdlib only:  python -I failure_rates.py

Constants (thesis Ch2, Ch3): UG116 neutron cross-sections per bit, CRAM 2.55e-15, BRAM 4.43e-15 cm2 (UltraScale, 20 nm),
BRAM 9.82e-16 (UltraScale+, 16 nm); JESD89A flux 13 n/cm2/h; 40 kft about 500 x (Agiakatsikas et al.); GEO upset rates
per bit from Lee et al. 2015 (CREME96, solar minimum, 100 mils Al): CRAM 7.54e-9, BRAM 2.48e-8 upsets/bit/day.
"""
import csv
import json
import math
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
TH = HERE.parent
RES = TH / "data"
A = json.loads((HERE / "out" / "vulnerability_factors.json").read_text(encoding="utf-8"))
IDLE, DUR = "campaign_idle", "campaign_during"
FAIL = {"SDC", "DUE_HANG", "DUE_CRASH", "LATENT"}
Z = 1.959963984540054
H_YEAR = 8766.0
SIG = {"cram": 2.55e-15, "bram": 4.43e-15, "bram16": 9.82e-16}
PHI = 13.0
ALT = 500.0
GEO = {"cram": 7.54e-9 / 24 * 1e9, "bram": 2.48e-8 / 24 * 1e9}   # FIT per bit
N = {"ess_region": 46_628_441, "ess": 44_770_068, "ff": 163_153, "lutram": 1_658_880, "bram": 5_732_352,
     "config_device": 103_048_736, "ess_server": 46_612_973, "mid_words": 23_679, "ebd_extra": 8_211,
     "ess_design": 47_974_744, "ff_region_all": 175_814, "ff_design_all": 180_280, "bram_latch_region": 5_501,
     "instr": 7_160, "hold": 5_501, "hold_en": 216, "doreg": 1_443}
out = {}


def wilson(k, n):
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    d = 1 + Z * Z / n
    c = (p + Z * Z / (2 * n)) / d
    h = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def fit(bits, sigma, flux=PHI):
    return bits * sigma * flux * 1e9


def mt(fit_rate):
    """mean time 1e9 / FIT hours, as a readable string"""
    h = 1e9 / fit_rate
    if h >= 2 * H_YEAR:
        return f"{h / H_YEAR:,.0f} years" if h / H_YEAR >= 10 else f"{h / H_YEAR:.1f} years"
    if h >= 48:
        return f"{h / 24:.0f} days" if h / 24 >= 10 else f"{h / 24:.1f} days"
    if h >= 2:
        return f"{h:.1f} h"
    return f"{h * 60:.0f} min" if h * 60 >= 2 else f"{h * 3600:.0f} s"


def rows(stem):
    return list(csv.DictReader(open(RES / stem / f"{stem}_results.csv", newline="", encoding="utf-8")))


def valid(r):
    return r["outcome"] not in ("", "INFRA") and not (r["obs"] == "SEEN+OTHER" and r["cls"] != "ff") \
        and not r["timing"].endswith("-late")


def isf(r):
    return r["outcome"] in FAIL


def lenient_fail(r):
    return isf(r) and not (r["outcome"] == "SDC" and r.get("sig_verifies") == "1" and r.get("kinds") == "SIG_WRONG")


R = {t: rows(s) for t, s in (("idle", IDLE), ("during", DUR))}
V = {t: [r for r in R[t] if valid(r)] for t in R}
vf = {(t, c): A[t]["classes"][c] for t in ("idle", "during") for c in ("ess", "ff", "lutram", "bram")}
f = {k: v["vf"] for k, v in vf.items()}
fl = {k: v["vf_lenient"] for k, v in vf.items()}
ci = {k: v["ci"] for k, v in vf.items()}

print("== 1. VF (strict / lenient, %)")
for (t, c), v in vf.items():
    print(f"  {c:6s} {t:6s} n {v['n']:5d} k {v['k']:5d} VF {100*v['vf']:.2f} ({100*v['ci'][0]:.2f}-{100*v['ci'][1]:.2f})"
          f"  lenient {100*v['vf_lenient']:.2f} ({100*v['ci_lenient'][0]:.2f}-{100*v['ci_lenient'][1]:.2f}) {v['outcomes']}")

# -- lenient upper bound: a fault whose only failure is a valid-but-different signature, with more than one wrong
#    signature in its burst, counted as a failure
print("\n== 2. lenient bounds (faults with only a valid-but-different first signature)")
lb = {}
for t in ("idle", "during"):
    for c in ("ess", "ff", "bram", "lutram"):
        s = [r for r in V[t] if r["cls"] == c]
        ex = [r for r in s if isf(r) and not lenient_fail(r)]
        multi = [r for r in ex if int(r["n_fail"] or 0) > 1]
        n = len(s)
        k = sum(map(isf, s))
        lb[(t, c)] = {"excluded": len(ex), "multi": len(multi), "lenient": (k - len(ex)) / n,
                      "lenient_upper": (k - len(ex) + len(multi)) / n}
        print(f"  {c:6s} {t:6s} excluded {len(ex):4d} of which >1 wrong signature {len(multi):4d};"
              f" lenient {100*(k-len(ex))/n:.2f} %, upper {100*(k-len(ex)+len(multi))/n:.2f} %")
out["lenient_bounds"] = {f"{t}|{c}": v for (t, c), v in lb.items()}

# -- valid-but-different among wrong signatures
print("\n== 3. wrong signatures that verify (first wrong signature of the burst)")
for t in ("idle", "during"):
    for c in ("ess", "ff", "bram", "lutram"):
        s = [r for r in V[t] if r["cls"] == c and r["outcome"] == "SDC" and "SIG_WRONG" in (r["kinds"] or "").split()]
        k = sum(r["sig_verifies"] == "1" for r in s)
        if s:
            print(f"  {c:6s} {t:6s} {k} of {len(s)} ({100*k/len(s):.1f} %)")

# -- independence: failure after a failing fault vs after a clean one (any class before), per class and timing
print("\n== 4. independence (two-proportion z, two-sided) and drift (Cochran-Armitage over run order)")
ind = {}
for t in ("idle", "during"):
    seq = V[t]
    for c in ("ess", "ff", "bram", "lutram"):
        n1 = k1 = n0 = k0 = 0
        for i in range(1, len(seq)):
            if seq[i]["cls"] != c:
                continue
            if isf(seq[i - 1]):
                n1 += 1
                k1 += isf(seq[i])
            else:
                n0 += 1
                k0 += isf(seq[i])
        p1, p0 = k1 / n1, k0 / n0
        pp = (k1 + k0) / (n1 + n0)
        se = math.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n0)) if 0 < pp < 1 else float("inf")
        z = (p1 - p0) / se if se else 0.0
        p = math.erfc(abs(z) / math.sqrt(2))
        # Cochran-Armitage trend over the order of the class's faults
        s = [r for r in seq if r["cls"] == c]
        x = list(range(len(s)))
        y = [1 if isf(r) else 0 for r in s]
        nn = len(s)
        ybar = sum(y) / nn
        xbar = sum(x) / nn
        sxx = sum((xi - xbar) ** 2 for xi in x)
        num = sum((xi - xbar) * yi for xi, yi in zip(x, y))
        var = ybar * (1 - ybar) * sxx
        zt = num / math.sqrt(var) if var > 0 else 0.0
        pt = math.erfc(abs(zt) / math.sqrt(2))
        ind[f"{t}|{c}"] = {"after_fail": [k1, n1], "after_clean": [k0, n0], "diff_pt": 100 * (p1 - p0), "p": p,
                           "trend_z": zt, "trend_p": pt}
        print(f"  {c:6s} {t:6s} after a failure {k1}/{n1} ({100*p1:.2f} %) vs after a clean fault {k0}/{n0}"
              f" ({100*p0:.2f} %): diff {100*(p1-p0):+.2f} pt p {p:.3f};  trend z {zt:+.2f} p {pt:.3f}")
out["independence"] = ind

# -- workload coverage: the vector of the first failure of an idle SDC
print("\n== 5. workload coverage (idle SDCs: vector of the first failure)")
tot = Counter()
per = {}
for c in ("ess", "ff", "bram", "lutram"):
    sv = A["idle"]["first_fail"][c]["sdc_vector"]
    per[c] = [sv[str(i)] if str(i) in sv else sv.get(i, 0) for i in range(4)]
    for i in range(4):
        tot[i] += per[c][i]
    print(f"  {c:6s} {per[c]}")
T = sum(tot.values())
print(f"  all {[tot[i] for i in range(4)]} of {T}: " + ", ".join(f"{100*tot[i]/T:.1f} %" for i in range(4))
      + f"; after the first vector {T - tot[0]} ({100*(T-tot[0])/T:.1f} %)")
out["coverage"] = {"per_class": per, "all": [tot[i] for i in range(4)], "n": T}

# -- weights
print("\n== 6. weight of each class (bits x strict VF)")
bits = {"ess": N["ess"], "ff": N["ff"], "lutram": N["lutram"], "bram": N["bram"]}
B = sum(bits.values())
w = {}
for d in ("idle", "during"):
    fb = {"ess": bits["ess"] * f[("idle", "ess")]}          # ess at idle in both (the rate model)
    for c in ("ff", "lutram", "bram"):
        fb[c] = bits[c] * f[(d, c)]
    w[d] = fb
for c in bits:
    print(f"  {c:6s} bits {bits[c]:>11,} share {100*bits[c]/B:5.2f} %  failing bits d=0 {w['idle'][c]:>13,.0f}"
          f" ({100*w['idle'][c]/sum(w['idle'].values()):.2f} %)  d=1 {w['during'][c]:>13,.0f}"
          f" ({100*w['during'][c]/sum(w['during'].values()):.2f} %)")
print(f"  ess / ff bits {N['ess']/N['ff']:.0f}; failing-bit ratio ess/ff idle {w['idle']['ess']/w['idle']['ff']:,.0f}, "
      f"during {w['during']['ess']/w['during']['ff']:,.0f}; ff during VF / ess idle VF {f[('during','ff')]/f[('idle','ess')]:.3f}")
out["weights"] = w

# -- device VF
print("\n== 7. device vulnerability factor (essential failing bits over the configuration bits of the device)")
for lab, v in (("idle", f[("idle", "ess")]), ("idle lenient", fl[("idle", "ess")]), ("during", f[("during", "ess")])):
    print(f"  {lab:13s} {100*N['ess']*v/N['config_device']:.2f} %")

# -- upset rates
print("\n== 8. upset rate of the region (f = 1)")
up = {"ess": fit(N["ess_region"], SIG["cram"]), "bram": fit(N["bram"], SIG["bram"])}
upg = {"ess": N["ess_region"] * GEO["cram"], "bram": N["bram"] * GEO["bram"]}
for c in ("ess", "bram"):
    for env, r in (("sea", up[c]), ("40kft", up[c] * ALT), ("GEO", upg[c])):
        print(f"  {c:5s} {env:5s} {r:12.4g} FIT  1 dev {mt(r):>12s}  1,000 {mt(r*1e3):>10s}  10,000 {mt(r*1e4):>10s}")
mbx = fit(7 * 36_864, SIG["bram"])
print(f"  mailboxes 7 x 36,864 bits: {mbx:.1f} FIT = {100*mbx/up['bram']:.1f} % of the region's block RAM")
print(f"  GEO factor per bit: CRAM {GEO['cram']/(SIG['cram']*PHI*1e9):,.0f}, BRAM {GEO['bram']/(SIG['bram']*PHI*1e9):,.0f}")
out["upset"] = {"sea": up, "geo": upg, "mailboxes": mbx}

# -- failure rate (ess idle VF; bram, ff, lutram by the duty cycle d)
print("\n== 9. failure rate of the FPGA accelerator")
ess_fit = fit(N["ess"], SIG["cram"])
bram_fit = fit(N["bram"], SIG["bram"])
ffl_fit = {"ff": fit(N["ff"], SIG["cram"]), "lutram": fit(N["lutram"], SIG["cram"])}
lam = {}
for d, tt in ((0, "idle"), (1, "during")):
    e, b = ess_fit * f[("idle", "ess")], bram_fit * f[(tt, "bram")]
    lam[d] = e + b
    print(f"  d={d}: ess {e:.1f} + bram {b:.2f} = {e+b:.1f} FIT (ess share {100*e/(e+b):.2f} %)")
L = lam[1]
for env, r in (("sea", L), ("40kft", L * ALT)):
    print(f"  {env:5s} {r:.4g} FIT  1 dev {mt(r)}  1,000 {mt(r*1e3)}  10,000 {mt(r*1e4)}")
geo = {d: N["ess"] * GEO["cram"] * f[("idle", "ess")] + N["bram"] * GEO["bram"] * f[(tt, "bram")]
       for d, tt in ((0, "idle"), (1, "during"))}
print(f"  GEO   d=0 {geo[0]:.4g}  d=1 {geo[1]:.4g} FIT  1 dev {mt(geo[1])}  1,000 {mt(geo[1]*1e3)}  10,000 {mt(geo[1]*1e4)}"
      f"; ess share {100*N['ess']*GEO['cram']*f[('idle','ess')]/geo[1]:.1f} %")
ffl = {d: ffl_fit["ff"] * f[(tt, "ff")] + ffl_fit["lutram"] * f[(tt, "lutram")] for d, tt in ((0, "idle"), (1, "during"))}
print(f"  ff + lutram at the CRAM cross-section: d=0 {ffl[0]:.2f}, d=1 {ffl[1]:.2f} FIT ({100*ffl[1]/L:.2f} %);"
      f" x10: {10*ffl[1]:.1f} FIT ({100*10*ffl[1]/L:.2f} %)")
geo_ffl = N["ff"] * GEO["cram"] * f[("during", "ff")] + N["lutram"] * GEO["cram"] * f[("during", "lutram")]
print(f"  GEO ff + lutram at the CRAM rate per bit, d=1: {geo_ffl:.4g} FIT ({100*geo_ffl/geo[1]:.2f} %)")
# reliability over one year
Re = math.exp(-ess_fit * f[("idle", "ess")] * 1e-9 * H_YEAR)
Rb = math.exp(-bram_fit * f[("during", "bram")] * 1e-9 * H_YEAR)
P = 1 - math.exp(-L * 1e-9 * H_YEAR)
P2 = 1 - math.exp(-(L + ffl[1]) * 1e-9 * H_YEAR)
print(f"  one year at sea level: R_ess {Re:.5f}  R_bram {Rb:.5f}  P(fail) {100*P:.3f} %  with ff+lutram {100*P2:.3f} %")
print(f"  10,000 devices: expected failures per year {1e4*L*1e-9*H_YEAR:.1f}; per week {1e4*L*1e-9*168:.2f}")
len_ = {d: ess_fit * fl[("idle", "ess")] + bram_fit * fl[(tt, "bram")] for d, tt in ((0, "idle"), (1, "during"))}
len_up = ess_fit * lb[("idle", "ess")]["lenient_upper"] + bram_fit * lb[("during", "bram")]["lenient_upper"]
print(f"  lenient: {len_[0]:.1f} (d=0) to {len_[1]:.1f} (d=1); upper (multi-signature faults count) {len_up:.1f} FIT")
lo = ess_fit * ci[("idle", "ess")][0] + bram_fit * ci[("idle", "bram")][0]
hi = ess_fit * ci[("idle", "ess")][1] + bram_fit * ci[("during", "bram")][1]
print(f"  95 % interval envelope: {lo:.1f} to {hi:.1f} FIT; cross-section +-18 %: {0.82*L:.0f} to {1.18*L:.0f}")
out["rate"] = {"d0": lam[0], "d1": lam[1], "geo": geo, "ff_lut": ffl, "R_ess": Re, "R_bram": Rb, "P_year": P,
               "P_year_ffl": P2, "lenient": len_, "lenient_upper": len_up, "ci": [lo, hi], "ess_fit_f1": ess_fit,
               "bram_fit_f1": bram_fit}
# The FI build's logic-location file maps the forward and inverse tables
# to 56 and 35 RAMB18 blocks. Count all positions, including parity.
bram_tables_bits = (56 + 35) * 18_432
bram_other = N["bram"] - bram_tables_bits

# Apportion the aggregate FPGA BRAM rate using observed failures (M7).
tb = A["bram_tables"]
tab_bits_share = bram_tables_bits / N["bram"]
tab_k = tb["forward"]["k"] + tb["inverse"]["k"]
tab_fit = bram_fit * tab_k / sum(v["n"] for v in tb.values())
print(f"  twiddle tables: {100*tab_bits_share:.1f} % of the block-RAM bits, {tab_k} failures at idle,"
      f" {tab_fit:.2f} FIT ({100*tab_fit/L:.2f} % of the rate)")
fd = A["bram_tables_during"]
fifo_fit = bram_fit * (fd["fifo"]["k"] + fd["array"]["k"]) / sum(v["n"] for v in fd.values())
print(f"  FIFOs + arrays at during: {fd['fifo']['k']}+{fd['array']['k']} failures, {fifo_fit:.2f} FIT")

# -- ASIC
print("\n== 10. ASIC (application-memory terms, BRAM cross-section as SRAM proxy, sea level)")
# Variant B retains only FIFOs and working arrays. Trial counts determine
# the VF and its idle upper limit, while the implementation gives the bit count.
oth_share = bram_other / N["bram"]
oth_idle_bound = 3 / (tb["fifo"]["n"] + tb["array"]["n"])
oth_dur = (fd["fifo"]["k"] + fd["array"]["k"]) / (fd["fifo"]["n"] + fd["array"]["n"])
# review 2026-12-04: the distributed RAM, which also never failed at idle timing, takes the same 3/n bound there
lut_idle = max(f[("idle", "lutram")], 3 / vf[("idle", "lutram")]["n"])
print(f"  other block RAM (FIFOs, arrays): {100*oth_share:.2f} % = {bram_other:,} bits; idle bound {100*oth_idle_bound:.3f} %,"
      f" during {100*oth_dur:.3f} %; distributed RAM idle bound {100*lut_idle:.3f} %")
asic = {}
for node, s in (("20 nm planar", SIG["bram"]), ("16 nm FinFET", SIG["bram16"])):
    for k in (0.1, 1, 10):
        ffi, ffd = fit(N["ff"], s * k) * f[("idle", "ff")], fit(N["ff"], s * k) * f[("during", "ff")]
        lui, lud = fit(N["lutram"], s) * lut_idle, fit(N["lutram"], s) * f[("during", "lutram")]
        Ai = ffi + fit(N["bram"], s) * f[("idle", "bram")] + lui
        Ad = ffd + fit(N["bram"], s) * f[("during", "bram")] + lud
        Bi = ffi + fit(bram_other, s) * oth_idle_bound + lui
        Bd = ffd + fit(bram_other, s) * oth_dur + lud
        asic[f"{node}|{k}"] = [Ai, Ad, Bi, Bd]
        print(f"  {node:13s} ff x{k:<4} A {Ai:6.2f}-{Ad:6.2f}   B {Bi:6.2f}-{Bd:6.2f}")
a1 = asic["20 nm planar|1"]
lo_, hi_ = min(a1), max(a1)
# review 2026-12-04: FPGA over ASIC at the same duty cycle (d = 0: idle entries, d = 1: during entries)
ratio = [lam[0] / a1[0], lam[1] / a1[1], lam[0] / a1[2], lam[1] / a1[3]]
print(f"  20 nm, 1x: {lo_:.2f} to {hi_:.2f} FIT; FPGA/ASIC at matched d {min(ratio):.0f} to {max(ratio):.0f}"
      f" (A d=0 {ratio[0]:.0f}, A d=1 {ratio[1]:.0f}, B d=0 {ratio[2]:.0f}, B d=1 {ratio[3]:.0f});"
      f" 1 dev {mt(hi_)} to {mt(lo_)};"
      f" 40 kft {mt(hi_*ALT)} to {mt(lo_*ALT)}; 1,000 dev {mt(hi_*1e3)} to {mt(lo_*1e3)}")
out["asic_ratio_matched_d"] = ratio
a10 = asic["20 nm planar|10"]
print(f"  20 nm, 10x: max {max(a10):.2f} FIT = 1/{L/max(a10):.0f} of the FPGA (d=1: {lam[1]/a10[1]:.0f}, {lam[1]/a10[3]:.0f})")
print(f"  16/20 ratio {SIG['bram']/SIG['bram16']:.2f}")
geo_asic = {}
for k in (1,):
    # GEO for the ASIC: BRAM GEO rate per bit for SRAM, flip-flops at the same rate (x1)
    # review 2026-12-04: the idle term includes the 3/n bound of the distributed RAM, as at sea level
    gi = N["ff"] * GEO["bram"] * f[("idle", "ff")] + N["bram"] * GEO["bram"] * f[("idle", "bram")] \
        + N["lutram"] * GEO["bram"] * lut_idle
    gd = N["ff"] * GEO["bram"] * f[("during", "ff")] + N["bram"] * GEO["bram"] * f[("during", "bram")] \
        + N["lutram"] * GEO["bram"] * f[("during", "lutram")]
    print(f"  GEO, variant A, ff x1 at the BRAM GEO rate: {gi:.4g} to {gd:.4g} FIT; 1 dev {mt(gd)} to {mt(gi)};"
          f" FPGA/ASIC at matched d {geo[1]/gd:.0f} to {geo[0]/gi:.0f}")
    # review 2026-12-04: ISS orbit with the relative rates per bit of Table 5.10 (CRAM 1,136, BRAM 872),
    # the BRAM factor for every ASIC term, as the text states
    ISS_F = {"cram": 1136, "bram": 872}
    iss = {d: ess_fit * f[("idle", "ess")] * ISS_F["cram"] + bram_fit * f[(tt, "bram")] * ISS_F["bram"]
           for d, tt in ((0, "idle"), (1, "during"))}
    ii, idu = a1[0] * ISS_F["bram"], a1[1] * ISS_F["bram"]
    print(f"  ISS FPGA d=0 {iss[0]:.4g} d=1 {iss[1]:.4g} FIT (1 dev {mt(iss[1])}); variant A ff x1: {ii:.4g} to {idu:.4g} FIT;"
          f" 1 dev {mt(idu)} to {mt(ii)}; FPGA/ASIC at matched d {iss[1]/idu:.0f} to {iss[0]/ii:.0f}")
    out["asic_orbit"] = {"geo_A": [gi, gd], "iss_fpga": iss, "iss_A": [ii, idu]}
# busy-only sensitivity of the d = 1 entries. The during campaign stops the clock anywhere in
# a burst, firmware gaps included; f_busy = (f_during - (1 - beta) f_idle) / beta, beta from cross_checks.py
_ra = Path(__file__).resolve().parent / "out" / "cross_checks.json"
if _ra.exists():
    beta = json.loads(_ra.read_text(encoding="utf-8"))["duty"]["beta"]
    fb = {c: (f[("during", c)] - (1 - beta) * f[("idle", c)]) / beta for c in ("ff", "lutram", "bram")}
    oth_busy = (oth_dur - (1 - beta) * 0.0) / beta
    s = SIG["bram"]
    L_busy = ess_fit * f[("idle", "ess")] + bram_fit * fb["bram"]
    A_busy = fit(N["ff"], s) * fb["ff"] + fit(N["bram"], s) * fb["bram"] + fit(N["lutram"], s) * fb["lutram"]
    B_busy = fit(N["ff"], s) * fb["ff"] + fit(bram_other, s) * oth_busy + fit(N["lutram"], s) * fb["lutram"]
    print(f"  busy-only (beta {beta:.3f}): FPGA d=1 {lam[1]:.2f} -> {L_busy:.2f} FIT; 20 nm 1x A {a1[1]:.2f} -> {A_busy:.2f},"
          f" B {a1[3]:.2f} -> {B_busy:.2f} FIT; matched-d ratio d=1 A {L_busy/A_busy:.0f}, B {L_busy/B_busy:.0f}")
    out["busy_only"] = {"beta": beta, "fpga_d1": L_busy, "asic_20nm_1x_A_d1": A_busy, "asic_20nm_1x_B_d1": B_busy}
out["asic"] = asic

# -- false accepts
print("\n== 11. false accepts")
fa = sum("VER_FALSE_ACCEPT" in (r["kinds"] or "").split() for t in V for r in V[t])
nall = sum(len(V[t]) for t in V)
print(f"  {fa} in {nall:,} valid faults; per class and timing bound 3/n:")
for (t, c), v in vf.items():
    print(f"    {c:6s} {t:6s} < {3/v['n']:.1e}")
print(f"  all ff faults {vf[('idle','ff')]['n']+vf[('during','ff')]['n']}: < {3/(vf[('idle','ff')]['n']+vf[('during','ff')]['n']):.1e};"
      f" ess {vf[('idle','ess')]['n']+vf[('during','ess')]['n']}: < {3/(vf[('idle','ess')]['n']+vf[('during','ess')]['n']):.1e}")
# review 2026-12-04: the bound per upset times the upset rate of each class at sea level (per class, the larger of its
# two timings' 3/n; flip-flops and distributed RAM at the cross-section of the configuration memory)
fa_b = {c: max(3 / vf[("idle", c)]["n"], 3 / vf[("during", c)]["n"]) for c in ("ess", "ff", "lutram", "bram")}
fa_fit = {"ess": fit(N["ess"], SIG["cram"]) * fa_b["ess"], "bram": fit(N["bram"], SIG["bram"]) * fa_b["bram"],
          "ff": fit(N["ff"], SIG["cram"]) * fa_b["ff"], "lutram": fit(N["lutram"], SIG["cram"]) * fa_b["lutram"]}
fa_tot = sum(fa_fit.values())
print(f"  false accepts at sea level, upper bound: " + ", ".join(f"{c} {v:.3f}" for c, v in fa_fit.items())
      + f" = {fa_tot:.2f} FIT: one device at most once in {mt(fa_tot)}; 10,000 devices {mt(fa_tot*1e4)}; 40 kft {mt(fa_tot*ALT)}")
out["false_accept"] = {"bound_per_upset": fa_b, "fit_bound": fa_fit, "fit_bound_total": fa_tot}

# -- control bounds
print("\n== 12. control bounds")
q = {"Q11 vector runs": 16_384, "Q11 sets": 4_096, "Q4 stops in a burst": 1_000, "Q13 ff double flips in a burst": 1_000,
     "Q12 bram double flips in a burst": 1_000, "Q14 double flips": 3_600}
for k_, n_ in q.items():
    print(f"  {k_}: {n_:,} without a failure -> < {3/n_:.1e}")
stops = 1_000 + 2_046 + 1_000 + 1_000 + 600 + 600   # Q4 x2, Q11 during sham sets, Q12 x2, Q13 x2, Q14 ess/lutram during x2
print(f"  stops inside a running burst without a failure (Q4, Q11 during sets, Q12, Q13, Q14 during): {stops:,} -> < {3/stops:.1e};"
      f" expected among 9,604 during faults: < {3/stops*9604:.1f}")

(HERE / "out").mkdir(exist_ok=True)
(HERE / "out" / "failure_rates.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
