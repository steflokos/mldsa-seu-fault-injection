"""Results of a campaign folder: outcome table per class and timing, observer verdicts, timings, Wilson intervals at the
campaign's confidence, the sizing against what was reached, the paired idle/during table, the audits, and the results
index (results/index.csv).

Rates per class exclude INFRA rows and multi-bit rows (classify.in_rates: the observer saw other bits change too, so the
injection was not a single-bit upset; host 3.5.1). The vulnerability factor of a class is
(SDC + DUE_HANG + DUE_CRASH + LATENT) / valid.
Classes sampled at different fractions are reported separately; a pooled rate needs the weights N_c / n_c (manifest counts).
"""
from __future__ import annotations

import csv
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from .classify import FAILURES, OUTCOMES, in_rates, multi_bit
from .sampling import achieved_margin, t_value


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def last_rows(rows: list[dict]) -> list[dict]:
    """One row per target: the last attempt."""
    by = {}
    for r in rows:
        by[r["id"]] = r
    return list(by.values())


def confidence_of(manifest: Optional[dict]) -> float:
    try:
        return float(manifest["config"]["sampling"]["confidence"])
    except (TypeError, KeyError, ValueError):
        return 0.95


def _lenient_k(sub: list[dict]) -> int:
    # lenient: an SDC whose only effect is a different signature that still verifies is not a failure
    # (hedged ML-DSA: any valid signature is a correct output for the verifier)
    return sum(1 for r in sub if r["outcome"] == "SDC" and r.get("sig_verifies") == "1" and r["kinds"] == "SIG_WRONG")


def final_rates(rows: list[dict], manifest: Optional[dict] = None) -> dict:
    """Per class|timing: valid n, failures k, VF strict / lenient with Wilson intervals, the achieved margin."""
    conf = confidence_of(manifest)
    z = t_value(conf)
    counts = (manifest or {}).get("counts", {})
    out = {}
    by: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in last_rows(rows):
        by[(r["cls"], r["timing"])].append(r)
    for (cls, timing), sub in sorted(by.items()):
        mb = sum(1 for r in sub if multi_bit(r))
        c = Counter(r["outcome"] for r in sub if not multi_bit(r))   # the table's columns: multi-bit rows apart
        use = [r for r in sub if in_rates(r)]
        valid = len(use)
        k = sum(1 for r in use if r["outcome"] in FAILURES)
        kl = k - _lenient_k(use)
        lo, hi = wilson(k, valid, z)
        lo2, hi2 = wilson(kl, valid, z)
        N = counts.get(cls, {}).get("host") if timing == "idle" else None  # during: the fault space is infinite
        out[f"{cls}|{timing}"] = {
            "cls": cls, "timing": timing, "n": len(sub), "valid": valid, "k": k, "outcomes": dict(c), "multi_bit": mb,
            "vf": round(k / valid, 5) if valid else None, "ci": [round(lo, 5), round(hi, 5)],
            "vf_lenient": round(kl / valid, 5) if valid else None, "ci_lenient": [round(lo2, 5), round(hi2, 5)],
            "margin": round(achieved_margin(k, valid, N, conf), 5) if valid else None, "confidence": conf}
    return out


def summarize(rows: list[dict], manifest: dict | None = None, state: Optional[dict] = None) -> str:
    conf = confidence_of(manifest)
    pct = f"{conf * 100:g} %"
    fin = final_rates(rows, manifest)
    rows = last_rows(rows)
    out = []
    by_cls: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cls[r["cls"]].append(r)
    out.append("## Outcomes per class\n")
    out.append("| class | timing | n | " + " | ".join(OUTCOMES) +
               f" | multi-bit (left out) | valid | VF ({pct} CI) | VF lenient ({pct} CI) |")
    out.append("|---|---|---|" + "---|" * len(OUTCOMES) + "---|---|---|---|")
    for key, f in fin.items():
        c = f["outcomes"]
        vf = f"{f['vf']:.3f} ({f['ci'][0]:.3f}-{f['ci'][1]:.3f})" if f["valid"] else "-"
        vfl = f"{f['vf_lenient']:.3f} ({f['ci_lenient'][0]:.3f}-{f['ci_lenient'][1]:.3f})" if f["valid"] else "-"
        out.append(f"| {f['cls']} | {f['timing']} | {f['n']} | " + " | ".join(str(c.get(o, 0)) for o in OUTCOMES) +
                   f" | {f.get('multi_bit', 0)} | {f['valid']} | {vf} | {vfl} |")
    out.append("\nINFRA and multi-bit rows (the observer saw other bits of the column change too: not a single-bit "
               "upset) are left out of every rate; the top-up drew a replacement for each.")

    sizing = (manifest or {}).get("sizing")
    if sizing:
        out.append("\n## Sizing: planned against reached\n")
        out.append("| class | mode | timing | N | N used | n planned | n drawn | valid | margin reached (Leveugle, "
                   f"{pct}) | note |")
        out.append("|---|---|---|---|---|---|---|---|---|---|")
        for cls, z in sizing.items():
            tms = ("idle", "during") if z.get("timing") == "both" else (z.get("timing") or "",)
            for tm in tms:
                f = next((v for v in fin.values() if v["cls"] == cls and v["timing"] == tm), None)
                N = z.get("N")
                nu = z.get("N_used")
                nu = nu.get(tm) if isinstance(nu, dict) else nu
                valid = f["valid"] if f else 0
                margin = f"{f['margin']:.4f}" if f and f["margin"] is not None else "-"
                notes = [z.get("note", "")]
                if f and f["valid"] and f["k"] == 0:
                    notes.append(f"0 failures: VF < {3 / f['valid']:.4f} (rule of three, 95 %)")
                cells = [cls, z.get("mode"), tm or "-", f"{N:,}" if isinstance(N, int) else "-",
                         "-" if nu is None else (f"{nu:,}" if isinstance(nu, int) else nu),
                         "-" if z.get("n") is None else f"{z['n']:,}", z.get("n_drawn", "-"), valid, margin,
                         "; ".join(x for x in notes if x)]
                out.append("| " + " | ".join(str(c) for c in cells) + " |")

    paired = [r for r in rows if r.get("pair") not in ("", None)]
    if paired:
        out.append("\n## Paired idle / during (timing \"both\": the same targets at both timings)\n")
        out.append("| class | pairs | fail at both | only idle | only during | neither |")
        out.append("|---|---|---|---|---|---|")
        pairs: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
        for r in paired:
            pairs[(r["cls"], r["pair"])][r["timing"].replace("-late", "")] = r
        for cls in sorted({c for c, _ in pairs}):
            cnt = Counter()
            for (c, _), pr in pairs.items():
                if c != cls or "idle" not in pr or "during" not in pr:
                    continue
                if not (in_rates(pr["idle"]) and in_rates(pr["during"])):
                    continue
                fi, fd = pr["idle"]["outcome"] in FAILURES, pr["during"]["outcome"] in FAILURES
                cnt["both" if fi and fd else "idle" if fi else "during" if fd else "neither"] += 1
            out.append(f"| {cls} | {sum(cnt.values())} | {cnt['both']} | {cnt['idle']} | {cnt['during']} | "
                       f"{cnt['neither']} |")

    obs_rows = [r for r in rows if r.get("obs")]
    if obs_rows:
        out.append("\n## Was the flip seen (observer)\n")
        verdicts = ["SEEN", "SEEN+OTHER", "ELSEWHERE", "NOT_SEEN"]
        out.append("| class | n | " + " | ".join(verdicts) + " | restored after flip-back | still flipped after the burst |")
        out.append("|---|---|" + "---|" * len(verdicts) + "---|---|")
        for cls, rs in sorted(by_cls.items()):
            o = [r for r in rs if r.get("obs")]
            if not o:
                continue
            c = Counter(r["obs"] for r in o)
            rest = [r for r in o if r.get("restored") not in ("", None)]
            pers = [r for r in o if r.get("persisted") not in ("", None)]
            rs_txt = f"{sum(r['restored'] == '1' for r in rest)}/{len(rest)}" if rest else "-"
            ps_txt = f"{sum(r['persisted'] == '1' for r in pers)}/{len(pers)}" if pers else "-"
            out.append(f"| {cls} | {len(o)} | " + " | ".join(str(c[v]) for v in verdicts) + f" | {rs_txt} | {ps_txt} |")
        cross = [r for r in obs_rows if r["obs"] in ("NOT_SEEN", "ELSEWHERE") and r["outcome"] in FAILURES]
        if cross:
            out.append(f"\nNot seen in readback but the design failed (the flip did happen): {len(cross)} "
                       f"(ids {', '.join(r['id'] for r in cross[:20])})")

    sdc = [r for r in rows if r["outcome"] == "SDC"]
    if sdc:
        out.append("\n## SDC detail\n")
        out.append("| class | n | TRANSIENT | PERSISTENT | kinds | faulty signature verifies |")
        out.append("|---|---|---|---|---|---|")
        for cls in sorted({r["cls"] for r in sdc}):
            s = [r for r in sdc if r["cls"] == cls]
            pc = Counter(r["pattern"] for r in s)
            kinds = Counter(k for r in s for k in r["kinds"].split())
            ver = sum(r.get("sig_verifies") == "1" for r in s)
            out.append(f"| {cls} | {len(s)} | {pc['TRANSIENT']} | {pc['PERSISTENT']} | "
                       f"{', '.join(f'{k} {v}' for k, v in kinds.most_common())} | {ver} |")

    rec = Counter(r.get("recovery") or "-" for r in rows)
    out.append("\n## Recovery needed\n")
    out.append(", ".join(f"{k}: {v}" for k, v in rec.most_common()))

    if state and state.get("audits"):
        bad = [a for a in state["audits"] if not a.get("clean", True)]
        out.append("\n## Clean-state audits\n")
        out.append(f"{len(state['audits'])} audits, {len(bad)} found a leftover configuration flip.")
        for a in bad:
            out.append(f"- {a['ts']}: {a['n_bits']} bit(s) {' '.join(a['bits'][:6])}; rows {a['since_rows']}-"
                       f"{a['after_rows']} are suspect; {a.get('left_after_restore', '?')} left after the restore")

    def med(key):
        v = [float(r[key]) for r in rows if r.get(key) not in ("", None)]
        return f"{statistics.median(v):.1f}" if v else "-"
    out.append("\n## Time per fault (median, ms)\n")
    out.append(f"gate {med('t_gate_ms')}, inject {med('t_inject_ms')}, observer reads {med('t_obs_ms')}, "
               f"main burst {med('t_main_ms')}, total {med('t_total_ms')}")
    if manifest:
        out.append("\n## Populations (host / server)\n")
        for cls, c in manifest.get("counts", {}).items():
            out.append(f"- {cls}: {c['host']:,} / {c['server']}")
    return "\n".join(out) + "\n"


def write_summary(folder: Path, rows: list[dict], manifest: dict | None, path: Optional[Path] = None,
                  state: Optional[dict] = None) -> Path:
    p = Path(path) if path else Path(folder) / "summary.md"
    title = (manifest or {}).get("stem") or Path(folder).name
    desc = (manifest or {}).get("config", {}).get("campaign", {}).get("description", "")
    p.write_text(f"# Campaign {title}\n\n" + (f"{desc}\n\n" if desc else "") + summarize(rows, manifest, state),
                 encoding="utf-8")
    return p


INDEX_FIELDS = ["stem", "created", "name", "description", "status", "design_id", "server", "pblock", "seed", "confidence",
                "classes", "valid", "vf", "rows", "folder"]


def update_index(results_dir: Path, store, manifest: dict, rows: list[dict], state: Optional[dict]) -> Path:
    """One line per campaign in results/index.csv (rewritten in place for this campaign's stem)."""
    p = Path(results_dir) / "index.csv"
    fin = final_rates(rows, manifest)
    camp = manifest.get("config", {}).get("campaign", {})
    sizing = manifest.get("sizing", {})
    line = {
        "stem": store.stem or store.dir.name, "created": manifest.get("created", ""), "name": camp.get("name", ""),
        "description": camp.get("description", ""), "status": (state or {}).get("status", ""),
        "design_id": manifest.get("design_id", ""), "server": manifest.get("server", ""),
        "pblock": manifest.get("pblock", ""), "seed": manifest.get("seed", ""), "confidence": confidence_of(manifest),
        "classes": " ".join(f"{c}:{z.get('mode')}:{z.get('timing') or '-'}:{z.get('n')}" for c, z in sizing.items()),
        "valid": " ".join(f"{k}:{v['valid']}" for k, v in fin.items()),
        "vf": " ".join(f"{k}:{v['vf']}" for k, v in fin.items()),
        "rows": len(rows), "folder": str(store.dir),
    }
    old = []
    if p.exists():
        with open(p, newline="", encoding="utf-8") as f:
            old = [r for r in csv.DictReader(f) if r.get("stem") != line["stem"]]
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, INDEX_FIELDS, extrasaction="ignore")
        wr.writeheader()
        for r in sorted(old + [line], key=lambda r: r["stem"]):
            wr.writerow(r)
    return p
