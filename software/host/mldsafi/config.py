"""Configuration: config/default.toml, overlaid by an optional user TOML and by --set section.key=value.

A campaign file (campaigns/*.toml, README.md "Campaign files") is a user TOML that also lists its
classes under [classes.<name>] and must set campaign.seed itself; load_campaign() checks it and class_specs() resolves
every class to {mode, timing, observe, margin, confidence, p, percent, count}.
"""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any, Iterable, Optional

from .sampling import MODES

HOST = Path(__file__).resolve().parent.parent
MBV = HOST.parent.parent            # the repository root: relative paths are relative to it
DEFAULT = HOST / "config" / "default.toml"
TIMINGS = ("idle", "during")
CLASS_TIMINGS = ("idle", "during", "both")
CLASSES = ("ess", "ff", "lutram", "bram")   # of the accelerator only (the injection region, targets.py)
ACCEL_PBLOCK = "mldsa_accel_fi"                # the injection target of scripts/skraft_fi_pblock.xdc
FAULT_MODELS = ("sbu",)
# campaign.injection (host 3.3.0): "flip" injects the fault; "double_flip" is the in-burst flip-flop control, the same
# inject_at twice in one stop, so only the effect of the injection itself can remain (flip-flops only)
INJECTIONS = ("flip", "double_flip")
CLASS_KEYS = {"mode", "timing", "observe", "margin", "confidence", "p", "percent", "count"}


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict) and k != "classes":
            _merge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


def parse_set(s: str) -> tuple[str, str, Any]:
    key, _, val = s.partition("=")
    sec, _, name = key.strip().partition(".")
    if not name:
        raise ValueError(f"--set needs section.key=value, got {s!r}")
    try:
        v = tomllib.loads(f"v = {val}")["v"]
    except tomllib.TOMLDecodeError:
        v = val  # a bare string
    return sec, name, v


def load(user: Optional[Path] = None, sets: Iterable[str] = ()) -> dict:
    cfg = tomllib.loads(DEFAULT.read_text(encoding="utf-8"))
    if user:
        _merge(cfg, tomllib.loads(Path(user).read_text(encoding="utf-8")))
    for s in sets:
        sec, name, v = parse_set(s)
        if sec == "classes" and "." in name:  # --set classes.ff.mode="count"
            cls, _, k = name.partition(".")
            cfg.setdefault("classes", {}).setdefault(cls, {})[k] = v
        else:
            cfg.setdefault(sec, {})[name] = v
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    t = cfg["skraft"]["timing"]
    if t not in TIMINGS:
        raise ValueError(f"skraft.timing must be one of {TIMINGS}, got {t!r}")
    w = cfg["skraft"]["during_window"]
    if not (0.0 <= w[0] < w[1] <= 1.0):
        raise ValueError(f"skraft.during_window must be 0 <= a < b <= 1, got {w}")
    for key in ("stop_lead_ms", "late_check_ms"):   # host 3.5.3 (campaign.Rig.during_at, Rig.late_probe)
        v = cfg["skraft"].get(key, 0.0)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.0 <= v <= 20.0:
            raise ValueError(f"skraft.{key} must be a number of milliseconds from 0 to 20, got {v!r}")
    for key in ("reset_before_fault", "lutram_flipback"):
        v = cfg.get("recovery", {}).get(key, False)
        if not isinstance(v, bool):
            raise ValueError(f"recovery.{key} must be true or false, got {v!r}")
    validate_workload(cfg)


def injection(cfg: dict) -> str:
    """campaign.injection: "flip" (default) or "double_flip" (the in-burst flip-flop control, host 3.3.0)."""
    return str(cfg.get("campaign", {}).get("injection", "flip"))


def reset_before_fault(cfg: dict) -> bool:
    """The reset before every fault (DESIGN.md, D11): on in the campaign files since host 3.2.0."""
    return bool(cfg.get("recovery", {}).get("reset_before_fault", False))


# -- the workload: what the board runs while a fault is in place ------------------------------------------------------
WORKLOAD_KINDS = (("signs", 1, "S"), ("verifies", 2, "V"), ("negatives", 4, "N"))  # (key, firmware op_mask bit, letter)
CONFIG_KINDS = ("signs", "verifies", "negatives")   # negatives (tampered verifies) back on 2026-11-19 (DESIGN.md, D2)
ORDERS = ("interleaved",)   # DESIGN.md, D5 ("blocked", one burst per kind, was removed on 2026-11-20: never used)
MAX_OPS = 256  # per firmware burst (workload.h)


def workload_counts(cfg: dict) -> dict[str, int]:
    """Operations of each kind in the main workload: workload.signs, verifies and negatives (the tampered verify N: a
    signature with one flipped bit, which must be rejected; dropped 2026-11-17 to 2026-11-19). Configurations written
    before 2026-11-17 (pilot manifests) give rounds and ops instead: rounds x vectors of each kind in ops; they are still
    read as they were."""
    w = cfg["workload"]
    if any(k in w for k in CONFIG_KINDS):
        return {k: int(w.get(k, 0)) for k in CONFIG_KINDS}
    n = int(w.get("rounds", 2)) * int(w["vectors"])
    ops = w.get("ops", "SVN")
    return {k: (n if letter in ops else 0) for k, _, letter in WORKLOAD_KINDS}


def workload_order(cfg: dict) -> str:
    return cfg["workload"].get("order", "interleaved")


def workload_segments(cfg: dict) -> list[tuple[int, int]]:
    """The main workload as firmware bursts (rounds, op_mask): ONE interleaved burst. The firmware runs it round by
    round, every vector of a round, and per vector the selected kinds in the order sign, verify, negative verify
    (S V N S V N ...; the counts of the kinds present are equal)."""
    nv = int(cfg["workload"]["vectors"])
    present = [(n, mask) for (k, mask, _), n in zip(WORKLOAD_KINDS, workload_counts(cfg).values()) if n]
    return [(present[0][0] // nv, sum(m for _, m in present))]


def workload_text(cfg: dict) -> str:
    c = workload_counts(cfg)
    kinds = " + ".join(f"{n} {k[:-1] if n == 1 else k}" for k, n in c.items() if n).replace("negatives", "negative verifies")
    (rounds, mask), = workload_segments(cfg)
    nv = int(cfg["workload"]["vectors"])
    letters = "".join(l for (_, m, l) in WORKLOAD_KINDS if mask & m)
    return f"{kinds}, interleaved: 1 burst of {rounds * nv * len(letters)} ops (per vector {' '.join(letters)})"


def validate_workload(cfg: dict) -> None:
    w = cfg["workload"]
    nv = w.get("vectors")
    if not isinstance(nv, int) or not 1 <= nv <= 4:
        raise ValueError(f"workload.vectors must be 1-4 (the firmware has 4 vector slots), got {nv!r}")
    if ("rounds" in w or "ops" in w) and any(k in w for k in CONFIG_KINDS):
        raise ValueError("workload.rounds / ops were replaced by workload.signs / verifies / negatives (+ order); "
                         "give only the new keys")
    c = workload_counts(cfg)
    for k, n in c.items():
        if isinstance(w.get(k, 0), bool) or n < 0:
            raise ValueError(f"workload.{k} must be a count >= 0, got {w.get(k)!r}")
        if n % nv:
            raise ValueError(f"workload.{k} = {n} must be a multiple of workload.vectors = {nv}: each round runs every "
                             f"vector once")
    if not any(c.values()):
        raise ValueError("workload: signs, verifies and negatives are all 0")
    order = workload_order(cfg)
    if order not in ORDERS:
        raise ValueError(f"workload.order must be one of {ORDERS}, got {order!r}")
    present = [n for n in c.values() if n]
    if len(set(present)) > 1:
        raise ValueError(f"the interleaved workload runs every kind once per vector and round, so the counts of the kinds "
                         f"present must be equal, got {c} (0 leaves a kind out)")
    for r, m in workload_segments(cfg):
        if r * nv * bin(m).count("1") > MAX_OPS:
            raise ValueError(f"workload: a burst of {r * nv * bin(m).count('1')} ops is more than the firmware's "
                             f"{MAX_OPS}; use smaller counts")
    if not isinstance(w.get("check_rounds", 1), int) or w.get("check_rounds", 1) < 1:
        raise ValueError(f"workload.check_rounds must be >= 1, got {w.get('check_rounds')!r}")


def load_campaign(path: Path, sets: Iterable[str] = ()) -> dict:
    """A campaign file over default.toml: the seed must come from the file (or --set), the classes must be listed."""
    sets = list(sets)
    text = Path(path).read_text(encoding="utf-8")
    user = tomllib.loads(text)
    seed_set = any(parse_set(s)[:2] == ("campaign", "seed") for s in sets)
    if "seed" not in user.get("campaign", {}) and not seed_set:
        raise ValueError(f"{path}: campaign.seed must be set in the campaign file itself (the master seed of every draw)")
    if not user.get("classes") and not any(parse_set(s)[0] == "classes" for s in sets):
        raise ValueError(f"{path}: list the classes to inject under [classes.<name>] (names: {', '.join(CLASSES)})")
    cfg = load(path, sets)
    validate_campaign(cfg)
    return cfg


def validate_campaign(cfg: dict) -> None:
    c = cfg["campaign"]
    if not isinstance(c.get("seed"), int):
        raise ValueError(f"campaign.seed must be an integer, got {c.get('seed')!r}")
    fm = c.get("fault_model", "sbu")
    if fm not in FAULT_MODELS:
        raise ValueError(f"campaign.fault_model {fm!r}: only 'sbu' (single-bit upset) is implemented; "
                         f"'mbu' is reserved for the multi-bit extension")
    name = str(c.get("name", ""))
    if not name or any(ch in name for ch in '\\/:*?"<>| '):
        raise ValueError(f"campaign.name must be a non-empty file-name-safe word, got {name!r}")
    for k in ("max_hours", "max_faults", "audit_every"):
        if not isinstance(c.get(k, 0), (int, float)) or c.get(k, 0) < 0:
            raise ValueError(f"campaign.{k} must be a number >= 0, got {c.get(k)!r}")
    if cfg["skraft"].get("pblock") != ACCEL_PBLOCK:
        raise ValueError(f"skraft.pblock must be {ACCEL_PBLOCK!r}: a campaign injects the accelerator only "
                         f"(got {cfg['skraft'].get('pblock')!r})")
    if not cfg["skraft"].get("accel_hier"):
        raise ValueError("skraft.accel_hier must name the accelerator's hierarchy (flip-flops and block RAMs outside it "
                         "are left out)")
    if campaign_timing(cfg) not in TIMINGS:
        raise ValueError(f"campaign.timing must be one of {TIMINGS}, got {campaign_timing(cfg)!r}")
    specs = class_specs(cfg)
    inj = c.get("injection", "flip")
    if inj not in INJECTIONS:
        raise ValueError(f"campaign.injection must be one of {INJECTIONS}, got {inj!r}")
    if inj == "double_flip":
        others = sorted(set(specs) - {"ff"})
        if others or not specs:
            raise ValueError(f"campaign.injection = \"double_flip\" is the flip-flop control: list [classes.ff] only "
                             f"(also listed: {others})")
        if specs["ff"]["observe"]:
            raise ValueError("classes.ff.observe must be false with double_flip: the bit is back before any capture")


def campaign_timing(cfg: dict) -> str:
    """The default timing of the classes: campaign.timing, else skraft.timing (which --timing sets)."""
    return cfg.get("campaign", {}).get("timing") or cfg["skraft"]["timing"]


def class_specs(cfg: dict) -> dict[str, dict]:
    """Every class of the campaign file ([classes.<name>] tables) resolved to a full spec."""
    sampling = cfg.get("sampling", {})
    default_timing = campaign_timing(cfg)
    default_observe = bool(cfg.get("observer", {}).get("enabled", False))
    tables = cfg.get("classes") or {}
    out: dict[str, dict] = {}
    for cls, t in tables.items():
        where = f"classes.{cls}"
        if cls not in CLASSES:
            raise ValueError(f"{where}: unknown class (names: {', '.join(CLASSES)})")
        if not isinstance(t, dict):
            raise ValueError(f"{where}: must be a table, e.g. [classes.{cls}] mode = \"formula\"")
        unknown = set(t) - CLASS_KEYS
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)} (allowed: {sorted(CLASS_KEYS)})")
        mode = t.get("mode", "formula")
        if mode not in MODES:
            raise ValueError(f"{where}.mode must be one of {MODES}, got {mode!r}")
        timing = t.get("timing", default_timing)
        if timing not in CLASS_TIMINGS:
            raise ValueError(f"{where}.timing must be one of {CLASS_TIMINGS}, got {timing!r}")
        spec = {"mode": mode, "timing": timing,
                "margin": float(t.get("margin", sampling.get("margin", 0.01))),
                "confidence": float(t.get("confidence", sampling.get("confidence", 0.95))),
                "p": float(t.get("p", sampling.get("p", 0.5)))}
        if mode == "formula":
            if not 0.0 < spec["margin"] < 0.5:
                raise ValueError(f"{where}: margin must be in (0, 0.5), got {spec['margin']} (absolute: 0.01 = 1 %)")
            if not 0.5 <= spec["confidence"] < 1.0:
                raise ValueError(f"{where}: confidence must be in [0.5, 1), got {spec['confidence']}")
            if not 0.0 < spec["p"] < 1.0:
                raise ValueError(f"{where}: p must be in (0, 1), got {spec['p']}")
        if mode == "percent":
            pc = t.get("percent")
            if not isinstance(pc, (int, float)) or not 0 < pc <= 100:
                raise ValueError(f"{where}: mode percent needs percent in (0, 100] (of the class population), got {pc!r}")
            spec["percent"] = float(pc)
        if mode == "count":
            n = t.get("count")
            if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                raise ValueError(f"{where}: mode count needs count >= 1, got {n!r}")
            spec["count"] = n
        # Block RAM is never observed (host 3.5.0): SK-RAFT 1.0.5 and later mask block-RAM content readback (1.0.11: the
        # first read of a column returns zeros, a column read after an inject_at one frame repeated), so a read says
        # nothing about a flip, and up to host 3.4.1 decisions taken from such reads left twiddle bits flipped.
        # Qualification Q10 and Q16 prove the flip and the flip-back.
        obs = t.get("observe", False if cls == "bram" else default_observe)
        if isinstance(obs, bool):
            spec["observe"] = obs
        elif isinstance(obs, (int, float)) and 0.0 <= obs <= 1.0:
            spec["observe"] = float(obs)
        else:
            raise ValueError(f"{where}.observe must be true, false or a fraction in [0, 1], got {obs!r}")
        if cls == "bram" and spec["observe"]:
            raise ValueError(f"{where}.observe must be false: the SK-RAFT server masks block-RAM content readback (1.0.5 "
                             f"and later), so the observer cannot see a block-RAM flip; qualification Q10 and Q16 prove "
                             f"the flip and the flip-back (host 3.5.0)")
        # Reads inside a running burst (DESIGN.md, D9). On a build with unheld block-RAM output registers, block-RAM
        # content reads there broke about 3 % of bursts with no flip at all, all in columns of such block RAMs. Since the DO_REG conversion (2026-12-01) every port is held, so block RAM may be
        # injected inside the freeze at during timing (host 3.4.0; qualification Q12 checks that the injection breaks
        # no burst). The planner checks that the build is such a build (campaign.bram_during_check). The ess and lutram
        # observers read before and after the burst (configuration-column reads inside a burst were never tested); a
        # flip-flop capture cannot move out of the freeze, so it stays refused.
        if timing in ("during", "both"):
            if cls == "ff" and spec["observe"]:
                raise ValueError(f"{where}.observe must be false at during timing: the capture readback would run "
                                 f"inside a running burst (DESIGN.md, D9)")
        out[cls] = spec
    return out


def path(cfg: dict, section: str, key: str) -> Path:
    p = Path(cfg[section][key])
    return p if p.is_absolute() else MBV / p


def op_mask(ops: str) -> int:
    return (1 if "S" in ops else 0) | (2 if "V" in ops else 0) | (4 if "N" in ops else 0)


def get(cfg: dict, dotted: str, default: Any = None) -> Any:
    cur: Any = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def flatten(cfg: dict, prefix: str = "") -> list[tuple[str, Any]]:
    """Dotted key = value pairs (the dry run prints them; each line works as a --set)."""
    out = []
    for k, v in cfg.items():
        key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict) and v and not (prefix == "campaign" and k == "classes"):
            out += flatten(v, key)
        else:
            out.append((key, v))
    return out


def toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(x)}" for k, x in v.items()) + " }"
    return str(v)
