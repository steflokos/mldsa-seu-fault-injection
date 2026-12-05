"""The differential test of the accelerator against the reference (thesis Ch4, "Execution on the Board"; host 3.3.0).

Each trial draws a fresh key pair (dilithium-py key_derive from a 32-byte seed), a message of 1 to 1,024 bytes, a context
of 0 to 255 bytes and rnd (random; every eighth trial all zero, the deterministic variant), then on the board:
  S  SIGN: status 0, ret_out 0, and the signature equal to the reference's byte for byte;
  V  VERIFY of the reference signature: accepted (ver_out 0); the reference accepts the board's signature too;
  N  VERIFY of the signature with one random bit flipped: the board rejects it exactly when the reference does
     (a flipped bit is rejected in practice; the criterion is agreement with the reference, not the code).
The first trials are the boundary cases (message 1 and 1,024 bytes x context 0 and 255 bytes). No injection: run it on
the FI build with the clock running (Vivado gate_start.tcl, or --skraft, which programs through SK-RAFT and starts it).

The 500 trials in the thesis ran on an earlier build (accelerator synthesized for 100 MHz); this repeats them on the
FI build (HLS target 200 MHz), the one the campaigns injected (pass 0, T22).
"""
from __future__ import annotations

import csv
import json
import random
import statistics
import time
from pathlib import Path
from typing import Callable, Optional

from . import __version__, ref
from .board import Board

BOUNDARY = ((1, 0), (1024, 255), (1, 255), (1024, 0))   # (message bytes, context bytes)
FIELDS = ["i", "case", "key_seed", "mlen", "ctxlen", "rnd", "sign_status", "sign_ret", "sign_cycles", "sig_equal",
          "ref_accepts_board_sig", "ver_valid", "ver_status", "ver_cycles", "neg_byte", "neg_bit", "ver_neg",
          "ref_accepts_neg", "neg_agree", "ok", "error"]


def _keypair(seed: bytes) -> ref.KeySet:
    pk, sk = ref._ml().key_derive(seed)
    return ref.KeySet(sk, pk)


def draw(i: int, rng: random.Random) -> dict:
    """The inputs of trial i (boundary cases first)."""
    if i < len(BOUNDARY):
        mlen, ctxlen = BOUNDARY[i]
        case = f"boundary m{mlen} c{ctxlen}"
    else:
        mlen, ctxlen = rng.randint(1, ref.MAX_MLEN), rng.randint(0, ref.MAX_CTXLEN)
        case = "random"
    seed = rng.randbytes(32)
    msg, ctx = rng.randbytes(mlen), rng.randbytes(ctxlen)
    zero = i % 8 == 7
    rnd = bytes(ref.RND_BYTES) if zero else rng.randbytes(ref.RND_BYTES)
    nbit = rng.randrange(ref.SIG_BYTES * 8)
    return {"case": case, "seed": seed, "msg": msg, "ctx": ctx, "rnd": rnd, "zero": zero, "neg_bit": nbit}


def one(board: Board, i: int, d: dict, timeout: float = 2.0) -> dict:
    keys = _keypair(d["seed"])
    msg, ctx, rnd = d["msg"], d["ctx"], d["rnd"]
    row = {"i": i, "case": d["case"], "key_seed": d["seed"].hex(), "mlen": len(msg), "ctxlen": len(ctx),
           "rnd": "zero" if d["zero"] else rnd.hex(), "error": ""}
    try:
        board.load_keys(keys)
        exp = ref.sign(keys.sk, msg, ctx, rnd)
        s = board.sign(msg, ctx, rnd, timeout=timeout)
        row.update(sign_status=s["status"], sign_ret=s["ret"], sign_cycles=s["cycles"], sig_equal=int(s["sig"] == exp),
                   ref_accepts_board_sig=int(ref.verify(keys.pk, msg, ctx, s["sig"])))
        v = board.verify(exp, msg, ctx, timeout=timeout)
        row.update(ver_valid=v["ver"], ver_status=v["status"], ver_cycles=v["cycles"])
        neg = bytearray(exp)
        byte, bit = divmod(d["neg_bit"], 8)
        neg[byte] ^= 1 << bit
        neg = bytes(neg)
        n = board.verify(neg, msg, ctx, timeout=timeout)
        ref_neg = ref.verify(keys.pk, msg, ctx, neg)
        row.update(neg_byte=byte, neg_bit=bit, ver_neg=n["ver"], ref_accepts_neg=int(ref_neg),
                   neg_agree=int((n["ver"] == 0) == ref_neg and n["status"] == 0))
        row["ok"] = int(s["status"] == 0 and s["ret"] == 0 and s["sig"] == exp and row["ref_accepts_board_sig"] == 1
                        and v["status"] == 0 and v["ver"] == 0 and row["neg_agree"] == 1)
    except Exception as e:  # noqa: BLE001 - a link or board error is a failed trial, recorded, and the run goes on
        row["ok"] = 0
        row["error"] = f"{type(e).__name__}: {e}"
    return row


def run(board: Board, out_dir: Path, n: int = 500, seed: int = 20261126, log: Callable[[str], None] = print,
        meta: Optional[dict] = None) -> dict:
    """n trials; results.csv (one row per trial, fsynced) and summary.json / summary.md in out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    h = board.hello()
    rng = random.Random(seed)
    rows, t0 = [], time.time()
    with open(out_dir / "trials.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, FIELDS, extrasaction="ignore")
        wr.writeheader()
        for i in range(n):
            r = one(board, i, draw(i, rng))
            rows.append(r)
            wr.writerow(r)
            f.flush()
            if not r["ok"]:
                log(f"  trial {i} ({r['case']}, m{r['mlen']} c{r['ctxlen']}): FAILED {r.get('error') or ''}".rstrip())
            if (i + 1) % 50 == 0:
                log(f"  {i + 1}/{n}: {sum(1 - x['ok'] for x in rows)} failed")
    ok = sum(r["ok"] for r in rows)
    sc = [r["sign_cycles"] for r in rows if "sign_cycles" in r]
    vc = [r["ver_cycles"] for r in rows if "ver_cycles" in r]
    summary = {
        "created": time.strftime("%Y-%m-%d %H:%M:%S"), "host": __version__, "firmware": h.build, "seed": seed,
        "trials": n, "passed": ok, "failed": n - ok, "minutes": round((time.time() - t0) / 60, 1),
        "boundary_cases": [r["case"] for r in rows if r["case"] != "random"],
        "boundary_passed": all(r["ok"] for r in rows if r["case"] != "random"),
        "deterministic_trials": sum(r["rnd"] == "zero" for r in rows),
        "mlen": [min(r["mlen"] for r in rows), max(r["mlen"] for r in rows)],
        "ctxlen": [min(r["ctxlen"] for r in rows), max(r["ctxlen"] for r in rows)],
        "sign_cycles": [min(sc), round(statistics.median(sc)), max(sc)] if sc else [],
        "verify_cycles": [min(vc), round(statistics.median(vc)), max(vc)] if vc else [],
        "negatives_rejected_by_reference": sum(r.get("ref_accepts_neg") == 0 for r in rows),
        **(meta or {}),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    md = [f"# Differential trials ({summary['created']})", "",
          f"- **{ok} of {n} passed** ({n - ok} failed); firmware `{h.build}`, host {__version__}, seed {seed}.",
          f"- Boundary cases: {', '.join(summary['boundary_cases'])}: "
          f"{'all passed' if summary['boundary_passed'] else 'NOT all passed'}.",
          f"- Messages {summary['mlen'][0]}-{summary['mlen'][1]} bytes, contexts {summary['ctxlen'][0]}-"
          f"{summary['ctxlen'][1]} bytes, {summary['deterministic_trials']} trials with rnd = 0.",
          f"- Sign cycles min / median / max: {summary['sign_cycles']}; verify: {summary['verify_cycles']}.",
          f"- Design: {summary.get('design_id', 'not recorded (UART only: the bitstream programmed by hand)')}."]
    (out_dir / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    log(f"trials: {ok} of {n} passed -> {out_dir}")
    return summary
