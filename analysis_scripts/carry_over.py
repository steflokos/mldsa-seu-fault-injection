# Carry-over check: does a fault change the outcome of the faults run after it? Rows are in execution order.
# Expected fails come from same-class rows whose predecessor does not meet the condition; z = (obs - exp) / sd.
# python -I carry_over.py [campaign folders; default: the two campaigns in data/]
import csv, json, sys, math
from pathlib import Path
from collections import Counter, defaultdict
FAIL = {"SDC", "DUE_HANG", "DUE_CRASH", "LATENT"}
def valid(r):
    return r["outcome"] not in ("", "INFRA") and not (r["obs"] == "SEEN+OTHER" and r["cls"] != "ff") and not r["timing"].endswith("-late")
def mh(rows, cond):
    """observed vs expected fails among rows whose predecessor satisfies cond; expectation from same-class rows whose predecessor does not."""
    base = defaultdict(lambda: [0, 0])
    for r, p in rows:
        if not cond(p):
            b = base[r["cls"]]; b[0] += r["outcome"] in FAIL; b[1] += 1
    n = o = 0; e = v = 0.0
    for r, p in rows:
        if cond(p):
            q = base[r["cls"]][0] / base[r["cls"]][1]
            n += 1; o += r["outcome"] in FAIL; e += q; v += q * (1 - q)
    z = (o - e) / math.sqrt(v) if v else float("nan")
    return n, o, e, z
DATA = Path(__file__).resolve().parents[1] / "data"
for d in sys.argv[1:] or [(DATA / s).as_posix() for s in ("campaign_idle", "campaign_during")]:
    stem = d.rstrip("/").split("/")[-1]
    R = list(csv.DictReader(open(f"{d}/{stem}_results.csv", newline="", encoding="utf-8")))
    print("=====", stem, len(R), "rows")
    ts = [r["ts"] for r in R]; print("ts non-decreasing:", all(a <= b for a, b in zip(ts, ts[1:])))
    print("pre:", Counter(r["pre"] for r in R))
    print("recovery:", Counter((r["cls"], r["recovery"]) for r in R if r["recovery"]))
    print("repair by class:", sorted(Counter((r["cls"], r["repair"]) for r in R).items()))
    ess = [r for r in R if r["cls"] == "ess"]
    print("ess restored:", Counter(r["restored"] for r in ess), "restore_other>0:", sum(1 for r in ess if r["restore_other"] not in ("", "0")),
          "of which multi-bit:", sum(1 for r in ess if r["restore_other"] not in ("", "0") and r["obs"] == "SEEN+OTHER"))
    print("boot causes:", Counter(r["boot"] for r in R if r["boot"]))
    # pairs (row i, predecessor i-1); predecessor is any row (also excluded ones: it still ran on the board)
    P = [(R[i], R[i-1]) for i in range(1, len(R)) if valid(R[i])]
    tests = {
        "prev failed (SDC/DUE/LATENT)": lambda p: p["outcome"] in FAIL,
        "prev hang/crash": lambda p: p["outcome"] in ("DUE_HANG", "DUE_CRASH"),
        "prev needed recovery": lambda p: p["recovery"] != "",
        "prev was multi-bit ess": lambda p: p["cls"] == "ess" and p["obs"] == "SEEN+OTHER",
        "prev bram failed": lambda p: p["cls"] == "bram" and p["outcome"] in FAIL,
        "prev lutram failed": lambda p: p["cls"] == "lutram" and p["outcome"] in FAIL,
    }
    for name, c in tests.items():
        n, o, e, z = mh(P, c)
        print(f"  next fault after {name:32s} n={n:6d} fails obs={o:5d} exp={e:8.1f} z={z:+.2f}")
    # within a window: any failure among the previous 5 faults
    P5 = [(R[i], R[i-5:i]) for i in range(5, len(R)) if valid(R[i])]
    n, o, e, z = mh([(r, ps) for r, ps in P5], lambda ps: any(p["outcome"] in FAIL for p in ps))
    print(f"  fault with a failure among the 5 before  n={n:6d} fails obs={o:5d} exp={e:8.1f} z={z:+.2f}")
    # fail rate over time (deciles), by class
    V = [r for r in R if valid(r)]
    for c in ("ess", "ff", "lutram", "bram"):
        xs = [r["outcome"] in FAIL for r in V if r["cls"] == c]
        k = 5; q = len(xs) // k
        print(f"  {c:6s} VF by fifth of the run:", " ".join(f"{100*sum(xs[i*q:(i+1)*q])/q:5.2f}" for i in range(k)))
    st = json.load(open(f"{d}/{stem}_state.json", encoding="utf-8"))
    aud = st.get("audits") or []
    print("audits:", len(aud), "clean:", sum(1 for a in aud if a.get("clean")), "max n_bits:", max((a.get("n_bits", 0) for a in aud), default=None),
          "programs_used:", st.get("programs_used"))
