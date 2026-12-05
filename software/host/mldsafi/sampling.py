"""How many faults per class, and which: sample sizes (Leveugle et al., DATE 2009) and seeded, prefix-stable draws.

Sample size for a class of N possible faults, error margin e (absolute), confidence c and an assumed proportion p of
faults that fail (p = 0.5 is the conservative choice, it gives the largest n):

    n = N / (1 + e^2 (N - 1) / (t^2 p (1 - p)))       t = the two-sided normal quantile of c (1.96 for 95 %)

N is the fault space, not always the number of bits:
  idle     the instant is fixed (between two operations), so a fault is a bit: N = the bits of the class
  during   a fault is a bit AND an instant inside a burst (~1e6 cycles), so N is effectively infinite: n = t^2 p(1-p) / e^2
The formula holds per stratum with one p (Bernoulli trials): it is applied per class, never to a mix of classes.

Draws: each class has its own sub-seed (sha256 of the master seed and the class name), so changing the size of one class
leaves the targets of the others unchanged; and the draw is prefix-stable, so a top-up or a larger n extends the same
sample instead of drawing a new one.
"""
from __future__ import annotations

import hashlib
import math
import random
from statistics import NormalDist
from typing import Iterator, Optional

MODES = ("formula", "percent", "count", "all", "off")
_FUZZ = 1e-9  # t = 1.96, e = 0.01 gives 9604.000000000002: do not round that up to 9605


def t_value(confidence: float) -> float:
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be between 0 and 1, got {confidence}")
    return NormalDist().inv_cdf(1.0 - (1.0 - confidence) / 2.0)


def leveugle_n(N: Optional[int], margin: float, confidence: float = 0.95, p: float = 0.5,
               t: Optional[float] = None) -> int:
    """Faults to inject for a population of N faults (None = infinite), rounded up."""
    if not 0.0 < margin < 1.0:
        raise ValueError(f"margin must be between 0 and 1, got {margin}")
    if not 0.0 < p < 1.0:
        raise ValueError(f"p must be between 0 and 1, got {p}")
    t = t_value(confidence) if t is None else t
    a = t * t * p * (1.0 - p) / (margin * margin)
    if N is None:
        return math.ceil(a - _FUZZ)
    if N <= 0:
        return 0
    return min(N, math.ceil(N * a / (N - 1 + a) - _FUZZ))


def achieved_margin(k: int, n: int, N: Optional[int], confidence: float = 0.95) -> Optional[float]:
    """The margin a campaign reached: t * sqrt(p(1-p)/n) with the finite-population correction (the reverse of
    leveugle_n at the observed proportion k/n). Degenerate at k = 0 or k = n: report the Wilson interval then."""
    if n <= 0:
        return None
    ph = k / n
    fpc = (N - n) / (N - 1) if N and N > 1 else 1.0
    return t_value(confidence) * math.sqrt(max(0.0, ph * (1 - ph) / n * max(0.0, fpc)))


def sub_seed(seed: int, *parts) -> int:
    """A 64-bit seed derived from the master seed and the given parts (class name, target id, attempt, ...)."""
    h = hashlib.sha256(":".join(str(x) for x in (seed,) + parts).encode()).digest()
    return int.from_bytes(h[:8], "big")


def stream(N: int, seed: int) -> Iterator[int]:
    """Distinct indices in range(N) in a seeded random order; every prefix is the same whatever is taken after it."""
    rng = random.Random(seed)
    seen: set[int] = set()
    while len(seen) < N:
        k = rng.randrange(N)
        if k not in seen:
            seen.add(k)
            yield k


def draw_indices(N: int, k: int, seed: int, start: int = 0) -> list[int]:
    """Positions start..k-1 of stream(N, seed). k == N (a census) is a seeded permutation instead (not prefix-stable,
    and not needed: a census cannot be topped up)."""
    k = min(k, N)
    if k <= start:
        return []
    if k == N and start == 0:
        out = list(range(N))
        random.Random(seed).shuffle(out)
        return out
    out = []
    for i, x in enumerate(stream(N, seed)):
        if i >= k:
            break
        if i >= start:
            out.append(x)
    return out


def resolve(spec: dict, N: Optional[int], timing: str) -> dict:
    """The number of targets to draw for one class.

    spec: mode (formula | percent | count | all | off), and margin / confidence / p, percent or count.
    N: the bit population of the class in the region (None = unknown, e.g. a dry run without a snapshot).
    timing: idle | during | both. For "both" the same targets run at both timings: n = max(n_idle, n_during).

    Returns {n, n_idle, n_during, N, N_used, t, exact, note}; n is None only when it cannot be known without N.
    """
    mode = spec["mode"]
    out: dict = {"mode": mode, "N": N, "n": 0, "t": None, "note": ""}
    if mode == "off":
        return out
    if mode == "formula":
        t = t_value(spec["confidence"])
        out["t"] = round(t, 4)
        n_inf = leveugle_n(None, spec["margin"], spec["confidence"], spec["p"])
        n_idle = leveugle_n(N, spec["margin"], spec["confidence"], spec["p"]) if N is not None else None
        if timing == "idle":
            n = n_idle
            out["N_used"] = N
        elif timing == "during":
            n = n_inf
            out["N_used"] = "inf"
        else:  # both
            n = n_inf if n_idle is None else max(n_idle, n_inf)
            out["N_used"] = {"idle": N, "during": "inf"}
        if n is None:
            out["n"] = None
            out["n_upper"] = n_inf
            out["note"] = f"N unknown: at most {n_inf:,} (the infinite-population value)"
            return out
        if N is not None and n > N:
            out["note"] = f"capped at N: only {N:,} distinct bits"
            n = N
        out["n"] = n
        return out
    if N is None:
        out["n"] = spec["count"] if mode == "count" else None
        out["note"] = "N unknown" + ("" if mode == "count" else ": n needs the population")
        return out
    if mode == "percent":
        out["n"] = min(N, math.ceil(N * spec["percent"] / 100.0 - _FUZZ))
    elif mode == "count":
        out["n"] = min(N, int(spec["count"]))
        if spec["count"] > N:
            out["note"] = f"capped at N = {N:,}"
    elif mode == "all":
        out["n"] = N
    return out
