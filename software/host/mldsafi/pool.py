"""The input pool of the main campaign (DESIGN.md, D3 / D4 / D7).

K key pairs x M vectors with golden signatures from the reference, all from one seed:
  key 0        the NIST ACVP key of tgId 13 / tcId 184; its vector 0 is that test case byte for byte
  keys 1..K-1  ML-DSA.KeyGen_internal(xi), xi from the seed (FIPS 204 Alg. 6)
  vector m     message length 1..1,024 bytes (m % 8 == 1: 1 byte, == 2: 1,024 bytes), context 0..255 bytes
               (m % 8 == 3: empty, == 4: 255 bytes), rnd = 0^32 (deterministic) when m % 4 == 0, else random (hedged);
               the tampered verify flips one bit of c~ / z / h for m % 3 == 0 / 1 / 2, and only a flip the reference
               rejects is kept
Each fault draws one key and `n` of its vectors from its own seeded stream (Pool.draw): paired idle / during targets
share the draw, a resumed campaign draws the same.
The golden run (golden_run, D7) runs every vector once on the board without a fault and stores what the firmware
compares against (exp_ret, the reject code exp_neg) and the cycle counts, per firmware build and design.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import ref
from .ref import MAX_CTXLEN, MAX_MLEN, RND_BYTES, SIG_BYTES, KeySet, Vector
from .sampling import sub_seed

C_TILDE, Z_BYTES, H_BYTES = 32, 2304, 84   # the ML-DSA-44 signature c~ || z || h (FIPS 204 Alg. 26, sigEncode)
REGIONS = ((0, C_TILDE), (C_TILDE, C_TILDE + Z_BYTES), (C_TILDE + Z_BYTES, C_TILDE + Z_BYTES + H_BYTES))
assert REGIONS[-1][1] == SIG_BYTES
FORMAT = 1


class PoolError(Exception):
    pass


def _keygen(xi: bytes) -> KeySet:
    pk, sk = ref._ml()._keygen_internal(xi)
    return KeySet(sk, pk)


def _vector(ks: KeySet, k: int, m: int, rng: random.Random) -> Vector:
    mlen = 1 if m % 8 == 1 else MAX_MLEN if m % 8 == 2 else rng.randint(1, MAX_MLEN)
    ctxlen = 0 if m % 8 == 3 else MAX_CTXLEN if m % 8 == 4 else rng.randint(0, MAX_CTXLEN)
    msg, ctx = rng.randbytes(mlen), rng.randbytes(ctxlen)
    det = m % 4 == 0
    rnd = bytes(RND_BYTES) if det else rng.randbytes(RND_BYTES)
    sig = ref.sign(ks.sk, msg, ctx, rnd)
    lo, hi = REGIONS[m % 3]
    for _ in range(64):
        off = rng.randrange(lo, hi - 3) & ~3          # a whole word inside the region
        v = Vector(f"k{k}m{m}", msg, ctx, rnd, sig, neg_off=off, neg_mask=1 << rng.randrange(32),
                   meta={"key": k, "msg": m, "rnd": "zero" if det else "random",
                         "neg_region": ("c~", "z", "h")[m % 3]})
        if not ref.verify(ks.pk, msg, ctx, v.neg_sig()):
            return v
    raise PoolError(f"k{k}m{m}: no rejected flip found in {REGIONS[m % 3]}")


@dataclass
class Pool:
    seed: int
    keys: list[KeySet]
    vectors: list[list[Vector]]
    golden: dict = field(default_factory=dict)      # golden key ("<firmware>|<design>") -> {"k:m": values}
    path: Optional[Path] = None

    # -- build, save, load -------------------------------------------------------------------------------------------
    @classmethod
    def build(cls, seed: int, n_keys: int, n_msgs: int, log: Callable[[str], None] = print) -> "Pool":
        if n_keys < 1 or n_msgs < 4:
            raise PoolError("a pool needs at least 1 key and 4 vectors per key")
        t = time.time()
        nist_keys, nist_v = ref.nist()
        nist_v.name, nist_v.meta = "k0m0", {**nist_v.meta, "key": 0, "msg": 0, "rnd": "nist", "neg_region": "c~"}
        keys, vectors = [], []
        for k in range(n_keys):
            rng = random.Random(sub_seed(seed, "pool-key", k))
            ks = nist_keys if k == 0 else _keygen(rng.randbytes(32))
            vs = [nist_v if (k == 0 and m == 0) else _vector(ks, k, m, rng) for m in range(n_msgs)]
            keys.append(ks)
            vectors.append(vs)
            if (k + 1) % 8 == 0 or k + 1 == n_keys:
                log(f"  pool: {k + 1}/{n_keys} keys, {(k + 1) * n_msgs} vectors ({time.time() - t:.0f} s)")
        return cls(seed, keys, vectors)

    def to_json(self) -> dict:
        return {"format": FORMAT, "seed": self.seed, "shape": list(self.shape),
                "keys": [{"sk": k.sk.hex(), "pk": k.pk.hex()} for k in self.keys],
                "vectors": [[v.to_json() for v in vs] for vs in self.vectors], "golden": self.golden}

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_json()), encoding="utf-8")
        tmp.replace(path)
        self.path = path

    @classmethod
    def load(cls, path: Path) -> "Pool":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        if d.get("format") != FORMAT:
            raise PoolError(f"{path}: pool format {d.get('format')}, expected {FORMAT}")
        p = cls(d["seed"], [KeySet(bytes.fromhex(k["sk"]), bytes.fromhex(k["pk"])) for k in d["keys"]],
                [[Vector.from_json(v) for v in vs] for vs in d["vectors"]], d.get("golden", {}), Path(path))
        return p

    @property
    def shape(self) -> tuple[int, int]:
        return len(self.keys), len(self.vectors[0])

    def digest(self) -> str:
        """Identifies the pool's content (keys and vectors, not the golden run): for manifests."""
        d = self.to_json()
        d.pop("golden")
        return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]

    # -- the per-fault draw ------------------------------------------------------------------------------------------
    def draw(self, seed: int, ident, n: int = 4) -> tuple[int, tuple[int, ...]]:
        """One key and n distinct vectors of it, from the stream of (seed, ident). The runner's ident is the target
        itself (campaign.input_ident), so the same bit sees the same inputs in both twin campaigns, at both timings of
        a pair, and in every attempt."""
        nk, nm = self.shape
        rng = random.Random(sub_seed(seed, "inputs", ident))
        return rng.randrange(nk), tuple(sorted(rng.sample(range(nm), n)))

    def vector_set(self, k: int, ms) -> tuple[KeySet, list[Vector]]:
        return self.keys[k], [self.vectors[k][m] for m in ms]

    # -- the golden run's values -------------------------------------------------------------------------------------
    @staticmethod
    def golden_key(firmware: str, design_id: str) -> str:
        return f"{firmware}|{design_id}"

    def golden_complete(self, gk: str) -> bool:
        g = self.golden.get(gk, {})
        nk, nm = self.shape
        return len(g) == nk * nm

    def apply_golden(self, gk: str) -> int:
        """Copy exp_ret / exp_neg of the golden run into the vectors; returns how many vectors have values."""
        g = self.golden.get(gk, {})
        n = 0
        for k, vs in enumerate(self.vectors):
            for m, v in enumerate(vs):
                e = g.get(f"{k}:{m}")
                if e:
                    v.exp_ret, v.exp_neg = e["exp_ret"], e["exp_neg"]
                    n += 1
        return n

    def cycles(self, gk: str, k: int, ms) -> Optional[dict]:
        """Sum of the golden run's cycles of these vectors per kind, or None if any is missing."""
        g = self.golden.get(gk, {})
        out = {"signs": 0, "verifies": 0, "negatives": 0}
        for m in ms:
            e = g.get(f"{k}:{m}")
            if not e:
                return None
            out["signs"] += e["sign_cycles"]
            out["verifies"] += e["verify_cycles"]
            out["negatives"] += e["neg_cycles"]
        return out


def golden_run(board, pool: Pool, gk: str, log: Callable[[str], None] = print,
               save: Optional[Callable[[], None]] = None) -> dict:
    """Every pool vector once on the board without a fault (DESIGN.md, D7): the signature must equal
    the reference byte for byte, the verify must accept, the tampered verify must reject. Stores exp_ret, exp_neg and
    the cycle counts under golden[gk]; vectors already there are skipped (resumable). Raises PoolError on a mismatch.
    The board's loaded key and vectors are changed: the caller loads its own set again afterwards."""
    out = pool.golden.setdefault(gk, {})
    nk, nm = pool.shape
    t, done = time.time(), 0
    for k in range(nk):
        todo = [m for m in range(nm) if f"{k}:{m}" not in out]
        if not todo:
            continue
        board.load_keys(pool.keys[k])
        for m in todo:
            v = pool.vectors[k][m]
            s = board.sign(v.msg, v.ctx, v.rnd)
            if s["sig"] != v.sig:
                raise PoolError(f"golden run: {v.name}: the board's signature differs from the reference")
            if s["ret"] not in (0, 1):
                raise PoolError(f"golden run: {v.name}: ret_out {s['ret']}")
            gv = board.verify(v.sig, v.msg, v.ctx)
            nv = board.verify(v.neg_sig(), v.msg, v.ctx)
            if gv["ver"] != 0:
                raise PoolError(f"golden run: {v.name}: the board rejects the valid signature ({gv['ver']})")
            if nv["ver"] not in (-1, -2, -3):
                raise PoolError(f"golden run: {v.name}: the tampered signature is not rejected ({nv['ver']})")
            out[f"{k}:{m}"] = {"exp_ret": s["ret"], "exp_neg": nv["ver"], "sign_cycles": s["cycles"],
                               "verify_cycles": gv["cycles"], "neg_cycles": nv["cycles"]}
            done += 1
        if save is not None:
            save()
        log(f"  golden run: key {k + 1}/{nk} ({len(out)}/{nk * nm} vectors, {time.time() - t:.0f} s)")
    pool.apply_golden(gk)
    return out
