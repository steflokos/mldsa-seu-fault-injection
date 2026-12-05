"""Checks of the during campaign (host 3.5.3) against the idle campaign.

python -I idle_vs_during.py   (stdlib only; reads data/ and the pool)"""
import csv, glob, json, collections, math, statistics as st

from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
R = (REPO / "data").as_posix()
POOL = REPO / "software" / "host" / "pools" / "pool_42_64x64.json"
G = json.load(open(POOL))["golden"]["fw3 Nov 15 2026 09:52:38|493f6d798d7a98c3"]
FAIL = {"SDC", "DUE_HANG", "DUE_CRASH", "LATENT"}
OVH = 10580
IDLE, NEW = "campaign_idle", "campaign_during"


def raw(stem):
    p = glob.glob(f"{R}/{stem}/*_results.csv")[0]
    return list(csv.DictReader(open(p, newline="", encoding="utf-8")))


def valid(rows):
    return [r for r in rows if r["outcome"] not in ("", "INFRA") and not (r["obs"] == "SEEN+OTHER" and r["cls"] != "ff")
            and not r["timing"].endswith("-late")]


def wilson(k, n, z=1.96):
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0.0, c - h), c + h


def chi2_sf(x, df):
    a, x2 = df / 2, x / 2
    s, t, k = 0.0, 1.0 / a, 0
    while t > 1e-15:
        s += t
        k += 1
        t *= x2 / (a + k)
    return 1 - s * math.exp(-x2 + a * math.log(x2) - math.lgamma(a))


def gold_ms(inp):
    k, ms = inp[1:].split(":")
    return sum(G[f"{k}:{m}"]["sign_cycles"] + G[f"{k}:{m}"]["verify_cycles"] + G[f"{k}:{m}"]["neg_cycles"] + 3 * OVH
               for m in ms.split(".")) / 1e5


def key(r):
    return r["cls"], r["far"].lower(), int(r["word"]), int(r["bit"])


I, N = valid(raw(IDLE)), valid(raw(NEW))
print("valid rows: idle", len(I), "during", len(N))

print("\n1. VF strict, Wilson 95 % (%)")
for c in ("ess", "ff", "bram", "lutram"):
    out = []
    for rows in (I, N):
        s = [r for r in rows if r["cls"] == c]
        v = wilson(sum(r["outcome"] in FAIL for r in s), len(s))
        out.append(f"{v[0]*100:6.2f} ({v[1]*100:.2f}-{v[2]*100:.2f}) n {len(s)}")
    print(f"  {c:7s} idle {out[0]} | during {out[1]}")

print("\n2. drift: chi-square over run-order quartiles of the failures")
for nm, rows in (("idle", I), ("new during", N)):
    for c in ("ess", "ff", "bram", "lutram"):
        s = [r for r in rows if r["cls"] == c]
        q = len(s) // 4
        parts = [s[i * q:(i + 1) * q] if i < 3 else s[3 * q:] for i in range(4)]
        k = [sum(r["outcome"] in FAIL for r in p) for p in parts]
        n = [len(p) for p in parts]
        K, Nn = sum(k), sum(n)
        if K == 0:
            continue
        x = sum((k[i] - n[i] * K / Nn) ** 2 / (n[i] * K / Nn * (1 - K / Nn)) for i in range(4))
        print(f"  {nm:10s} {c:7s} k per quartile {k}  chi2 {x:5.2f}  p {chi2_sf(x, 3):.3f}")

print("\n3. the new-during ff quartile pattern on the same bits at idle (is it the bits or the time?)")
idx = {key(r): r for r in I}
s = [r for r in N if r["cls"] == "ff"]
q = len(s) // 4
for i in range(4):
    part = s[i * q:(i + 1) * q] if i < 3 else s[3 * q:]
    pi = [idx[key(r)] for r in part if key(r) in idx]
    print(f"  Q{i+1}: during {sum(r['outcome'] in FAIL for r in part)/len(part)*100:5.2f} % of {len(part)}"
          f"   same bits at idle {sum(r['outcome'] in FAIL for r in pi)/max(1,len(pi))*100:5.2f} % of {len(pi)}")
print("  temperature by quartile (all classes, new during):")
s = N
q = len(s) // 4
for i in range(4):
    part = s[i * q:(i + 1) * q] if i < 3 else s[3 * q:]
    t = [float(r["temp_c"]) for r in part if r.get("temp_c")]
    print(f"   Q{i+1}: median {st.median(t):.1f} C (n {len(t)})" if t else f"   Q{i+1}: no temp")

print("\n4. ess: idle-only failures and where the during stop came (fraction of the golden burst)")
for c in ("ess",):
    pos = collections.defaultdict(list)
    dn = {key(r): r for r in N if r["cls"] == c}
    for r in I:
        if r["cls"] != c or key(r) not in dn:
            continue
        d = dn[key(r)]
        fi, fd = r["outcome"] in FAIL, d["outcome"] in FAIL
        cat = "both" if fi and fd else "idle only" if fi else "during only" if fd else "neither"
        pos[cat].append(float(d["d_ms"]) / gold_ms(d["inputs"]))
    for cat, v in pos.items():
        v.sort()
        print(f"  {cat:11s} n {len(v):5d}  stop position quartiles {[round(v[int(len(v)*f)], 3) for f in (0.25, 0.5, 0.75)]}")
    # failure rate by stop position decile, among pairs that fail at idle
    print("  P(during fails | idle fails) by stop position:")
    edges = [0, 0.2, 0.4, 0.6, 0.8, 1.0]
    for j in range(5):
        a = [x for x in pos["both"] if edges[j] <= x < edges[j + 1]]
        b = [x for x in pos["idle only"] if edges[j] <= x < edges[j + 1]]
        if a or b:
            print(f"    [{edges[j]:.1f},{edges[j+1]:.1f}) {len(a)/(len(a)+len(b)):.3f} of {len(a)+len(b)}")

print("\n5. multi-bit (SEEN+OTHER) ess bits: the same at both timings?")
mb = lambda rows: {key(r) for r in rows if r["cls"] == "ess" and r["obs"] == "SEEN+OTHER"}  # noqa: E731
mi, mn = mb(raw(IDLE)), mb(raw(NEW))
print(f"  idle {len(mi)}  during {len(mn)}  same bits {mi == mn}")

print("\n6. outcome split per class (new during) and per kind")
for c in ("ess", "ff", "bram", "lutram"):
    s = [r for r in N if r["cls"] == c]
    print(f"  {c:7s} {dict(collections.Counter(r['outcome'] for r in s))}")

print("\n7. programming / frame recoveries and the bits behind them")
for nm, rows in (("idle", raw(IDLE)), ("during", raw(NEW))):
    pr = [(r["id"], r["far"], r["word"], r["bit"], r["outcome"]) for r in rows if r.get("recovery") == "program"]
    print(f"  {nm}: program {pr}")
