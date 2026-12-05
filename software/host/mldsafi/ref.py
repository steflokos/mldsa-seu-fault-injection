"""The software reference (dilithium-py, FIPS 204 ML-DSA-44) and the test vectors the firmware checks itself against.

The hardware is the external, pure ML-DSA.Sign / Verify: it builds M' = 0x00 || len(ctx) || ctx || M on chip from the raw
message and context. The reference signs M' with Sign_internal and the vector's rnd, which reproduces NIST's ACVP
signature byte for byte (checked: mldsafi/data/nist_tg13_tc184.json).

Key pair: the NIST ACVP tgId 13 / tcId 184 one. Vector 0 is that test case exactly (577-byte message, 75-byte context,
hedged rnd, NIST's signature); the others are drawn from a seed under the same key and signed by the reference.
"""
from __future__ import annotations

import json
import random
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

PK_BYTES, SK_BYTES, SIG_BYTES, RND_BYTES = 1312, 2560, 2420, 32
MAX_MLEN, MAX_CTXLEN = 1024, 255
DATA = Path(__file__).parent / "data"


def _ml():
    try:
        from dilithium_py.ml_dsa import ML_DSA_44
    except ImportError as e:  # pragma: no cover
        raise SystemExit("dilithium-py is required: pip install dilithium-py") from e
    return ML_DSA_44


def mprime(ctx: bytes, msg: bytes) -> bytes:
    return bytes([0, len(ctx)]) + ctx + msg


def sign(sk: bytes, msg: bytes, ctx: bytes, rnd: bytes) -> bytes:
    return _ml()._sign_internal(sk, mprime(ctx, msg), rnd)


def verify(pk: bytes, msg: bytes, ctx: bytes, sig: bytes) -> bool:
    try:
        return bool(_ml().verify(pk, msg, sig, ctx=ctx))
    except Exception:  # noqa: BLE001 - a malformed signature is simply not valid
        return False


@dataclass
class KeySet:
    sk: bytes
    pk: bytes

    @property
    def sk_crc(self) -> int:
        return zlib.crc32(self.sk)

    @property
    def pk_crc(self) -> int:
        return zlib.crc32(self.pk)


@dataclass
class Vector:
    name: str
    msg: bytes
    ctx: bytes
    rnd: bytes
    sig: bytes                 # expected signature (reference)
    neg_off: int = 0           # byte offset of the word flipped for the N op (multiple of 4)
    neg_mask: int = 1
    exp_ret: int = 0           # expected ret_out of a correct signing
    exp_neg: int = 0           # expected reject code of N (0 = any of -1, -2, -3); learned from the board
    meta: dict = field(default_factory=dict)

    def neg_sig(self) -> bytes:
        s = bytearray(self.sig)
        w = struct.unpack_from("<I", s, self.neg_off)[0] ^ self.neg_mask
        struct.pack_into("<I", s, self.neg_off, w)
        return bytes(s)

    def payload(self, slot: int) -> bytes:
        """LOAD_VEC payload (firmware workload.c)."""
        head = struct.pack("<BBHBBHIi", slot, 0, len(self.msg), len(self.ctx), self.exp_ret, self.neg_off,
                           self.neg_mask, self.exp_neg)
        return head + self.rnd + self.ctx + self.msg + self.sig

    def to_json(self) -> dict:
        return {"name": self.name, "msg": self.msg.hex(), "ctx": self.ctx.hex(), "rnd": self.rnd.hex(),
                "sig": self.sig.hex(), "neg_off": self.neg_off, "neg_mask": self.neg_mask, "exp_ret": self.exp_ret,
                "exp_neg": self.exp_neg, "meta": self.meta}

    @classmethod
    def from_json(cls, d: dict) -> "Vector":
        return cls(d["name"], bytes.fromhex(d["msg"]), bytes.fromhex(d["ctx"]), bytes.fromhex(d["rnd"]),
                   bytes.fromhex(d["sig"]), d["neg_off"], d["neg_mask"], d.get("exp_ret", 0), d.get("exp_neg", 0),
                   d.get("meta", {}))


def nist() -> tuple[KeySet, Vector]:
    d = json.loads((DATA / "nist_tg13_tc184.json").read_text())
    b = {k: bytes.fromhex(d[k]) for k in ("sk", "pk", "msg", "ctx", "rnd", "sig")}
    return KeySet(b["sk"], b["pk"]), Vector("nist_tc184", b["msg"], b["ctx"], b["rnd"], b["sig"], neg_off=0,
                                            neg_mask=1 << 3, meta={"source": d["source"]})


# The default pool: (name, mlen, ctxlen, rnd kind, flipped word offset). The N op flips one bit of c~ (the first 32 bytes:
# the challenge no longer matches) or of z (byte 1000: inside the first polynomial of z).
DEFAULT_POOL = (
    ("max_len", MAX_MLEN, MAX_CTXLEN, "random", 1000),
    ("short_det", 32, 0, "zero", 4),
    ("mid", 300, 16, "random", 1200),
)


def build_vectors(seed: int, n: int = 4) -> tuple[KeySet, list[Vector]]:
    """Vector 0 = NIST tcId 184; then up to n-1 vectors of DEFAULT_POOL, drawn from `seed`."""
    keys, v0 = nist()
    rng = random.Random(seed)
    out = [v0]
    for name, mlen, ctxlen, rk, off in DEFAULT_POOL[: max(0, n - 1)]:
        msg, ctx = rng.randbytes(mlen), rng.randbytes(ctxlen)
        rnd = bytes(RND_BYTES) if rk == "zero" else rng.randbytes(RND_BYTES)
        sig = sign(keys.sk, msg, ctx, rnd)
        out.append(Vector(name, msg, ctx, rnd, sig, neg_off=off, neg_mask=1 << rng.randrange(32),
                          meta={"seed": seed, "rnd": rk}))
    return keys, out
