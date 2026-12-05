"""One outcome per fault, from what the board reported. Reliability framing: the effect on the output, not exploitability.

  MASKED     the main burst (fault in place) was clean and the post-check after the repair too
  SDC        at least one wrong output in the main burst (silent data corruption), with
               pattern  TRANSIENT  every failing op kind recovered within the burst
                        PERSISTENT some op kind failed in every op from its first failure to the end of the burst
               kinds    the result codes seen (SIG_WRONG, SIG_NOWRITE, VER_FALSE_REJECT, VER_FALSE_ACCEPT, ...)
  DUE_HANG   the firmware reported an op that never finished (detected unrecoverable error)
  DUE_CRASH  no report at all: the SoC stopped answering, or the watchdog rebooted it during the burst
  LATENT     the main burst was clean, the post-check after the repair was not (a delayed effect)
  INFRA      the injection itself failed (gate or SK-RAFT error): no fault happened for sure; excluded from every rate

A multi-bit row (multi_bit: the observer saw the target bit AND other bits of the column change, SEEN+OTHER) keeps its
outcome but is not a single-bit upset: SK-RAFT's inject_at changed more than the target (0.36 % of the ess faults on
server 1.0.3, the same targets at idle and during). It is excluded from every rate like INFRA (in_rates), and the
top-up draws a replacement (host 3.5.1).

The repair depth that brought the board back (none, flipback, wdt, reset, frame, program) is a separate column.
"""
from __future__ import annotations

from typing import Optional

from .board import CODES, K_NEG, K_SIGN, K_VERIFY, RF_PK_CORRUPT, RF_SK_CORRUPT, BurstReport, op_layout

OUTCOMES = ("MASKED", "SDC", "DUE_HANG", "DUE_CRASH", "LATENT", "INFRA")
FAILURES = ("SDC", "DUE_HANG", "DUE_CRASH", "LATENT")
MULTI_BIT = "SEEN+OTHER"   # observer.SEEN_OTHER


def multi_bit(r: dict) -> bool:
    """The injection changed other bits of the target's column too (configuration readback saw them): not a single-bit
    upset. Flip-flops never qualify: their capture judges the target bit alone (observer.Observer.observe)."""
    return r.get("obs") == MULTI_BIT and r.get("cls") != "ff"


def in_rates(r: dict) -> bool:
    """The row counts in a rate: it has an outcome, the injection worked (not INFRA) and it flipped one bit only."""
    return r.get("outcome") not in ("", None, "INFRA") and not multi_bit(r)


def pattern(rep: BurstReport, layout: list[tuple[int, int, int]]) -> str:
    """PERSISTENT if, for some op kind, every op of that kind from its first failure to the last op done failed."""
    failed = set(rep.failed_ops)
    if not failed:
        return ""
    for kind in (K_SIGN, K_VERIFY, K_NEG):
        ops = [i for i, (_, _, k) in enumerate(layout[: rep.n_done]) if k == kind]
        fk = [i for i in ops if i in failed]
        if fk and len(ops) - ops.index(fk[0]) == len(fk) and len(fk) >= 2:
            return "PERSISTENT"
    return "TRANSIENT"


def classify(main: Optional[BurstReport], *, infra: bool = False, crashed: bool = False,
             post_clean: Optional[bool] = True, rounds: int = 1, vec_mask: int = 1, op_mask: int = 7,
             layout: Optional[list] = None) -> dict:
    """layout: (round, vector, kind) of every op of the main workload (Rig.layout, several bursts in blocked order);
    without it, one burst of rounds x vec_mask x op_mask."""
    out = {"outcome": "", "pattern": "", "kinds": "", "notes": ""}
    if infra:
        out["outcome"] = "INFRA"
        return out
    if crashed or main is None:
        out["outcome"] = "DUE_CRASH"
        return out
    kinds = sorted({CODES.get(r.code, str(r.code)) for r in main.records if not r.is_note})
    notes = sorted({CODES.get(r.code, str(r.code)) for r in main.records if r.is_note})
    if main.flags & (RF_SK_CORRUPT | RF_PK_CORRUPT):
        notes += [n for n, b in (("SK_CORRUPT", RF_SK_CORRUPT), ("PK_CORRUPT", RF_PK_CORRUPT)) if main.flags & b]
    out["kinds"], out["notes"] = " ".join(kinds), " ".join(notes)
    if main.hang:
        out["outcome"] = "DUE_HANG"
    elif main.n_fail > 0:
        out["outcome"] = "SDC"
        out["pattern"] = pattern(main, layout if layout is not None else op_layout(rounds, vec_mask, op_mask))
    elif post_clean is False:
        out["outcome"] = "LATENT"
    else:
        out["outcome"] = "MASKED"
    return out
