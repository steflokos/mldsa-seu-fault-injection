"""Deployment failure rates from the campaign results: an explainable calculator (scenarios/README.md).

A scenario is a deployment: an environment, a number of devices, an operating profile, a repair regime and a failure
definition. Its failure rate is Eq. 2.1 of the thesis, summed over the classes c of the accelerator and the particle
components p of the environment:

    lambda_fail = devices * sum_c  N_c * f_c * P_meet,c * sum_p r_p,c          [failures / h]

    r_p,c     upset rate of one bit of class c from component p [1/h] (scenarios/inputs.toml):
                sigma_flux    cross-section [cm2/bit] x 13 n/cm2/h (JESD89A, New York) x environment factor
                fit_per_mb    FIT/Mb x 1e-15 x environment factor
                per_bit_day   upsets/bit/day / 24 x environment factor (orbit estimates)
              ff and lutram have no vendor data: they are the ess rate times a stated ratio with a range
    N_c       bits of class c: the campaign manifest's population, else the fallback in inputs.toml
    f_c       failure fraction: measured (k / valid of a campaign, Wilson interval at the campaign's confidence,
              last attempt per target, INFRA excluded: the same rows and interval as the host's summary), a prior, or
              1 (an upper bound). Flip-flops mix the two timings by the duty d: f_ff = d f_during + (1 - d) f_idle
    P_meet    persistent classes only: the chance that an upset meets an operation before the repair removes it,
              1 - exp(-ops_per_hour * residence), residence = half the scrub or power-cycle period; 1 without a rate

Every value is carried as mid with a low-high envelope (the products of the bounds; not a confidence interval). Every
number in the report says where it came from; a missing input is listed and its term left out (the result is then a
lower bound), never guessed. Nothing here talks to the board.

    .venv\\Scripts\\python.exe -m mldsafi.rates scenarios\\scenarios.toml [--only A1,D1] [--measure idle=<folder>]
                                                                        [--vf ess=idle:ess|idle] [--out <dir>]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .classify import FAILURES, in_rates, multi_bit
from .sampling import t_value
from .stats import confidence_of, last_rows, wilson

CLASSES = ("ess", "ff", "lutram", "bram")
VF_KEYS = ("ess", "lutram", "bram", "ff_idle", "ff_during")
HOURS_PER_YEAR = 8766.0
SBU_WARN = 0.01      # expected coexisting persistent upsets per device above which the single-upset model is doubtful


@dataclass(frozen=True)
class Val:
    """A non-negative quantity with a low-high envelope."""
    mid: float
    lo: float
    hi: float

    @staticmethod
    def exact(x: float) -> "Val":
        return Val(float(x), float(x), float(x))

    def _o(self, o) -> "Val":
        return o if isinstance(o, Val) else Val.exact(o)

    def __mul__(self, o) -> "Val":
        o = self._o(o)
        return Val(self.mid * o.mid, self.lo * o.lo, self.hi * o.hi)

    __rmul__ = __mul__

    def __add__(self, o) -> "Val":
        o = self._o(o)
        return Val(self.mid + o.mid, self.lo + o.lo, self.hi + o.hi)

    __radd__ = __add__

    def map(self, fn: Callable[[float], float]) -> "Val":
        """A monotonically increasing function of the value."""
        return Val(fn(self.mid), fn(self.lo), fn(self.hi))

    def inverse(self) -> "Val":
        inv = lambda x: math.inf if x == 0 else 1.0 / x  # noqa: E731
        return Val(inv(self.mid), inv(self.hi), inv(self.lo))

    def to_json(self) -> dict:
        return {"mid": self.mid, "lo": self.lo, "hi": self.hi}


def rel_val(value: float, rel=(0.0, 0.0)) -> Val:
    return Val(value, value * (1 + rel[0]), value * (1 + rel[1]))


def factor_val(x) -> Val:
    if isinstance(x, (list, tuple)):
        mid, lo, hi = (float(v) for v in x)
        return Val(mid, lo, hi)
    return Val.exact(float(x))


# ---------------------------------------------------------------------------------------------------------------------
# Failure definitions: which result rows count as a failure (results.csv of fi.py campaign; classify.py)

def _kinds(r: dict) -> set[str]:
    return set((r.get("kinds") or "").split())


def _benign(r: dict) -> bool:
    # a different signature that still verifies (hedged ML-DSA: a correct output for any verifier); as stats._lenient_k
    return r["outcome"] == "SDC" and r.get("sig_verifies") == "1" and r.get("kinds") == "SIG_WRONG"


FAILURE_DEFS: dict[str, tuple[str, Callable[[dict], bool]]] = {
    "strict": ("any failure: SDC + DUE_HANG + DUE_CRASH + LATENT (the host's VF)",
               lambda r: r["outcome"] in FAILURES),
    "lenient": ("strict, without SDCs whose only effect is a different signature that still verifies (VF lenient)",
                lambda r: r["outcome"] in FAILURES and not _benign(r)),
    "sdc": ("silent data corruption only (integrity)",
            lambda r: r["outcome"] == "SDC"),
    "sdc_lenient": ("SDC without the different-but-valid signatures",
                    lambda r: r["outcome"] == "SDC" and not _benign(r)),
    "due": ("detected unrecoverable errors: DUE_HANG + DUE_CRASH (availability)",
            lambda r: r["outcome"] in ("DUE_HANG", "DUE_CRASH")),
    "false_accept": ("a verification accepted a signature it must reject (VER_FALSE_ACCEPT; security)",
                     lambda r: r["outcome"] == "SDC" and "VER_FALSE_ACCEPT" in _kinds(r)),
    "false_reject": ("a verification rejected a valid signature (VER_FALSE_REJECT; availability)",
                     lambda r: r["outcome"] == "SDC" and "VER_FALSE_REJECT" in _kinds(r)),
    "invalid_signature": ("a wrong signature that does not verify (SIG_WRONG, sig_verifies 0)",
                          lambda r: r["outcome"] == "SDC" and "SIG_WRONG" in _kinds(r) and r.get("sig_verifies") != "1"),
}


# ---------------------------------------------------------------------------------------------------------------------
# Campaign folders

class Campaign:
    """A folder written by `fi.py campaign` (<stem>_manifest.json, <stem>_results.csv) or a pilot (manifest.json,
    results.csv). Only reads."""

    def __init__(self, alias: str, folder: Path):
        self.alias, self.folder = alias, Path(folder)
        man = sorted(self.folder.glob("*_manifest.json")) or sorted(self.folder.glob("manifest.json"))
        res = sorted(self.folder.glob("*_results.csv")) or sorted(self.folder.glob("results.csv"))
        if not man or not res:
            raise ValueError(f"measurement {alias}: {self.folder} has no manifest and results (a fi.py campaign folder?)")
        self.manifest = json.loads(man[0].read_text(encoding="utf-8"))
        with open(res[0], newline="", encoding="utf-8") as f:
            self.rows = last_rows(list(csv.DictReader(f)))
        self.name = self.manifest.get("stem") or self.folder.name
        self.confidence = confidence_of(self.manifest)
        self.z = t_value(self.confidence)

    def population(self, cls: str) -> Optional[int]:
        n = self.manifest.get("counts", {}).get(cls, {}).get("host")
        return int(n) if isinstance(n, (int, float)) else None

    def workload(self) -> dict:
        w = (self.manifest.get("config") or {}).get("workload", {})
        return {k: w[k] for k in ("signs", "verifies", "negatives", "rounds", "ops", "order") if k in w}

    def fraction(self, cls: str, timing: str, failure: str) -> tuple[Val, dict]:
        sub = [r for r in self.rows if r.get("cls") == cls and r.get("timing") == timing]
        late = sum(1 for r in self.rows if r.get("cls") == cls and r.get("timing") == f"{timing}-late")
        valid = [r for r in sub if in_rates(r)]   # INFRA and multi-bit rows left out (classify.in_rates)
        if not valid:
            raise ValueError(f"measurement {self.alias} ({self.name}): no valid rows for {cls}|{timing}")
        k = sum(1 for r in valid if FAILURE_DEFS[failure][1](r))
        lo, hi = wilson(k, len(valid), self.z)
        mb = sum(1 for r in sub if multi_bit(r))
        info = {"k": k, "valid": len(valid), "infra": len(sub) - len(valid) - mb, "multi_bit": mb, "late": late,
                "confidence": self.confidence}
        final = self.manifest.get("final", {}).get(f"{cls}|{timing}")
        field = {"strict": "vf", "lenient": "vf_lenient"}.get(failure)
        if final and field and final.get(field) is not None and abs(final[field] - k / len(valid)) > 1e-4:
            info["mismatch"] = f"the manifest's final {field} is {final[field]}, recomputed {k / len(valid):.5f}"
        return Val(k / len(valid), lo, hi), info


# ---------------------------------------------------------------------------------------------------------------------
# Inputs and scenario cards

def load_toml(p: Path) -> dict:
    with open(p, "rb") as f:
        return tomllib.load(f)


def scenario_cards(cfg: dict) -> dict[str, dict]:
    """The cards with `base` resolved (the keys of the card replace those of its base)."""
    raw = cfg.get("scenario", {})
    out: dict[str, dict] = {}

    def resolve(name: str, seen: tuple = ()) -> dict:
        if name in out:
            return out[name]
        if name not in raw:
            raise ValueError(f"scenario {seen[-1] if seen else name}: base {name} does not exist")
        if name in seen:
            raise ValueError(f"scenario {name}: circular base")
        card = dict(raw[name])
        base = card.pop("base", None)
        merged = {**resolve(base, seen + (name,)), **card} if base else card
        merged.pop("base", None)
        out[name] = merged
        return merged

    for n in raw:
        resolve(n)
    return {n: out[n] for n in raw}


class Context:
    def __init__(self, cfg: dict, inputs: dict, base_dir: Path, campaigns: dict[str, Campaign]):
        self.cfg, self.inputs, self.base_dir, self.campaigns = cfg, inputs, base_dir, campaigns
        self.calc = cfg.get("calculator", {})
        self.priors = cfg.get("priors", {})

    @classmethod
    def from_files(cls, scenarios: Path, measure: Optional[dict] = None, vf: Optional[dict] = None) -> "Context":
        scenarios = Path(scenarios)
        cfg = load_toml(scenarios)
        base = scenarios.resolve().parent
        inputs = load_toml(base / cfg.get("calculator", {}).get("inputs", "inputs.toml"))
        if vf:
            cfg.setdefault("vf", {}).update(vf)
        folders = {**cfg.get("measurements", {}), **(measure or {})}
        campaigns = {a: Campaign(a, (base / p) if not Path(p).is_absolute() else Path(p)) for a, p in folders.items()}
        return cls(cfg, inputs, base, campaigns)


def resolve_vf(spec, failure: str, ctx: Context) -> tuple[Val, dict]:
    """A failure fraction from its source: 'bound', 'prior:<name>', a number, or '<alias>:<class>|<timing>'."""
    if isinstance(spec, (int, float)):
        return Val.exact(spec), {"kind": "fixed", "text": f"{spec:g}, given in the scenarios file"}
    spec = str(spec).strip()
    if spec == "bound":
        return Val.exact(1.0), {"kind": "bound", "text": "1: every upset counts (the upset rate, an upper bound)"}
    if spec.startswith("prior:"):
        name = spec.split(":", 1)[1]
        p = ctx.priors.get(name)
        if p is None:
            raise ValueError(f"vf {spec}: no [priors.{name}]")
        return Val(p["value"], p.get("low", p["value"]), p.get("high", p["value"])), {
            "kind": "prior", "text": f"prior {name}: {p.get('source', '')}"}
    if ":" in spec and "|" in spec:
        alias, key = spec.split(":", 1)
        cls, timing = key.split("|", 1)
        camp = ctx.campaigns.get(alias)
        if camp is None:
            raise ValueError(f"vf {spec}: no measurement {alias!r} (add it under [measurements] or --measure)")
        v, info = camp.fraction(cls, timing, failure)
        info.update(kind="measured", alias=alias, campaign=camp.name, key=key, workload=camp.workload(),
                    text=f"{camp.name} ({alias}), {key}: {info['k']} of {info['valid']} {failure} "
                         f"(Wilson {camp.confidence:.0%}: {v.lo:.4f}-{v.hi:.4f})")
        return v, info
    try:
        return resolve_vf(float(spec), failure, ctx)
    except ValueError:
        raise ValueError(f"vf {spec!r}: not 'bound', 'prior:<name>', a number or '<alias>:<class>|<timing>'") from None


def per_bit_terms(env_name: str, ctx: Context) -> tuple[dict[str, list[dict]], list[str]]:
    """Per class, the upset rate of one bit from each component of the environment, with how it was computed."""
    inp = ctx.inputs
    env = inp["environment"].get(env_name)
    if env is None:
        raise ValueError(f"environment {env_name!r} is not in inputs.toml")
    flux = float(inp["reference"]["neutron_flux"])
    terms: dict[str, list[dict]] = {c: [] for c in CLASSES}
    missing: list[str] = []
    base_classes = [c for c in CLASSES if "derive" not in inp["class"].get(c, {})]
    for comp_name, fac in env.get("factors", {}).items():
        comp = inp["component"].get(comp_name)
        if comp is None:
            raise ValueError(f"environment {env_name}: component {comp_name!r} is not in inputs.toml")
        F = factor_val(fac)
        for cls in base_classes:
            e = comp.get(cls)
            if not isinstance(e, dict) or e.get("value") in (None, "TBD"):
                missing.append(f"{comp_name} ({comp.get('label', '')}): no per-bit rate for {cls}")
                continue
            v = rel_val(float(e["value"]), e.get("rel", (0.0, 0.0)))
            kind = comp["kind"]
            if kind == "sigma_flux":
                r = v * flux * F
                how = f"{e['value']:.3g} cm2/bit x {flux:g} n/cm2/h x {F.mid:g}"
            elif kind == "fit_per_mb":
                r = v * 1e-15 * F
                how = f"{e['value']:g} FIT/Mb x 1e-15 x {F.mid:g}"
            elif kind == "per_bit_day":
                r = v * (1 / 24) * F
                how = f"{e['value']:.3g} /bit/day / 24 x {F.mid:g}"
            else:
                raise ValueError(f"component {comp_name}: unknown kind {kind!r}")
            terms[cls].append({"component": comp_name, "label": comp.get("label", ""), "rate": r, "how": how,
                               "status": e.get("status", ""), "source": e.get("source", "")})
    for cls in CLASSES:
        d = inp["class"].get(cls, {}).get("derive")
        if not d:
            continue
        ratio = Val(d["ratio"], d.get("low", d["ratio"]), d.get("high", d["ratio"]))
        for t in terms[d["from"]]:
            terms[cls].append({**t, "rate": t["rate"] * ratio,
                               "how": f"({t['how']}) x {ratio.mid:g} [{ratio.lo:g}-{ratio.hi:g}] ({d['from']} ratio)",
                               "status": d.get("status", "assumption"), "source": d.get("source", "")})
    return terms, missing


def population(cls: str, vf_info: dict[str, dict], ctx: Context) -> tuple[int, str]:
    keys = ("ff_idle", "ff_during") if cls == "ff" else (cls,)
    camps = [ctx.campaigns[vf_info[k]["alias"]] for k in keys if vf_info[k].get("kind") == "measured"]
    camps += list(ctx.campaigns.values())
    n, src = None, ""
    for c in camps:
        n = c.population(cls)
        if n is not None:
            src = f"manifest of {c.name}"
            break
    if n is None:
        n = int(ctx.inputs["populations"][cls])
        src = ctx.inputs["populations"].get("source", "inputs.toml [populations]")
    adj = ctx.cfg.get("adjust", {}).get(cls)
    if adj:
        n += int(adj["delta"])
        src += f"; {adj['delta']:+,} ({adj.get('why', '')})"
    return n, src


def residence(card: dict) -> tuple[Optional[float], str]:
    """How long a persistent upset stays, on average [h], and the explanation."""
    rep = card.get("repair") or {"kind": "none"}
    kind = rep.get("kind", "none")
    if kind == "scrub":
        p = float(rep["period_s"])
        return p / 3600 / 2, f"scrubbed every {p * 1e3:g} ms (SEM IP scan): an upset stays half a scan, {p / 2 * 1e3:g} ms"
    if kind == "power_cycle":
        p = float(rep["period_h"])
        return p / 2, f"reconfigured every {fmt_dur(p)}: an upset stays half a period, {fmt_dur(p / 2)}"
    if kind == "none":
        m = card.get("mission_hours")
        return (float(m) / 2 if m else None), "never repaired: an upset stays until the end of the mission (half of it)"
    raise ValueError(f"repair kind {kind!r}: scrub, power_cycle or none")


# ---------------------------------------------------------------------------------------------------------------------
# One scenario

def compute(name: str, card: dict, ctx: Context, failure: Optional[str] = None) -> dict:
    failure = failure or card.get("failure") or ctx.calc.get("failure", "strict")
    if failure not in FAILURE_DEFS:
        raise ValueError(f"scenario {name}: failure {failure!r} is not one of {', '.join(FAILURE_DEFS)}")
    if "environment" not in card:
        raise ValueError(f"scenario {name}: environment is missing")
    notes: list[str] = []
    terms, missing = per_bit_terms(card["environment"], ctx)
    specs = {**ctx.cfg.get("vf", {}), **card.get("vf", {})}
    vf, vf_info = {}, {}
    for key in VF_KEYS:
        vf[key], vf_info[key] = resolve_vf(specs.get(key, "bound"), failure, ctx)
        if vf_info[key].get("mismatch"):
            notes.append(f"{key}: {vf_info[key]['mismatch']}")
    duty = float(card.get("duty", 0.0))
    if not 0.0 <= duty <= 1.0:
        raise ValueError(f"scenario {name}: duty must be between 0 and 1")
    f = {"ess": vf["ess"], "lutram": vf["lutram"], "bram": vf["bram"],
         "ff": vf["ff_during"] * duty + vf["ff_idle"] * (1 - duty)}
    devices = int(card.get("devices", 1))
    mission_h = float(card["mission_hours"]) if card.get("mission_hours") else None
    ops = float(card["ops_per_hour"]) if card.get("ops_per_hour") else None
    res_h, res_text = residence(card)
    if ops and res_h:
        p_meet = 1 - math.exp(-ops * res_h)
        meet_text = (f"1 - exp(-{ops:g} ops/h x {fmt_dur(res_h)}) = {p_meet:.4g} "
                     f"({ops * res_h:.3g} operations meet an upset on average)")
    else:
        p_meet = 1.0
        meet_text = "1 (no operation rate given: every persistent upset is assumed to meet an operation)"

    classes = []
    for cls in CLASSES:
        n, n_src = population(cls, vf_info, ctx)
        per_bit = sum((t["rate"] for t in terms[cls]), Val.exact(0.0))
        upsets = per_bit * n
        persistent = bool(ctx.inputs["class"].get(cls, {}).get("persistent", False))
        meet = p_meet if persistent else 1.0
        fail = upsets * f[cls] * meet
        classes.append({"cls": cls, "label": ctx.inputs["class"].get(cls, {}).get("label", cls), "N": n,
                        "N_source": n_src, "terms": terms[cls], "per_bit": per_bit, "upsets": upsets,
                        "f": f[cls], "persistent": persistent, "p_meet": meet, "fail": fail})
    lam = sum((c["fail"] for c in classes), Val.exact(0.0))
    upsets_all = sum((c["upsets"] for c in classes), Val.exact(0.0))
    for c in classes:
        c["share"] = c["fail"].mid / lam.mid if lam.mid else 0.0

    out = {"name": name, "title": card.get("title", name), "use": card.get("use", ""), "card": card,
           "failure": failure, "failure_text": FAILURE_DEFS[failure][0], "environment": card["environment"],
           "env": ctx.inputs["environment"][card["environment"]], "devices": devices, "duty": duty,
           "ops_per_hour": ops, "mission_hours": mission_h, "residence_h": res_h, "residence_text": res_text,
           "p_meet": p_meet, "meet_text": meet_text, "vf": vf, "vf_info": vf_info, "classes": classes,
           "missing": missing, "notes": notes}
    out["upsets_fit"] = upsets_all * 1e9
    out["fit"] = lam * 1e9
    out["fleet_fit"] = lam * devices * 1e9
    out["mttf_h"] = lam.inverse()
    out["fleet_mttf_h"] = (lam * devices).inverse()
    if mission_h:
        out["p_mission"] = (lam * mission_h).map(lambda x: 1 - math.exp(-x))
        out["fleet_events"] = lam * devices * mission_h
        out["p_fleet_mission"] = out["fleet_events"].map(lambda x: 1 - math.exp(-x))
    if ops:
        out["per_1e9_ops"] = lam * (1e9 / ops)
        if res_h:
            out["ops_per_upset"] = ops * res_h
    if card.get("use_window_s"):
        w_h = float(card["use_window_s"]) / 3600
        f_use = {**f, "ff": vf["ff_during"]}
        per_h = sum((c["upsets"] * f_use[c["cls"]] for c in classes), Val.exact(0.0))
        out["use_window_s"] = float(card["use_window_s"])
        out["p_use"] = per_h * w_h
    tgt = card.get("target")
    if tgt:
        out["target"] = tgt
        out["target_ratio"] = out["fit"] * (1 / float(tgt["fit"]))
    pers = sum((c["upsets"] for c in classes if c["persistent"]), Val.exact(0.0))
    if res_h:
        out["coexisting"] = pers * res_h
        if out["coexisting"].hi > SBU_WARN:
            notes.append(f"single-upset model: {out['coexisting'].hi:.3g} persistent upsets per device can coexist "
                         f"within one residence ({fmt_dur(res_h)}); the campaigns inject one at a time")
    _checks(out, card, ctx)
    kinds = {i["kind"] for i in vf_info.values()}
    out["status"] = ("incomplete" if missing else "placeholder f" if kinds - {"measured"} else "measured")
    return out


def _checks(out: dict, card: dict, ctx: Context) -> None:
    notes, failure, info = out["notes"], out["failure"], out["vf_info"]
    wl = card.get("workload")
    d = info["ff_during"]
    if d.get("kind") == "measured" and wl in ("verify", "sign"):
        w = d.get("workload", {})
        other = "signs" if wl == "verify" else "verifies"
        if w.get(other):
            notes.append(f"the scenario {wl}s only, but f_ff_during comes from a workload of {w.get('signs', 0)} "
                         f"signs and {w.get('verifies', 0)} verifies ({d['campaign']}): a {wl}-only run would fit it")
    if failure in ("false_accept",):
        used = [i for i in info.values() if i.get("kind") == "measured"]
        if used and not any(i.get("workload", {}).get("negatives") for i in used):
            notes.append("false accepts cannot occur in this workload (it verifies valid signatures only; the "
                         "negative verify was dropped on 2026-11-17): f = 0 is not evidence")
    if failure != "strict" and any(i.get("kind") in ("prior", "bound", "fixed") for i in info.values()):
        notes.append(f"a placeholder f does not distinguish failure definitions: '{failure}' equals 'strict' there")


# ---------------------------------------------------------------------------------------------------------------------
# Report

def fmt(x: float) -> str:
    if x is None:
        return "-"
    if x == math.inf:
        return "inf"
    if x == 0:
        return "0"
    a = abs(x)
    if a >= 1e7 or a < 1e-3:
        s = f"{x:.3g}"
        if "e" not in s:
            return s
        m, e = s.split("e")
        return f"{m}e{int(e)}"
    if a >= 100:
        return f"{float(f'{x:.4g}'):,.0f}"
    return f"{x:.3g}"


def fmt_dur(h: Optional[float]) -> str:
    if h is None:
        return "-"
    if h == math.inf:
        return "never"
    if h < 1 / 60:
        return f"{h * 3600:.3g} s"
    if h < 2:
        return f"{h * 60:.3g} min"
    if h < 48:
        return f"{h:.3g} h"
    if h < 2 * HOURS_PER_YEAR:
        return f"{h / 24:.3g} days"
    return f"{fmt(h / HOURS_PER_YEAR)} years"


def rng(v: Val, f: Callable = fmt) -> str:
    if math.isclose(v.lo, v.hi, rel_tol=1e-9, abs_tol=0.0):
        return f(v.mid)
    return f"{f(v.mid)} ({f(v.lo)} to {f(v.hi)})"


def rng_dur(v: Val) -> str:
    # an inverse quantity: lo/hi already swapped by Val.inverse
    if math.isclose(v.lo, v.hi, rel_tol=1e-9):
        return fmt_dur(v.mid)
    return f"{fmt_dur(v.mid)} ({fmt_dur(v.lo)} to {fmt_dur(v.hi)})"


def render(results: list[dict], also: dict[str, list[dict]], ctx: Context, scenarios_path: Path) -> str:
    from . import __version__
    o = ["# Deployment failure rates", "",
         f"Written {time.strftime('%Y-%m-%d %H:%M')} by mldsafi.rates (host {__version__}). "
         f"Scenarios `{scenarios_path.name}`, inputs `{ctx.calc.get('inputs', 'inputs.toml')}`. "
         "Method: `scenarios/README.md` and the thesis, Chapter 5. Values are mid (low to high): the envelope of the "
         "input ranges, not a confidence interval.", ""]
    if ctx.campaigns:
        o.append("Measurements: " + "; ".join(f"`{a}` = {c.name} ({len(c.rows):,} targets)" for a, c in ctx.campaigns.items()))
    else:
        o.append("Measurements: none. **Every failure fraction is a placeholder (prior or bound).**")
    o += ["", "## Summary", "",
          "| scenario | environment | devices | failure FIT per device | fleet MTTF | P(any device fails) over the "
          "mission | x target | status |", "|---|---|---|---|---|---|---|---|"]
    for r in results:
        tg = f"{rng(r['target_ratio'])}x" if r.get("target_ratio") else "-"
        pm = rng(r["p_fleet_mission"]) if r.get("p_fleet_mission") else "-"
        o.append(f"| {r['name']} {r['title']} | {r['env']['label']} | {r['devices']:,} | {rng(r['fit'])} | "
                 f"{rng_dur(r['fleet_mttf_h'])} | {pm} | {tg} | {r['status']} |")
    for r in results:
        o += ["", *render_one(r, also.get(r["name"], []))]
    return "\n".join(o) + "\n"


def render_one(r: dict, also: list[dict]) -> list[str]:
    card, env = r["card"], r["env"]
    o = [f"## {r['name']}: {r['title']}", ""]
    if r["use"]:
        o.append(f"Use: {r['use']}.")
    o += [f"Environment `{r['environment']}`: {env['label']} [{env.get('status', '')}]. {env.get('source', '')}", "",
          f"Devices {r['devices']:,}; mission {fmt(r['mission_hours']) + ' powered h' if r['mission_hours'] else '-'}; "
          f"duty {r['duty']:g}; "
          f"operations {fmt(r['ops_per_hour']) if r['ops_per_hour'] else '-'} per hour. "
          f"Repair: {r['residence_text']}. Failure: **{r['failure']}**, {r['failure_text']}.", "",
          f"Status: **{r['status']}**.", ""]

    o += ["### 1. Upset rate of one bit", "", "| class | component | per bit (1/h) | how | status |",
          "|---|---|---|---|---|"]
    for c in r["classes"]:
        for t in c["terms"]:
            o.append(f"| {c['cls']} | {t['component']} | {rng(t['rate'])} | {t['how']} | {t['status']} |")
    srcs: dict[str, list[str]] = {}
    for c in r["classes"]:
        for t in c["terms"]:
            if t["source"]:
                srcs.setdefault(t["source"], []).append(f"{c['cls']}/{t['component']}")
    o += [""] + [f"- {', '.join(k)}: {s}" for s, k in srcs.items()]

    o += ["", "### 2. Upsets of the accelerator, one device", "",
          "| class | bits N | per bit (1/h) | upsets (FIT) | mean time between upsets | N from |",
          "|---|---|---|---|---|---|"]
    for c in r["classes"]:
        o.append(f"| {c['cls']} | {c['N']:,} | {rng(c['per_bit'])} | {rng(c['upsets'] * 1e9)} | "
                 f"{rng_dur(c['upsets'].inverse())} | {c['N_source']} |")
    o.append(f"| all | | | {rng(r['upsets_fit'])} | {rng_dur((r['upsets_fit'] * 1e-9).inverse())} | |")

    o += ["", "### 3. Failure fraction f", "", "| class | f | source |", "|---|---|---|"]
    vi = r["vf_info"]
    for key in ("ess", "lutram", "bram", "ff_idle", "ff_during"):
        o.append(f"| {key} | {rng(r['vf'][key])} | {vi[key]['text']} |")
    ff = next(c for c in r["classes"] if c["cls"] == "ff")
    d = r["duty"]
    o.append(f"| ff (mixed) | {rng(ff['f'])} | d f_during + (1 - d) f_idle = {d:g} x {r['vf']['ff_during'].mid:.4g} "
             f"+ {1 - d:g} x {r['vf']['ff_idle'].mid:.4g} |")
    o += ["", f"Persistent classes (ess, lutram, bram) meet an operation before the repair with P_meet = "
              f"{r['meet_text']}."]

    o += ["", "### 4. Failure rate", "",
          "| class | upsets (FIT) | x f | x P_meet | = failures (FIT) | share |", "|---|---|---|---|---|---|"]
    for c in r["classes"]:
        o.append(f"| {c['cls']} | {rng(c['upsets'] * 1e9)} | {rng(c['f'])} | {c['p_meet']:.4g} | "
                 f"{rng(c['fail'] * 1e9)} | {c['share']:.1%} |")
    o += ["", f"- **Per device: {rng(r['fit'])} FIT**, mean time to failure {rng_dur(r['mttf_h'])}.",
          f"- Fleet of {r['devices']:,}: {rng(r['fleet_fit'])} FIT, mean time to failure {rng_dur(r['fleet_mttf_h'])}."]
    if r.get("p_mission"):
        o.append(f"- Over the mission ({fmt_dur(r['mission_hours'])}): P(a device fails) {rng(r['p_mission'])}; "
                 f"fleet failures expected {rng(r['fleet_events'])}, P(at least one) {rng(r['p_fleet_mission'])}.")
    if r.get("per_1e9_ops"):
        o.append(f"- Per 10^9 operations: {rng(r['per_1e9_ops'])} failures.")
    if r.get("ops_per_upset") is not None:
        o.append(f"- A persistent upset meets {fmt(r['ops_per_upset'])} operations on average before the repair "
                 "removes it: with a persistent failure, that many wrong outputs or refusals from one upset.")
    if r.get("p_use"):
        o.append(f"- Per use (exposure {r['use_window_s']:g} s, flip-flops at the during fraction): "
                 f"P(failure) {rng(r['p_use'])}.")
    if r.get("target_ratio"):
        o.append(f"- Target: {r['target']['label']}. The device's rate is {rng(r['target_ratio'])} times "
                 f"{r['target']['fit']:g} FIT.")
    if r.get("coexisting"):
        o.append(f"- Single-upset check: {rng(r['coexisting'])} persistent upsets per device within one residence.")
    lam = r["fit"].mid
    o += ["", "Trace (mid values): lambda = " + " + ".join(
        f"{c['cls']} {c['N']:,} x {c['per_bit'].mid:.3g}/h x {c['f'].mid:.3g} x {c['p_meet']:.3g}"
        for c in r["classes"]) + f" = {fmt(lam)} FIT per device, x {r['devices']:,} devices."]
    if also:
        same = " (with placeholder fractions they equal the headline)" if r["status"] != "measured" else ""
        o += ["", f"Other failure definitions{same}:", "", "| failure | FIT per device | fleet MTTF |", "|---|---|---|"]
        for a in also:
            o.append(f"| {a['failure']} ({a['failure_text']}) | {rng(a['fit'])} | {rng_dur(a['fleet_mttf_h'])} |")
    if r["missing"] or r["notes"]:
        o += ["", "Checks:"]
        o += [f"- MISSING (term left out, the result is a lower bound): {m}" for m in r["missing"]]
        o += [f"- {n}" for n in r["notes"]]
    return o


def to_json(results: list[dict], also: dict[str, list[dict]]) -> list[dict]:
    def conv(x):
        if isinstance(x, Val):
            return x.to_json()
        if isinstance(x, dict):
            return {k: conv(v) for k, v in x.items()}
        if isinstance(x, list):
            return [conv(v) for v in x]
        if isinstance(x, float) and math.isinf(x):
            return None
        return x
    out = []
    for r in results:
        j = conv(r)
        j["also"] = [{"failure": a["failure"], "fit": conv(a["fit"]), "fleet_fit": conv(a["fleet_fit"])}
                     for a in also.get(r["name"], [])]
        out.append(j)
    return out


def run(scenarios: Path, only: Optional[list[str]] = None, measure: Optional[dict] = None,
        vf: Optional[dict] = None, out_dir: Optional[Path] = None) -> tuple[list[dict], Path]:
    ctx = Context.from_files(scenarios, measure, vf)
    cards = scenario_cards(ctx.cfg)
    names = only or list(cards)
    unknown = [n for n in names if n not in cards]
    if unknown:
        raise ValueError(f"no scenario {', '.join(unknown)} (have {', '.join(cards)})")
    results = [compute(n, cards[n], ctx) for n in names]
    also = {n: [compute(n, cards[n], ctx, a) for a in cards[n].get("also", ctx.calc.get("also", []))]
            for n in names}
    out_dir = Path(out_dir) if out_dir else ctx.base_dir / ctx.calc.get("out", "out")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "rates.md").write_text(render(results, also, ctx, Path(scenarios)), encoding="utf-8")
    (out_dir / "rates.json").write_text(json.dumps(to_json(results, also), indent=1), encoding="utf-8")
    return results, out_dir


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mldsafi.rates",
                                 description="Deployment failure rates from campaign results (scenarios/README.md)")
    ap.add_argument("scenarios", type=Path, help="scenarios TOML (e.g. scenarios/scenarios.toml)")
    ap.add_argument("--only", help="comma-separated scenario names")
    ap.add_argument("--measure", action="append", default=[], metavar="ALIAS=FOLDER",
                    help="a campaign folder under an alias (adds to [measurements])")
    ap.add_argument("--vf", action="append", default=[], metavar="KEY=SPEC",
                    help="override a failure-fraction source, e.g. ess=idle:ess|idle")
    ap.add_argument("--out", type=Path, help="output folder (default: [calculator] out, next to the scenarios file)")
    a = ap.parse_args(argv)
    try:
        measure = dict(m.split("=", 1) for m in a.measure)
        vf = dict(v.split("=", 1) for v in a.vf)
        bad = [k for k in vf if k not in VF_KEYS]
        if bad:
            raise ValueError(f"--vf {', '.join(bad)}: keys are {', '.join(VF_KEYS)}")
        results, out = run(a.scenarios, a.only.split(",") if a.only else None, measure, vf, a.out)
    except (ValueError, KeyError, OSError, tomllib.TOMLDecodeError) as e:
        print(f"configuration: {e}")
        return 8
    w = max(len(r["name"]) for r in results)
    print(f"{'scenario':{w}s}  {'FIT/device (mid)':>16s}  {'fleet MTTF':>14s}  status")
    for r in results:
        print(f"{r['name']:{w}s}  {fmt(r['fit'].mid):>16s}  {fmt_dur(r['fleet_mttf_h'].mid):>14s}  {r['status']}"
              + (f"  ({len(r['missing'])} missing)" if r["missing"] else ""))
    print(f"report: {out / 'rates.md'}")
    print(f"data:   {out / 'rates.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
