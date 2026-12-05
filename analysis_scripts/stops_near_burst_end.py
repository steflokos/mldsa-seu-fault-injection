# During stops near the end of the burst: main-burst failures and VF by the time left (golden burst minus the
# host stop instant). python -I stops_near_burst_end.py [name of a during campaign folder in data/]
import sys
import csv, glob, json, collections, statistics as st, math

from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
R = (REPO / "data").as_posix()
POOL = REPO / "software" / "host" / "pools" / "pool_42_64x64.json"
G = json.load(open(POOL))["golden"]["fw3 Nov 15 2026 09:52:38|493f6d798d7a98c3"]
STEM = sys.argv[1] if len(sys.argv) > 1 else "campaign_during"
p = glob.glob(f"{R}/{STEM}/*_results.csv")[0]
ALL = list(csv.DictReader(open(p, newline="", encoding="utf-8")))
rows = [r for r in ALL if not (r["obs"] == "SEEN+OTHER" and r["cls"] != "ff")]
OVH = 10580
FAIL = {"SDC", "DUE_HANG", "DUE_CRASH", "LATENT"}


def gold_ms(inp):
    k, ms = inp[1:].split(":")
    c = 0
    for m in ms.split("."):
        e = G[f"{k}:{m}"]
        c += e["sign_cycles"] + e["verify_cycles"] + e["neg_cycles"] + 3 * OVH
    return c / 1e5


for r in rows:
    r["B"] = gold_ms(r["inputs"])
    r["rem"] = r["B"] - float(r["d_ms"])
    r["gate"] = float(r["t_gate_ms"])
    r["main_fail"] = r["outcome"] in ("SDC", "DUE_HANG", "DUE_CRASH")

# 1. does the gate-call duration explain the shift? main-burst failures vs rem - gate
print("main-burst failures: smallest host 'rem' and 'rem - gate' among failing rows (any class)")
mf = [r for r in rows if r["main_fail"]]
print("  min rem", round(min(r["rem"] for r in mf), 3), " p01", round(sorted(r["rem"] for r in mf)[len(mf)//100], 3))
print("  min rem-gate", round(min(r["rem"] - r["gate"] for r in mf), 3), " p01", round(sorted(r["rem"] - r["gate"] for r in mf)[len(mf)//100], 3))
for label, key in (("rem", lambda r: r["rem"]), ("rem-gate", lambda r: r["rem"] - r["gate"])):
    print(f"\n  ff + ess by {label} (ms): main-fail rate, LATENT rate")
    edges = [-99, -1, -0.5, -0.25, 0, 0.25, 0.5, 0.75, 1.0, 1.5, 2, 99]
    for cls in ("ess", "ff"):
        line = []
        for j in range(len(edges) - 1):
            s = [r for r in rows if r["cls"] == cls and edges[j] <= key(r) < edges[j + 1]]
            if s:
                line.append(f"[{edges[j]},{edges[j+1]}): n{len(s)} m{sum(r['main_fail'] for r in s)/len(s):.3f} L{sum(r['outcome']=='LATENT' for r in s)/len(s):.3f}")
        print("   ", cls, "\n      " + "\n      ".join(line))

# 2. share of rows likely after the burst, and VF with/without them
print("\nVF per class: as reported / host rem >= 1.0 ms / >= 1.5 ms / >= 2.0 ms   (share kept)")
for cls in ("ess", "ff", "bram", "lutram"):
    s = [r for r in rows if r["cls"] == cls]
    out = []
    for cut in (-99, 1.0, 1.5, 2.0):
        t = [r for r in s if r["rem"] >= cut]
        k = sum(r["outcome"] in FAIL for r in t)
        kl = sum(r["outcome"] == "LATENT" for r in t)
        out.append(f"{k/len(t):.4f} (n {len(t)}, {len(t)/len(s):.2f}, LAT {kl})")
    print(f"  {cls:7s}", " | ".join(out))
