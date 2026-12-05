"""Qualification of the rig before any data counts (README.md, "Qualification").

  Q0 link      PING round trip (median <= 5 ms; otherwise the FTDI latency timer is still at 16 ms)
  Q1 golden    the board signs every vector exactly as the reference (NIST vector byte-exact); done by Rig.prepare()
  Q2 soak      N main bursts without injection: 0 failures; duty cycle of the accelerator
  Q3 idle      N x (stop, start, burst): 0 failures                                         (vendor stop/start acceptance)
  Q4 during    N x (BURST, stop at a random moment inside it, start, report), no injection: 0 failures
               -> required before timing = "during" data counts: a stop inside an operation must be transparent
  Q5 ff        N x (stop, flip one fixed flip-flop twice, start, burst): 0 failures         (vendor flip-flop acceptance)
  Q6 reset     the firmware-forced watchdog reset comes back with boot cause "forced", then a clean burst
  Q7 drills    configuration bits left in place, removed by each recovery rung (frame restore, reset)
  Q8 counts    the planner's populations equal the server's bit_count (done by the plan stage)
  Q9 timing    gate, inject_at, window readback, capture readback, burst: the time budget per fault
  Q10 bram     block-RAM positive control (host 3.5.0): a twiddle bit of each forward NTT's last layer flipped: the main
               workload fails, a reset does not help, ONE blind flip-back does. No decision from a readback: SK-RAFT
               1.0.5 and later mask block-RAM content readback (1.0.11: decisions taken from it left twiddle bits
               flipped, 2026-12-02)                                 -> required before bram data counts
  Q11 no-inject  N passes over the whole input pool with the campaign's per-fault sequence and NO injection: every
               vector's result and cycle count, a sham stop per set (idle or during), the post-check, a configuration
               audit per pass, the board's counters. 0 failures expected: the background that every campaign failure is
               measured against (not a gate)
  Q12 bram during  N x (BURST, stop inside it: one block-RAM bit flipped twice, start): 0 failed bursts (host 3.5.0: no
               readback)                                            -> required before bram targets at during count
  Q13 ff during  N x (BURST, stop inside it: one design flip-flop flipped twice, start): 0 failed bursts. Server 1.0.3
               fails it (its flip-flop inject_at overwrites DSP and block-RAM output registers device-wide, 2026-11-27)
               -> required before flip-flop targets at during timing count (not for the double_flip control itself)
  Q14 double flips  the same for every other class and timing: ess and lutram at idle and inside a burst, ff and bram at
               idle, N per cell: 0 failed bursts                    -> required before those targets count
  Q15 readback  configuration readback is true where the host relies on it: ess flips seen and restored in N columns,
               the columns written back as read leave the design clean (the frame rung), the audit finds a flip left in
               place and nothing after its flip-back, the flip-flop capture sees a flip
  Q16 end to end  the campaigns' own per-fault code (Runner.run_fault) with their settings on N targets per class at idle
               and during plus the Q10 controls: no INFRA, no programming, every fault starts clean, every flip
               flipped back, the controls fail and are gone, the audit clean at the end; the time per fault and the
               campaigns' hours
  Q17 program  the recovery ladder's last rung inside a session: programming, then a clean check and main workload
Host 3.5.0: a campaign does not start until every test it needs has passed for its design, on its SK-RAFT server
version, in a record of host 3.5.0 or later (campaign.require_qualification; campaign.required_tests).
"""
from __future__ import annotations

import csv
import random
import statistics
import time
from pathlib import Path
from typing import Callable, Optional

from . import config as C
from .board import OP_N, OP_S, OP_V, BoardError, BurstReport
from .campaign import Rig, StopRun
from .link import LinkError

# A flip-flop of the signing kernel used by the vendor acceptance of 2026-11-14 (board_fi/picked_ffs.json): far 0x1504,
# word 0, bit 12: .../grp_dataflow_fu_864/nttVer_layerVer_35_U0/i_03_fu_64_reg_n_337_[2] (in this .ll, SLICE_X21Y0).
FIXED_FF = (0x00001504, 0, 12)


def _bad(r: BurstReport) -> bool:
    return not r.clean


def q0_link(rig: Rig, n: int = 50) -> dict:
    t = sorted(rig.board.ping(0x1000 + i) * 1e3 for i in range(n))
    med = statistics.median(t)
    return {"pass": med <= 5.0, "pings": n, "median_ms": round(med, 2), "max_ms": round(t[-1], 2)}


def q2_soak(rig: Rig, n: int = 1000, log: Callable[[str], None] = print) -> dict:
    bad, duty, t0 = 0, [], time.time()
    for i in range(n):
        mr = rig.run_main()   # the campaign's main workload (one burst, or one per kind in blocked order)
        r = mr.report
        bad += mr.crashed or r is None or _bad(r)
        duty.append(r.duty if r is not None else 0.0)
        if (i + 1) % 200 == 0:
            log(f"  Q2 {i + 1}/{n}: {bad} failed")
    return {"pass": bad == 0, "bursts": n, "failed": bad, "duty": round(statistics.mean(duty), 3),
            "s_per_burst": round((time.time() - t0) / n, 4)}


def q3_idle(rig: Rig, n: int = 100) -> dict:
    bad = 0
    for _ in range(n):
        with rig.skr.frozen():
            pass
        bad += _bad(rig.check())
    return {"pass": bad == 0, "cycles": n, "failed": bad}


def q4_during(rig: Rig, n: int = 500, log: Callable[[str], None] = print) -> dict:
    """N x the main workload, the clock stopped at a random moment inside it (as a during fault would be), no injection."""
    rng = random.Random(4)
    bad, late, errors = 0, 0, []

    def stop() -> None:
        with rig.skr.frozen():
            time.sleep(0.002)

    for i in range(n):
        mr = rig.run_main(at=rig.during_at(rng), frozen=stop)   # host 3.5.3: the stop lands inside the burst
        late += mr.late
        r = mr.report
        if mr.crashed or r is None:
            bad += 1
            errors.append({"i": i, "error": mr.error or "no report", "burst": mr.burst})
            rig.board.reset()
            rig.reinit()
        elif _bad(r):
            bad += 1
            errors.append({"i": i, "failed_ops": r.failed_ops, "flags": r.flag_names(), "burst": mr.burst})
        if (i + 1) % 100 == 0:
            log(f"  Q4 {i + 1}/{n}: {bad} failed, {late} late")
    return {"pass": bad == 0, "cycles": n, "failed": bad, "late": late, "errors": errors[:10]}


def q5_ff(rig: Rig, n: int = 100, target=FIXED_FF) -> dict:
    bad = 0
    for _ in range(n):
        with rig.skr.frozen():
            rig.skr.inject_at(*target, "ff")
            rig.skr.inject_at(*target, "ff")
        bad += _bad(rig.check())
    return {"pass": bad == 0, "cycles": n, "failed": bad, "target": f"{target[0]:#x}:{target[1]}:{target[2]}"}


def q6_reset(rig: Rig, n: int = 1) -> dict:
    """N x (firmware-forced watchdog reset, inputs and watchdog again, burst): every boot must say "forced" and every
    burst be clean. N > 1 qualifies the reset before every fault (recovery.reset_before_fault; DESIGN.md, D11), which
    repeats this step tens of thousands of times per campaign."""
    bad, not_forced, no_boot, last, done = 0, 0, 0, "", 0
    for _ in range(n):
        done += 1
        boot = rig.board.reset()
        if boot is None:
            no_boot += 1
            if no_boot > 2:          # the board does not come back: no point in going on
                break
            continue
        rig.reinit()
        h = rig.board.hello()
        r = rig.check()
        not_forced += not (boot.cause == "forced" and h.boot_cause == "forced")
        bad += not r.clean
        last = boot.line
    if no_boot and n == 1:
        return {"pass": False, "error": "no boot line after RESET"}
    return {"pass": bad == 0 and not_forced == 0 and no_boot == 0 and done == n, "resets": done, "failed": bad,
            "not_forced": not_forced, "no_boot": no_boot, "boot": last}


def q7_drills(rig: Rig, runner, targets, log: Callable[[str], None] = print) -> dict:
    """One essential configuration flip per rung, run, then that rung alone repairs: frame (restore of the column read
    before the flip) must remove the flip itself; reset is drilled as the campaign uses it for an essential-bit fault:
    the bit is flipped back first (Runner._repair), and the reset clears what the fault left in the design's state (a
    reset cannot remove a configuration flip). A rung passes when the check after it is clean AND the column reads as
    before."""
    out = {}
    drills = ("frame", "reset")
    for rung, t in zip(drills, targets):
        with rig.skr.frozen():
            lo, hi = rig.skr.column_window(t.far)
            before = rig.skr.read_range(lo, hi)
            rig.skr.inject_at(t.far, t.word, t.bit, "ess")
        main = rig.check()
        if rung == "reset":
            with rig.skr.frozen():   # the campaign's repair of an essential-bit fault: flip it back
                rig.skr.inject_at(t.far, t.word, t.bit, "ess")
        used, error = None, None
        try:
            used = runner.recover(t, before, rungs=[rung])
        except Exception as e:  # noqa: BLE001 - the drill fails, but its flip must still be removed (below)
            error = f"{type(e).__name__}: {e}"
        try:
            with rig.skr.frozen():
                now = rig.skr.read_range(lo, hi)
            restored = all(now.get(f) == v for f, v in before.items())
        except Exception as e:  # noqa: BLE001 - e.g. the gate dead after the server's scrub: the clean-up decides below
            error = error or f"{type(e).__name__}: {e}"
            restored = False
        r = {"pass": error is None and restored, "restored": restored, "used": used, "main_clean": main.clean}
        if error is not None:
            r["error"] = error
        out[rung] = r
        if error is not None or not restored:
            # A failed rung may not have removed the flip. Left in place, the
            # flip carries into the next drill and the later tests (on 2026-11-19 a failed scrub left the accelerator
            # hung: Q9 got NAK busy). So put the column back, reset and check before going on.
            try:
                r["cleanup"] = _drill_cleanup(rig, lo, hi, before)
            except Exception as e:  # noqa: BLE001 - e.g. the gate stays at 0 after the server's scrub (2026-11-19)
                r["cleanup"] = {"error": f"{type(e).__name__}: {e}", "check_clean": False}
            if not r["cleanup"]["check_clean"]:
                log(f"  Q7 {rung}: {r}")
                raise StopRun(f"Q7 {rung} drill: the board is not clean after the clean-up ({r['cleanup']}); reprogram "
                              f"before more tests (fi.py selftest --qualify programs first)")
        log(f"  Q7 {rung}: {r}")
    done = [out[d] for d in drills if d in out]
    return {"pass": len(done) == len(drills) and all(r.get("pass") for r in done), "rungs": out}


def _drill_cleanup(rig: Rig, lo: int, hi: int, before: dict) -> dict:
    """Write back the configuration frames of the column that differ from `before` (clock stopped), then reset the board,
    load it again and run a check burst. Only configuration frames (block type 0) are written, never block-RAM content."""
    with rig.skr.frozen():
        now = rig.skr.read_range(lo, hi)
        bad = [f for f, w in before.items() if f >> 23 & 7 == 0 and now.get(f) != w]
        for f in bad:
            rig.skr.write_frame(f, list(before[f]))
    rig.board.reset()
    rig.reinit()
    return {"frames_written": len(bad), "check_clean": rig.check().clean}


# -- helpers of the injection tests (host 3.5.0) ---------------------------------------------------------------------------
# The only ones of a block-RAM column whose readback the server masks (1.0.11):
# bit 17 of word 4 of each 10-word slot, in every frame of the column. Informative only (Q10's readback probe).
BRAM_MASK_WORDS = (4, 14, 24, 34, 44, 54, 67, 77, 87, 97, 107, 117)


def _failed(mr) -> bool:
    """A main-workload run that did not end clean: crashed, no report, a failed operation or a hang."""
    return mr.crashed or mr.report is None or _bad(mr.report)


def _mr_text(mr) -> str:
    if mr.crashed or mr.report is None:
        return f"crashed: {mr.error or 'no report'}"
    r = mr.report
    return "clean" if r.clean else f"{r.n_fail} failed ops, flags {' '.join(r.flag_names()) or '-'}"


def _check_clean(rig: Rig) -> tuple[bool, str]:
    """One check burst: (clean, why not). A board that does not answer, or answers NAK (a hung accelerator answers
    "busy"), is not clean."""
    try:
        r = rig.check()
    except (LinkError, BoardError) as e:
        return False, f"{type(e).__name__}: {e}"
    if r.clean:
        return True, ""
    return False, f"{r.n_fail} failed ops {r.failed_ops[:8]}, flags {' '.join(r.flag_names()) or '-'}"


def _reset(rig: Rig) -> None:
    """The clock running, the firmware-forced reset, the inputs and the watchdog again. A reset changes neither the
    configuration nor block-RAM content."""
    rig.skr.thaw()
    if rig.board.reset() is None:
        raise BoardError("no boot line after RESET")
    rig.reinit()


def _recover_after(rig: Rig) -> None:
    """After a failed burst of a double-flip test: the clock running, a reset, the inputs again (nothing is left flipped)."""
    rig.skr.thaw()
    rig.board.reset()
    rig.reinit()


def _same(now: dict, before: dict) -> bool:
    return all(now.get(f) == w for f, w in before.items())


def _program(runner, why: str, log: Callable[[str], None]) -> str:
    """The last rung of the recovery ladder after a test that may have left a flip in place (only programming restores
    block-RAM content); StopRun if even that does not bring the board back."""
    from .campaign import RecoveryFailed
    log(f"  {why}: programming the FPGA (about 9 min)")
    try:
        return runner.recover(None, None, rungs=["program"])
    except RecoveryFailed as e:
        raise StopRun(f"{why}; programming did not bring the board back clean: {e}") from e


def _make_audit(rig: Rig, log: Callable[[str], None], cache_dir=None):
    """The campaign's audit (Runner.start_audit): state bits of the .ll masked, golden = two full configuration reads
    with a clean burst between."""
    from .audit import Audit, state_mask
    from .targets import LL
    ll = LL.load(C.path(rig.cfg, "skraft", "ll"), Path(cache_dir or C.HOST / ".cache"), log)
    a = Audit(rig.skr, log, state_mask(ll))
    a.golden(between=lambda: rig.check())
    return a


# A double flip whose column does not read back as before (host 3.5.1): the server's inject_at also changed other bits
# of the column. On server 1.0.3 the campaign observer saw it in 0.36 % of the ess faults (SEEN+OTHER, every one in
# minor 6 or 7 of a CLB column; 15 per campaign stayed after the flip-back and the frame rung repaired them, 2026-11-22
# runs), and on 1.0.11 Q14 hit one (0x00023407:63:6, minor 7, 2026-12-02 21:05) that failed every burst after it until
# programming. It is visible to readback, so a campaign flags the fault and repairs it; Q14 counts it and repairs it the
# same way, and fails when it is more frequent than this (6 x the rate on 1.0.3) or not repaired by the frame rung.
NOT_RESTORED_MAX = 0.02
# A double-flip test stops after this many programmings: each is about 9 min, and more say the injection is not clean.
MAX_PROGRAMS_DOUBLE_FLIPS = 2


def _cfg_column(skr, far: int) -> dict:
    """The configuration frames of the target's column window (block type 0 only: never block-RAM content)."""
    lo, hi = skr.column_window(far)
    return {f: w for f, w in skr.read_range(lo, hi).items() if (f >> 23) & 7 == 0}


def _bits_differ(now: dict, before: dict) -> int:
    return sum(bin(x ^ y).count("1") for f, w in before.items() for x, y in zip(w, now.get(f, w)))


def _repair_double_flip(rig: Rig, runner, before: Optional[dict], why: str, log: Callable[[str], None]) -> str:
    """The campaign's ladder after a double flip that broke a burst or left its column changed (Runner.recover): with a
    changed column the frame rung (its configuration frames as read before the flips written back, then a reset), as a
    campaign does for an ess fault that was not restored; else a reset; then programming. Returns the rung that brought
    the board back clean, or "none" when only programming would and there is no runner (StopRun when programming fails)."""
    try:
        if before:
            with rig.skr.frozen():
                for f, w in before.items():
                    rig.skr.write_frame(f, list(w))
            _reset(rig)
            if _check_clean(rig)[0]:
                return "frame"
        else:
            _recover_after(rig)
            if _check_clean(rig)[0]:
                return "reset"
    except (LinkError, BoardError) as e:
        log(f"  {why}: {type(e).__name__}: {e}")
    if runner is None:
        return "none"
    _program(runner, why, log)
    return "program"


def _double_flips(rig: Rig, ts: list, n: int, timing: str, seed: int, label: str,
                  log: Callable[[str], None], runner=None, column: bool = False) -> dict:
    """n x (stop the clock, at idle before the main workload or at during at a random moment inside it; flip one target
    bit twice with inject_at; start), and the main workload must end clean. The design's state is the same after the
    two flips, so any failure is an effect of the injection routine itself (as server 1.0.3's flip-flop inject_at, which
    overwrote DSP and block-RAM output registers device-wide, 2026-11-27). Cycles through the targets ts.
    Host 3.5.1: after a failure the campaign's ladder brings the board back (_repair_double_flip), so one lasting effect
    does not fail every cycle after it (2026-12-02: one ess event failed all 1,607 bursts that followed). With `column`
    (ess and lutram: inject_at rewrites a configuration frame) the target's column is read before and after the two flips
    inside the same stop: a column that did not come back is the server's visible other-bits effect (NOT_RESTORED_MAX),
    repaired by the frame rung; a failed burst whose column did come back is damage readback cannot see, and fails the
    test, as does any programming."""
    if not ts:
        return {"pass": False, "error": "no target of this class in the plan"}
    from collections import Counter
    rng = random.Random(seed)
    bad = hidden = not_restored = programs = late = done = 0
    errors, inj, rungs, stopped = [], [], Counter(), ""
    for i in range(n):
        t = ts[i % len(ts)]
        col: dict = {}

        def step() -> None:
            with rig.skr.frozen():
                if column:
                    col["before"] = _cfg_column(rig.skr, t.far)
                inj.append(rig.skr.inject_at(t.far, t.word, t.bit, t.cls))
                rig.skr.inject_at(t.far, t.word, t.bit, t.cls)
                if column:
                    col["after"] = _cfg_column(rig.skr, t.far)

        if timing == "during":
            mr = rig.run_main(at=rig.during_at(rng), frozen=step)   # host 3.5.3: the stop lands inside the burst
            late += mr.late
        else:
            step()
            mr = rig.run_main()
        done += 1
        failed = _failed(mr)
        other = _bits_differ(col["after"], col["before"]) if col.get("before") and "after" in col else 0
        if failed or other:
            bad += failed
            hidden += failed and not other
            not_restored += bool(other)
            key = f"{t.far:#010x}:{t.word}:{t.bit}"
            rung = _repair_double_flip(rig, runner, col["before"] if other else None, f"{label}: {key}", log)
            rungs[rung] += 1
            programs += rung == "program"
            e = {"i": i, "target": key, "minor": t.far & 0x7F, "info": t.info[-80:],
                 "result": _mr_text(mr) if failed else "clean", "d_ms": mr.d_ms, "recovered": rung}
            if column:
                e["other_bits"] = other
            errors.append(e)
            log(f"  {label} #{i} {key} (minor {t.far & 0x7F}): burst " + ("FAILED" if failed else "clean")
                + (f", column not restored ({other} other bits)" if other else "") + f"; recovered: {rung}")
            if rung == "none":
                stopped = f"#{i} {key}: not brought back clean without programming (no runner)"
                break
            if programs > MAX_PROGRAMS_DOUBLE_FLIPS:
                stopped = f"stopped after {programs} programmings"
                break
        if (i + 1) % 100 == 0:
            log(f"  {label} {i + 1}/{n}: {bad} failed" + (f", {late} late" if timing == "during" else "")
                + (f", {not_restored} columns not restored" if column else ""))
    ok = not stopped and hidden == 0 and programs == 0 and not_restored <= NOT_RESTORED_MAX * done
    res = {"pass": ok, "cycles": done, "failed": bad, "late": late, "targets": min(done, len(ts)),
           "inject_ms": round(statistics.median(inj), 1) if inj else None, "recovered": dict(rungs),
           "errors": errors[:10]}
    if column:
        res.update(not_restored=not_restored, failed_hidden=hidden)
    if stopped:
        res["stopped"] = stopped
    return res


# -- Q10: block-RAM positive control -----------------------------------------------------------------------------------
def _bram_readback_probe(rig: Rig, t) -> dict:
    """What the server's block-RAM content readback shows for the column of t. Informative only: nothing is decided from
    it. On 1.0.11 a column not injected since programming reads the mask (zeros, plus bit 17 of BRAM_MASK_WORDS), so a
    table bit that holds 1 reads 0."""
    with rig.skr.frozen():
        lo, hi = rig.skr.column_window(t.far)
        fr = rig.skr.read_range(lo, hi)
    vals = list(fr.values())
    ones = sum(bin(x).count("1") for v in vals for x in v)
    on_mask = sum(1 for v in vals for w in BRAM_MASK_WORDS if w < len(v) and v[w] >> 17 & 1)
    tv = (fr[t.far][t.word] >> t.bit) & 1 if t.far in fr else None
    return {"column": f"{lo:#x}-{hi:#x}", "frames": len(vals),
            "identical": bool(vals) and all(v == vals[0] for v in vals), "ones": ones, "ones_off_mask": ones - on_mask,
            "target_reads": tv, "masked": ones == on_mask}


def q10_bram(rig: Rig, runner, controls: list, log: Callable[[str], None] = print) -> dict:
    """Block-RAM flips take effect, and ONE blind flip-back removes them (host 3.5.0). No step decides anything from a
    readback: SK-RAFT 1.0.5 and later mask block-RAM content readback, and on 1.0.11 decisions taken from it left twiddle
    bits flipped (2026-12-02). For each positive-control target (controls.py: a twiddle bit of the last layer of each
    forward NTT, read in every operation that uses the NTT), from a clean start (reset, inputs, check burst):
      1. stop, inject_at, start; the main workload must FAIL (the flip takes effect);
      2. reset, check burst: must still FAIL (the effect is the flip itself: a reset does not touch block-RAM content);
      3. stop, ONE inject_at (the campaign's blind flip-back, Runner._repair), start; reset; the check burst must be clean
         (the flip-back removed it; the reset only clears a hang the flip left).
    A control still failing after the flip-back is programmed away (the board is clean again for the next tests) and
    fails Q10. Also records what the block-RAM readback shows before the first flip (informative).
    -> required before bram targets count (Runner.hold_back; campaign.require_qualification)."""
    if not controls:
        return {"pass": False, "error": "no positive-control target (qualify.bram_controls, or the last-layer zetas ROMs "
                                        "of the .ll)"}
    probe = _bram_readback_probe(rig, controls[0])
    log(f"  Q10 block-RAM readback of column {probe['column']} before any flip: " +
        ("masked (the server's mask, as on 1.0.11)" if probe["masked"] else "NOT the 1.0.11 mask") +
        f"; the control bit reads {probe['target_reads']} (informative only)")
    rows = []
    for c in controls:
        r = {"target": f"{c.far:#010x}:{c.word}:{c.bit}", "site": c.site, "info": c.info.split(":")[0]}
        if not rig.fresh().clean:
            raise StopRun(f"Q10: the board is not clean before {r['target']}, after a reset: reprogram")
        with rig.skr.frozen():
            r["inject_ms"] = round(rig.skr.inject_at(c.far, c.word, c.bit, "bram"), 1)
        mr = rig.run_main()
        r["main_failed"], r["main"] = _failed(mr), _mr_text(mr)
        _reset(rig)
        ok, why = _check_clean(rig)
        r["persists"], r["after_reset"] = not ok, why or "clean"
        with rig.skr.frozen():
            rig.skr.inject_at(c.far, c.word, c.bit, "bram")      # the blind flip-back: one inject_at, no readback
        _reset(rig)
        r["clean_after_flipback"], why = _check_clean(rig)
        if why:
            r["after_flipback"] = why
        r["ok"] = r["main_failed"] and r["persists"] and r["clean_after_flipback"]
        rows.append(r)
        log(f"  Q10 {r['info']}: main {r['main']}; after a reset {r['after_reset']}; after one flip-back "
            + ("clean" if r["clean_after_flipback"] else f"NOT clean ({why})"))
        if not r["clean_after_flipback"]:
            r["recovery"] = _program(runner, f"Q10: {r['target']} is not clean after one flip-back", log)
    return {"pass": all(r["ok"] for r in rows), "controls": len(rows),
            "failed_main": sum(r["main_failed"] for r in rows), "persisted": sum(r["persists"] for r in rows),
            "restored": sum(r["clean_after_flipback"] for r in rows), "readback": probe, "rows": rows}


# -- Q12, Q13, Q14: double flips ------------------------------------------------------------------------------------------
def q12_bram_during(rig: Rig, targets, n: int = 500, log: Callable[[str], None] = print, runner=None) -> dict:
    """Block RAM at during timing: N x the main workload stopped at a random moment, and in that stop one block-RAM bit
    flipped twice (inject_at, inject_at). The content is unchanged, so every burst must be clean: any failure is an
    effect of a block-RAM inject_at inside a running burst (other words of the frame, the held output registers). Host
    3.5.0: no readback (the server masks it); up to 3.4.1 the stop also read the column three times. On a build with
    unheld block-RAM output registers mid-burst block-RAM accesses broke ~3 % of bursts (DO_REG = 1 ports); since the
    DO_REG conversion 0 of 7,999 on server 1.0.3.
    -> required before bram targets at during timing count (Runner.hold_back)."""
    ts = [t for t in targets if t.cls == "bram"]
    if not ts:
        return {"pass": False, "error": "no bram target in the plan"}
    return _double_flips(rig, ts, n, "during", 12, "Q12", log, runner)


def q13_ff_during(rig: Rig, targets, n: int = 500, log: Callable[[str], None] = print, runner=None) -> dict:
    """Flip-flops at during timing: N x the main workload stopped at a random moment, and in that stop a design
    flip-flop flipped twice (inject_at, inject_at), so the design's state is unchanged. Every burst must be clean: any
    failure is an effect of the injection routine itself. On server 1.0.3 every flip-flop inject_at overwrote the DSP and
    block-RAM output registers of the whole device (2026-11-27), and 18.46 % of such bursts failed
    in a control run. Q5 is the same at idle, where those registers hold no live data.
    -> required before flip-flop targets at during timing count (Runner.hold_back), except in the in-burst control
    campaign itself (campaign.injection = "double_flip")."""
    ts = [t for t in targets if t.cls == "ff"]
    if not ts:
        return {"pass": False, "error": "no ff target in the plan"}
    return _double_flips(rig, ts, n, "during", 13, "Q13", log, runner)


# The cells of Q14: every class and timing the campaigns inject that Q12 (bram during) and Q13 (ff during) leave out.
Q14_CELLS = (("ess", "idle"), ("ess", "during"), ("lutram", "idle"), ("lutram", "during"), ("ff", "idle"),
             ("bram", "idle"))


def q14_double_flips(rig: Rig, targets, n: int = 300, log: Callable[[str], None] = print, runner=None) -> dict:
    """The injection routine of every other class and timing is transparent (host 3.5.0): N x a double flip per cell
    (Q14_CELLS) on drawn targets of the plan, at idle before the main workload, at during inside it; 0 failed bursts in
    every cell. A configuration or LUT-RAM inject_at rewrites a whole frame, so a server that wrote back stale or masked
    data (as its block-RAM readback is masked) would break other logic of the frame: Q14 shows it before a campaign.
    Host 3.5.1: ess and lutram read the target's column around the two flips; the server's visible other-bits effect
    (NOT_RESTORED_MAX) is counted and repaired by the frame rung, as a campaign does; damage readback cannot see fails
    (_double_flips).
    -> required before ess and lutram targets, and ff and bram at idle, count (campaign.require_qualification)."""
    cells = {}
    for i, (cls, timing) in enumerate(Q14_CELLS):
        r = _double_flips(rig, [t for t in targets if t.cls == cls], n, timing, 140 + i, f"Q14 {cls} {timing}", log,
                          runner, column=cls in ("ess", "lutram"))
        cells[f"{cls} {timing}"] = r
        log(f"  Q14 {cls} {timing}: " + (f"{r['failed']} of {r['cycles']} bursts failed, inject_at {r['inject_ms']} ms"
                                          + (f", {r['not_restored']} columns not restored ({r['failed_hidden']} failed "
                                             f"with the column restored)" if "not_restored" in r else "")
                                          + (f"; {r['stopped']}" if r.get("stopped") else "")
                                          if "cycles" in r else r.get("error", "")))
    return {"pass": all(c.get("pass") for c in cells.values()), "cycles": sum(c.get("cycles", 0) for c in cells.values()),
            "failed": sum(c.get("failed", 0) for c in cells.values()),
            "not_restored": sum(c.get("not_restored", 0) for c in cells.values()), "cells": cells}


# -- Q15: configuration readback, the audit, the flip-flop capture -------------------------------------------------------
def q15_readback(rig: Rig, runner, targets, n: int = 20, n_ff: int = 2, log: Callable[[str], None] = print,
                 cache_dir=None) -> dict:
    """What the campaigns decide from configuration readback is true on this server (host 3.5.0). The server masks
    block-RAM content readback; this shows the configuration readback is not masked where the host relies on it:
      A. the ess observer and repair, in n configuration columns of drawn ess targets (clock stopped): read the column,
         inject_at, read (exactly the target bit changed: SEEN), inject_at, read (the column as before: restored), then
         write every frame of the first read back, as the frame rung of the recovery ladder does, and read again (the
         same), then a check burst (clean). A masked read written back would clear real configuration bits;
      B. the audit (golden of two full readbacks with a clean burst between): a flip left in place is found, exactly that
         bit (read inside the same stop, then flipped back), and after the flip-back nothing differs;
      C. the flip-flop capture of the idle observer: capture, inject_at, capture sees the target flipped (n_ff targets,
         flipped back in the same stop).
    -> required before any campaign (campaign.require_qualification)."""
    from .audit import config_frames, diff_bits
    from .observer import SEEN, Observer, judge
    cols, ess = set(), []
    for t in targets:
        if t.cls == "ess" and (t.far >> 7) not in cols:
            cols.add(t.far >> 7)
            ess.append(t)
            if len(ess) >= n:
                break
    ffs = [t for t in targets if t.cls == "ff"][:n_ff]
    if not ess or not ffs:
        return {"pass": False, "error": "Q15 needs ess and ff targets in the plan"}
    skr = rig.skr
    a = {"columns": 0, "seen": 0, "restored": 0, "written_back": 0, "checks_clean": 0, "errors": []}
    for t in ess:
        with skr.frozen():
            lo, hi = skr.column_window(t.far)
            before = skr.read_range(lo, hi)
            skr.inject_at(t.far, t.word, t.bit, "ess")
            after = skr.read_range(lo, hi)
            o = judge(before, after, t.key())
            skr.inject_at(t.far, t.word, t.bit, "ess")
            back = skr.read_range(lo, hi)
            for f, w in before.items():
                if (f >> 23) & 7 == 0:
                    skr.write_frame(f, list(w))
            again = skr.read_range(lo, hi)
        ok, why = _check_clean(rig)
        restored, same = _same(back, before), _same(again, before)
        a["columns"] += 1
        a["seen"] += o.verdict == SEEN
        a["restored"] += restored
        a["written_back"] += same
        a["checks_clean"] += ok
        if o.verdict != SEEN or not restored or not same or not ok:
            e = {"target": f"{t.far:#010x}:{t.word}:{t.bit}", "column": f"{lo:#x}-{hi:#x}", "verdict": o.verdict,
                 "other_bits": o.n_other, "restored": restored, "written_back_same": same, "check": why or "clean"}
            a["errors"].append(e)
            log(f"  Q15 A: {e}")
            if not ok:
                _reset(rig)
                if not _check_clean(rig)[0]:
                    e["recovery"] = _program(runner, f"Q15: not clean after the column {lo:#x}-{hi:#x}", log)
    a["pass"] = a["columns"] == a["seen"] == a["restored"] == a["written_back"] == a["checks_clean"]
    log(f"  Q15 A: {a['columns']} columns, seen {a['seen']}, restored {a['restored']}, written back unchanged "
        f"{a['written_back']}, checks clean {a['checks_clean']}")

    audit = _make_audit(rig, log, cache_dir)
    t0 = ess[0]
    with skr.frozen():
        skr.inject_at(t0.far, t0.word, t0.bit, "ess")
        now = config_frames(skr.read_all(capture=False))
        skr.inject_at(t0.far, t0.word, t0.bit, "ess")
    found = diff_bits(audit.golden_frames, now, (audit.mask, audit.noise))
    left = audit.check()
    if left:
        audit.restore(left)
    ok, why = _check_clean(rig)
    b = {"frames": len(audit.golden_frames), "noise_bits": sum(bin(x).count("1") for m in audit.noise.values() for x in m),
         "read_s": round(audit.read_s, 1), "flip_found": [f"{f:#010x}:{w}:{x}" for f, w, x in found[:8]],
         "found_exact": set(found) == {t0.key()}, "left_after_flipback": len(left), "check_clean": ok}
    b["pass"] = b["found_exact"] and not left and ok
    log(f"  Q15 B: audit golden of {b['frames']:,} frames, {b['noise_bits']} bits change by themselves; a flip left in "
        f"place found: {b['flip_found']} (exact: {b['found_exact']}); after the flip-back {len(left)} bits differ")

    obs = rig.observer or Observer(skr, rig.cfg, log)
    c = {"targets": len(ffs), "seen": 0, "capture_s": []}
    for t in ffs:
        with skr.frozen():
            o, _ = obs.observe("ff", t.key(), lambda: skr.inject_at(t.far, t.word, t.bit, "ff"))
            skr.inject_at(t.far, t.word, t.bit, "ff")    # back: the design's state as before
        c["seen"] += o.verdict == SEEN
        c["capture_s"].append(round(o.read_ms / 2e3, 1))
    ok, why = _check_clean(rig)
    c["check_clean"] = ok
    c["pass"] = c["seen"] == c["targets"] and ok
    log(f"  Q15 C: flip-flop capture saw {c['seen']} of {c['targets']} flips ({c['capture_s']} s per capture)")
    return {"pass": a["pass"] and b["pass"] and c["pass"], "columns": a, "audit": b, "capture": c}


# -- Q16: the campaign's own per-fault code, end to end --------------------------------------------------------------------
# Observers as in campaigns/idle_all.toml and during_all.toml: ess observed; one flip-flop captured at idle (idle_all
# observes 1 %); lutram and bram never (readback cannot see LUT-RAM; the server masks block-RAM content).
Q16_OBSERVE = {"ess": 1, "ff": 0, "lutram": 0, "bram": 0}
# What the campaign files set and the qualification's configuration does not (default.toml): Q16 runs with them.
Q16_RECOVERY = {"reset_before_fault": True, "lutram_flipback": True}


def _q16_problems(rows: list[dict], ctrl_ids: set) -> list[dict]:
    out = []

    def bad(kind: str, r: dict, why="") -> None:
        out.append({"kind": kind, "id": r["id"], "cls": r["cls"], "timing": r["timing"],
                    "target": f"{r['far']}:{r['word']}:{r['bit']}", "outcome": r.get("outcome"), "why": str(why)[:120]})

    for r in rows:
        ctrl = r["id"] in ctrl_ids
        if r.get("outcome") == "INFRA":
            bad("INFRA (the injection's state unknown)", r, r.get("error", ""))
        if r.get("recovery") in ("program", "FAILED"):
            bad("needed programming", r, r.get("error", ""))
        if r.get("pre") != "reset":
            bad("the start before it was not clean", r, r.get("pre"))
        if r["cls"] == "ess" and r.get("obs"):
            # SEEN+OTHER: the server's inject_at also changed other bits of the column (NOT_RESTORED_MAX; host 3.5.1).
            # Visible, so the campaign flags the fault and its ladder repairs it: a problem only when that took
            # programming (above) or the target itself was not seen or not restored.
            if r["obs"] not in ("SEEN", "SEEN+OTHER"):
                bad("ess flip not seen", r, r["obs"])
            if r.get("restored") != 1:
                bad("ess flip-back not restored", r, f"restored {r.get('restored')}, other {r.get('restore_other')}")
        if r["cls"] == "bram" and r.get("repair") != "flipback":
            bad("bram not flipped back", r, r.get("repair"))
        if r["cls"] == "lutram" and r.get("repair") != "flipback-after" and r.get("recovery") != "program":
            bad("lutram not flipped back", r, r.get("repair"))
        if r["cls"] == "ff" and r.get("obs") and r["obs"] != "SEEN":
            bad("ff capture did not see the flip", r, r["obs"])
        if ctrl and r.get("outcome") == "LATENT":
            bad("control: the post-check after the flip-back failed", r)
        if ctrl and r["timing"] == "idle" and r.get("outcome") == "MASKED":
            bad("control: the flip had no effect", r)
    return out


def _q16_estimate(rows: list[dict], ctrl_ids: set, counts: Optional[dict], read_s: float) -> dict:
    """Seconds per fault per class and timing (the reset before the fault included), and the campaigns' hours from
    them: idle_all n = Leveugle (95 %, 1 %) of each class's population (Q8), during_all 9,604 each; 1 % of the idle
    flip-flops observed (a capture before and after), one audit read per 1,000 faults; without attach and programming."""
    from .config import CLASSES
    from .sampling import leveugle_n
    acc: dict[tuple, list] = {}
    for r in rows:
        if r["id"] in ctrl_ids or r.get("outcome") == "INFRA":
            continue
        timing = "during" if str(r["timing"]).startswith("during") else "idle"
        key = (r["cls"], timing, bool(r["cls"] == "ff" and r.get("obs")))
        acc.setdefault(key, []).append((float(r.get("t_total_ms") or 0) + float(r.get("t_pre_ms") or 0)) / 1e3)
    mean = {k: statistics.mean(v) for k, v in acc.items()}
    out = {"s_per_fault": {f"{c} {t}" + (" observed" if o else ""): round(v, 3) for (c, t, o), v in sorted(mean.items())}}
    if not counts:
        return out
    hours = {}
    for name, timing in (("idle_all", "idle"), ("during_all", "during")):
        n_of = {}
        for c in CLASSES:
            N = (counts.get(c) or {}).get("host")
            n_of[c] = leveugle_n(N if timing == "idle" else None, 0.01, 0.95) if N or timing == "during" else None
        if any(n_of[c] is None or (c, timing, False) not in mean for c in CLASSES):
            continue
        s = sum(n_of[c] * mean[(c, timing, False)] for c in CLASSES)
        if timing == "idle" and ("ff", "idle", True) in mean:
            s += round(0.01 * n_of["ff"]) * (mean[("ff", "idle", True)] - mean[("ff", "idle", False)])
        s += sum(n_of.values()) / 1000 * read_s
        hours[name] = {"faults": sum(n_of.values()), "hours": round(s / 3600, 1)}
    out["campaign_hours"] = hours
    return out


def q16_end_to_end(rig: Rig, targets, controls: list, n: int = 25, log: Callable[[str], None] = print,
                   out_dir=None, cache_dir=None, counts: Optional[dict] = None) -> dict:
    """The campaigns' own per-fault code (Runner.run_fault) on this server, end to end (host 3.5.0): n drawn targets of
    every class at idle and the same bits at during (the campaigns pair them), plus the Q10 positive controls at both
    timings, in a shuffled order, with the campaign files' settings: the reset before every fault (D11), the LUT-RAM
    flip-back, each fault's own inputs from the pool (its golden run must exist), ess observed, one flip-flop captured,
    lutram and bram unobserved. Every row goes to q16/q16_results.csv. Passes when no row is INFRA or needed programming,
    every fault started clean (the reset and check before it: nothing carried over from the fault before), every ess
    flip was seen and restored, every bram and lutram flip was flipped back, the captured flip-flop was seen, every
    control failed at idle and was gone after its flip-back, and at the end a check is clean and the audit finds no
    configuration bit changed since the start. Also gives the time per fault and the campaigns' hours.
    -> required before any campaign (campaign.require_qualification)."""
    from dataclasses import replace
    from .campaign import Runner, Store
    from .config import CLASSES
    from .observer import Observer
    if rig.pool is None:
        return {"pass": False, "error": "Q16 runs as the campaigns do, with the input pool: set workload.pool or "
                                        "qualify.pool"}
    if not rig.pool.golden_complete(rig.gk):
        return {"pass": False, "error": f"the input pool has no complete golden run for {rig.gk}: run `fi.py pool "
                                        f"campaigns\\idle_all.toml --golden` first"}
    by = {c: [t for t in targets if t.cls == c][-n:] for c in CLASSES}
    if not all(by.values()):
        return {"pass": False, "error": f"Q16 needs targets of every class in the plan, got "
                                        f"{ {c: len(v) for c, v in by.items()} }"}
    plan, ctrl_ids, k = [], set(), 0
    for timing in ("idle", "during"):
        for cls, ts in by.items():
            for j, t in enumerate(ts):
                k += 1
                obs = int(timing == "idle" and j == 0) if cls == "ff" else Q16_OBSERVE[cls]
                plan.append(replace(t, id=k, timing=timing, observe=obs, pair=-1, pos=-1))
        for c in controls:
            k += 1
            ctrl_ids.add(k)
            plan.append(replace(c, id=k, timing=timing, observe=0, pair=-1, pos=-1))
    random.Random(16).shuffle(plan)
    rec = rig.cfg["recovery"]
    saved = {key: rec.get(key) for key in Q16_RECOVERY}
    rec.update(Q16_RECOVERY)
    if rig.observer is None:
        rig.observer = Observer(rig.skr, rig.cfg, log)
    store = Store(Path(out_dir or ".") / "q16", "q16")
    rows, stopped, left, final_ok, why, audit = [], "", [], False, "", None
    t_all = time.time()
    try:
        runner = Runner(rig, store, "idle", log, cache_dir=cache_dir)
        audit = _make_audit(rig, log, cache_dir)
        for i, t in enumerate(plan):
            try:
                row = runner.run_fault(t, 1)
            except StopRun as e:
                stopped = str(e)
                log(f"  Q16 stopped at #{t.id} {t.cls} {t.timing}: {e}")
                break
            store.append(row)
            rows.append(row)
            if (i + 1) % 50 == 0:
                log(f"  Q16 {i + 1}/{len(plan)} faults, {time.time() - t_all:.0f} s")
        try:
            final_ok = rig.fresh().clean
            why = "" if final_ok else "the check after a reset is not clean"
        except (LinkError, BoardError) as e:
            why = f"{type(e).__name__}: {e}"
        left = audit.check()
        if left:
            audit.restore(left)
    finally:
        for key, v in saved.items():
            if v is None:
                rec.pop(key, None)
            else:
                rec[key] = v
    problems = _q16_problems(rows, ctrl_ids)
    for p in problems[:10]:
        log(f"  Q16 problem: {p}")
    cells: dict[str, dict] = {}
    for r in rows:
        name = ("control" if r["id"] in ctrl_ids else r["cls"]) + " " + str(r["timing"])
        o = cells.setdefault(name, {})
        o[r.get("outcome")] = o.get(r.get("outcome"), 0) + 1
    res = {"pass": not problems and not stopped and final_ok and not left and len(rows) == len(plan),
           "faults": len(rows), "planned": len(plan), "per_class": n, "controls": len(ctrl_ids),
           "n_problems": len(problems), "problems": problems[:20], "outcomes": cells, "final_check_clean": final_ok,
           "ess_other_bits": sum(1 for r in rows if r["cls"] == "ess" and r.get("obs") == "SEEN+OTHER"),
           "audit_bits": len(left), "audit_diff": [f"{f:#010x}:{w}:{b}" for f, w, b in left[:8]],
           "s": round(time.time() - t_all), "settings": "reset before every fault, LUT-RAM flip-back, pool inputs, "
           "ess observed, one flip-flop captured at idle, lutram and bram unobserved",
           **_q16_estimate(rows, ctrl_ids, counts, audit.read_s if audit is not None else 0.0),
           "file": str(store.results_p)}
    if why:
        res["final_check"] = why
    if stopped:
        res["stopped"] = stopped
    return res


# -- Q17: programming, the last rung of the recovery ladder ----------------------------------------------------------------
def q17_program(rig: Rig, runner, log: Callable[[str], None] = print) -> dict:
    """The recovery ladder's last rung inside a session (Runner.recover, "program"): program the FPGA again, the clock
    started, the inputs loaded, a clean check burst, then a clean main workload. Both campaigns need it after an INFRA
    configuration or block-RAM fault and when a reset does not bring the board back; programming is about 9 min.
    -> required before any campaign (campaign.require_qualification)."""
    from .campaign import RecoveryFailed
    t = time.time()
    try:
        used = runner.recover(None, None, rungs=["program"])
    except RecoveryFailed as e:
        return {"pass": False, "error": f"programming did not bring the board back: {e}", "program_s": round(time.time() - t)}
    s = round(time.time() - t)
    mr = rig.run_main()
    gate = rig.skr.gate_read()
    return {"pass": used == "program" and not _failed(mr) and gate == 1, "program_s": s, "main": _mr_text(mr),
            "gate": gate}


def q9_timing(rig: Rig, targets=(), n: int = 20) -> dict:
    """The time of each step of a fault on this server (no pass criterion): the clock gate, inject_at of every class
    (an even number of calls on one target, so it ends as it was), a configuration column read, the audit's full
    readback, the capture readback, the main workload, the check burst and the reset before a fault."""
    skr, T = rig.skr, time.perf_counter
    first: dict = {}
    for t in targets:
        first.setdefault(t.cls, t)
    g = []
    for _ in range(n):
        t = T()
        skr.freeze()
        skr.thaw()
        g.append((T() - t) * 1e3)
    out = {"freeze_thaw_ms": round(statistics.median(g), 2)}
    ess = first.get("ess")
    if ess is not None:
        with skr.frozen():
            inj = [skr.inject_at(ess.far, ess.word, ess.bit, "ess") for _ in range(2 * (n // 2))]
            t = T()
            lo, hi = skr.column_window(ess.far)
            out["column_frames"] = len(skr.read_range(lo, hi))
            out["column_read_ms"] = round((T() - t) * 1e3, 1)
        out["inject_cram_ms"] = round(statistics.median(inj), 2)
    with skr.frozen():
        inj = [skr.inject_at(*FIXED_FF, "ff") for _ in range(10)]
    out["inject_ff_ms"] = round(statistics.median(inj), 2)
    for cls in ("lutram", "bram"):
        t0 = first.get(cls)
        if t0 is not None:
            with skr.frozen():
                inj = [skr.inject_at(t0.far, t0.word, t0.bit, cls) for _ in range(4)]
            out[f"inject_{cls}_ms"] = round(statistics.median(inj), 2)
    with skr.frozen():
        t = T()
        skr.read_all(capture=False)
        out["full_read_s"] = round(T() - t, 2)
    with skr.frozen():
        t = T()
        skr.read_all(capture=True)
        out["capture_s"] = round(T() - t, 2)
    t = T()
    rig.run_main()
    out["main_burst_ms"] = round((T() - t) * 1e3, 1)
    t = T()
    rig.check()
    out["check_burst_ms"] = round((T() - t) * 1e3, 1)
    t = T()
    rig.fresh()
    out["reset_before_fault_ms"] = round((T() - t) * 1e3, 1)
    return out


# -- Q11: the no-injection run ---------------------------------------------------------------------------------------
# How long a sham stop holds the clock: the measured time of one inject_at into configuration (2.1 ms) and into a
# flip-flop (9.6 ms), Q9 of 2026-11-19. With the clock stopped the length should not matter; Q11 shows that it does not.
SHAM_HOLD_S = (0.002, 0.010)
# A vector's cycle count may differ from its golden one by the poll loop's phase (the firmware times an op from
# AP_START to the poll that sees AP_DONE, workload.c accel_run). 100 cycles is far below one extra signing iteration
# (the shortest signature, one iteration, takes 16,836 cycles), so a larger difference is a real change.
CYCLE_TOL = 100
VEC_FIELDS = ["pass", "k", "m", "ok", "n_fail", "flags", "sign_cycles", "verify_lo", "verify_hi", "golden_sign",
              "golden_verify", "golden_neg", "dev", "error", "ts"]
SET_FIELDS = ["pass", "k", "ms", "sham", "hold_ms", "d_ms", "late", "main_ok", "check_ok", "crashed", "error", "t_ms",
              "ts"]


def _counters(rig: Rig) -> dict:
    s = rig.board.status()
    s["crc_errors"] = rig.link.parser.crc_errors
    return s


def _temperature(rig: Rig) -> Optional[float]:
    f = getattr(rig.skr, "temperature", None)
    return f() if f is not None else None


def q11_noinject(rig: Rig, passes: int = 10, log: Callable[[str], None] = print, out_dir: Optional[Path] = None,
                 audit=None, tol: int = CYCLE_TOL, seed: int = 11, keys: Optional[int] = None) -> dict:
    """The no-injection run: `passes` times over every vector of the input pool (only its first `keys` keys when given:
    the smoke test, fi.py sequence --smoke), each set of the campaign's size loaded
    as a fault loads its inputs (Rig.use_set), with NO injection anywhere:
      1. every vector alone in a burst (S V N): the result must be correct and the cycle counts equal to the golden
         run's (within `tol`); one burst per vector, so the report's sign and verify cycles are that vector's;
      2. the set's main workload (Rig.run_main) with a sham fault, alternating per set: idle = clock stopped before
         the burst, the observer's column read, held as long as an injection; during = the column read before the
         burst, the clock stopped at a random moment inside it (as Q4) and held as long as an injection, the column
         read after it; once per pass capture = an idle stop with a full flip-flop capture readback (the observer of
         an observed flip-flop fault);
      3. the post-check burst (D6);
      4. after every pass: a full configuration readback against the golden (`audit`, the campaign's Audit), the
         firmware's counters (boots, failed ops, timeouts, bus faults, watchdog armed) and the UART's CRC errors.
    With recovery.reset_before_fault (DESIGN.md, D11) every set starts as a fault does: the reset, the set's inputs,
    the watchdog and one check burst that must be clean (Rig.fresh), before step 1; these resets are expected boots.
    Every vector and set goes to <out_dir>/q11_vectors.csv and q11_sets.csv. Passes when nothing failed, no cycle count
    moved beyond `tol`, the configuration did not change and the board never rebooted by itself. Ctrl-C ends it early;
    the result keeps what was run (pass = False). After every pass the log gives the time it took and the time to go."""
    pool = rig.pool
    if pool is None:
        return {"pass": False, "error": "Q11 needs the input pool (workload.pool, or qualify.pool)"}
    if not pool.golden_complete(rig.gk):
        return {"pass": False, "error": f"no complete golden run for {rig.gk}: fi.py pool <campaign file> --golden"}
    golden = pool.golden[rig.gk]
    w = rig.cfg["workload"]
    skr, board = rig.skr, rig.board
    nk, nm = pool.shape
    if keys:
        nk = min(nk, int(keys))
    nv = len(rig.vectors)
    sets = [tuple(sorted({(j + i) % nm for i in range(nv)})) for j in range(0, nm, nv)]
    col = skr.column_window(FIXED_FF[0])      # the observer's column read at idle: a column of the signing kernel
    fv = fs = wv = ws = None
    if out_dir is not None:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        fv = open(out_dir / "q11_vectors.csv", "w", newline="", encoding="utf-8")
        fs = open(out_dir / "q11_sets.csv", "w", newline="", encoding="utf-8")
        wv, ws = csv.DictWriter(fv, VEC_FIELDS), csv.DictWriter(fs, SET_FIELDS)
        wv.writeheader()
        ws.writeheader()

    n_vec = n_set = 0
    fail = {"vector_runs": 0, "main_bursts": 0, "post_checks": 0, "loads": 0, "crashes": 0}
    shams = {"idle": 0, "during": 0, "capture": 0, "late": 0}
    cyc = {"exact": 0, "within_tol": 0, "outside_tol": 0, "max_dev": 0}
    first: dict[tuple, tuple] = {}
    unstable: set[tuple] = set()
    moved: list[dict] = []
    errors: list[dict] = []
    per_pass: list[dict] = []
    audit_bits, audit_passes = 0, []
    temps: list[float] = []
    resets = 0
    routine = C.reset_before_fault(rig.cfg)   # D11: the reset before every fault, here before every set
    routine_resets = 0
    if routine:
        fail["pre_checks"] = 0
    c0 = _counters(rig)
    t_all = time.time()
    interrupted, stopped = False, ""

    def note(e: dict) -> None:
        if len(errors) < 50:
            errors.append(e)

    def recover(where: str) -> None:
        """After a crash or a hang: reset the board and load the current set again (as Q4)."""
        nonlocal resets
        resets += 1
        board.reset()
        rig.reinit()
        log(f"  Q11 {where}: reset and reloaded")

    def vector_run(p: int, k: int, i: int, m: int) -> None:
        nonlocal n_vec
        g = golden[f"{k}:{m}"]
        gs, gv, gn = g["sign_cycles"], g["verify_cycles"], g["neg_cycles"]
        row = {"pass": p + 1, "k": k, "m": m, "golden_sign": gs, "golden_verify": gv, "golden_neg": gn,
               "ts": time.strftime("%H:%M:%S")}
        r, err = None, ""
        try:
            bid, _ = board.burst_start(1, 1 << i, OP_S | OP_V | OP_N, rig.flags, w["sign_timeout_cycles"],
                                       w["verify_timeout_cycles"])
            r = board.burst_wait(bid, max(1.0, 4 * (gs + gv + gn) / 1e8 + 0.5))
        except (LinkError, BoardError) as e:
            err = f"{type(e).__name__}: {e}"
        n_vec += 1
        ok = r is not None and r.clean and r.n_done == 3
        if r is not None:
            lo, hi = min(gv, gn), max(gv, gn)
            dev = max(abs(r.cyc_sign[0] - gs), abs(r.cyc_sign[1] - gs), abs(r.cyc_verify[0] - lo),
                      abs(r.cyc_verify[1] - hi))
            row.update(n_fail=r.n_fail, flags=" ".join(r.flag_names()), sign_cycles=r.cyc_sign[0],
                       verify_lo=r.cyc_verify[0], verify_hi=r.cyc_verify[1], dev=dev)
            if ok:
                cyc["max_dev"] = max(cyc["max_dev"], dev)
                if dev == 0:
                    cyc["exact"] += 1
                if dev <= tol:
                    cyc["within_tol"] += 1
                else:
                    cyc["outside_tol"] += 1
                    if len(moved) < 20:
                        moved.append({"pass": p + 1, "vector": f"{k}:{m}", "dev": dev, "sign": r.cyc_sign[0],
                                      "golden_sign": gs})
                vals = (r.cyc_sign[0], r.cyc_verify[0], r.cyc_verify[1])
                if first.setdefault((k, m), vals) != vals:
                    unstable.add((k, m))
        row.update(ok=int(ok), error=err)
        if wv is not None:
            wv.writerow(row)
        if not ok:
            fail["vector_runs"] += 1
            note({"pass": p + 1, "vector": f"{k}:{m}", "error": err,
                  "failed_ops": r.failed_ops if r is not None else None,
                  "flags": r.flag_names() if r is not None else None})
            if r is None or r.hang:
                fail["crashes"] += 1
                recover(f"vector {k}:{m}")

    def set_run(p: int, k: int, ms: tuple, sham: str, rng: random.Random) -> None:
        nonlocal n_set
        hold = rng.choice(SHAM_HOLD_S)
        row = {"pass": p + 1, "k": k, "ms": ".".join(map(str, ms)), "sham": sham, "hold_ms": round(hold * 1e3, 1),
               "ts": time.strftime("%H:%M:%S")}

        def stop() -> None:
            with skr.frozen():
                time.sleep(hold)

        if sham == "idle":
            with skr.frozen():           # as an idle fault: stop, the observer's column read, an injection's time
                skr.read_range(*col)
                time.sleep(hold)
            mr = rig.run_main()
        elif sham == "capture":
            with skr.frozen():           # as an observed idle flip-flop fault: a full capture readback (~11 s)
                skr.read_all(capture=True)
                time.sleep(hold)
            mr = rig.run_main()
        else:
            # as an observed during fault: the column read before the burst, the stop inside it, the read after it
            with skr.frozen():
                skr.read_range(*col)
            mr = rig.run_main(at=rig.during_at(rng), frozen=stop)   # host 3.5.3: the stop lands inside the burst
            row["d_ms"], row["late"] = mr.d_ms, int(mr.late)
            shams["late"] += int(mr.late)
            with skr.frozen():
                skr.read_range(*col)
        shams[sham] += 1
        n_set += 1
        main_ok = not mr.crashed and mr.report is not None and mr.report.clean
        row.update(main_ok=int(main_ok), crashed=int(mr.crashed), error=mr.error, t_ms=mr.t_ms)
        if not main_ok:
            fail["main_bursts"] += 1
            note({"pass": p + 1, "set": f"k{k}:{row['ms']}", "sham": sham, "error": mr.error,
                  "failed_ops": mr.report.failed_ops if mr.report is not None else None,
                  "flags": mr.report.flag_names() if mr.report is not None else None})
        check_ok = None
        if mr.crashed or mr.report is None or mr.report.hang:
            fail["crashes"] += 1
            recover(f"set k{k}:{row['ms']}")
        else:
            try:
                check_ok = rig.check().clean
            except (LinkError, BoardError) as e:
                check_ok = False
                row["error"] = (row["error"] + f"; post-check: {e}").strip("; ")
                fail["crashes"] += 1
                recover(f"post-check k{k}:{row['ms']}")
            if not check_ok:
                fail["post_checks"] += 1
                note({"pass": p + 1, "set": f"k{k}:{row['ms']}", "post_check": "not clean"})
        row["check_ok"] = "" if check_ok is None else int(check_ok)
        if ws is not None:
            ws.writerow(row)

    try:
        for p in range(passes):
            t_pass = time.time()
            rng = random.Random(seed * 1000 + p)
            before = sum(fail.values()), cyc["outside_tol"]
            for k in range(nk):
                for j, ms in enumerate(sets):
                    try:
                        if routine:
                            routine_resets += 1
                            if not rig.fresh(k, ms).clean:
                                fail["pre_checks"] += 1
                                note({"pass": p + 1, "set": f"k{k}:{ms}", "pre_check": "not clean after the reset"})
                        else:
                            rig.use_set(k, ms)
                    except (LinkError, BoardError) as e:
                        fail["loads"] += 1
                        note({"pass": p + 1, "load": f"k{k}:{ms}", "error": f"{type(e).__name__}: {e}"})
                        rig.cur_set = None
                        recover(f"loading k{k}:{ms}")
                        rig.use_set(k, ms)      # a second failure ends Q11 (below)
                    for i, m in enumerate(ms):
                        vector_run(p, k, i, m)
                    # one set per pass gets the capture sham (a different key each pass); the others alternate
                    sham = "capture" if (k, j) == (p % nk, 0) else ("idle", "during")[(p + j) % 2]
                    set_run(p, k, ms, sham, rng)
                if fv is not None:
                    fv.flush()
                    fs.flush()
            bits = []
            if audit is not None:
                bits = audit.check()
                if bits:
                    audit_bits += len(bits)
                    audit_passes.append(p + 1)
                    note({"pass": p + 1, "audit": [f"{f:#010x}:{wd}:{b}" for f, wd, b in bits[:8]], "n": len(bits)})
                    audit.restore(bits)
                    rig.check()
            temp = _temperature(rig)
            if temp is not None:
                temps.append(temp)
            c = _counters(rig)
            pp = {"pass": p + 1, "failed": sum(fail.values()) - before[0],
                  "cycles_outside_tol": cyc["outside_tol"] - before[1], "audit_bits": len(bits),
                  "boots": c["boots"] - c0["boots"], "temperature_c": temp, "s": round(time.time() - t_pass, 1)}
            per_pass.append(pp)
            togo = (time.time() - t_all) / (p + 1) * (passes - p - 1)
            log(f"  Q11 pass {p + 1}/{passes}: {pp['failed']} failed, {pp['cycles_outside_tol']} cycle counts off, "
                f"audit {len(bits)} bits, boots +{pp['boots']}" + (f", {temp:.1f} C" if temp is not None else "") +
                f", {pp['s']:.0f} s" + (f"; about {togo / 60:.0f} min to go" if p + 1 < passes else ""))
    except KeyboardInterrupt:
        interrupted = True
        log("  Q11 interrupted: the result keeps what ran")
    except (LinkError, BoardError, StopRun) as e:
        stopped = f"{type(e).__name__}: {e}"
        log(f"  Q11 stopped: {stopped}")
    finally:
        for f in (fv, fs):
            if f is not None:
                f.close()

    try:
        c1 = _counters(rig)
        board_d = {k: c1[k] - c0[k] for k in ("boots", "failed_ops", "timeouts", "bus_faults", "crc_errors")}
        board_d["wdt_armed"] = c1["wdt_armed"]
        board_d["resets_by_q11"] = resets
        board_d["routine_resets"] = routine_resets
    except (LinkError, BoardError) as e:
        board_d = {"error": f"{type(e).__name__}: {e}"}
    n_fail = sum(fail.values())
    # Every reboot must be one of Q11's own resets (after a failure, or before a set with reset_before_fault); a timeout
    # or a bus fault the firmware counted is a failure too.
    clean_board = "error" not in board_d and board_d["boots"] == resets + routine_resets and bool(board_d["wdt_armed"]) \
        and board_d["timeouts"] == 0 and board_d["bus_faults"] == 0
    ok = (not interrupted and not stopped and len(per_pass) == passes and n_fail == 0 and cyc["outside_tol"] == 0
          and audit_bits == 0 and clean_board)
    res = {"pass": ok, "reset_before_fault": routine, "passes": len(per_pass), "planned": passes,
           "vectors_per_pass": nk * nm, **({"keys": nk} if keys else {}),
           "sets_per_pass": nk * len(sets), "vector_runs": n_vec, "sets": n_set, "failed": fail, "shams": shams,
           "cycles": {**cyc, "tol": tol, "vectors_unstable": len(unstable), "outside": moved},
           "audit": ({"reads": len(per_pass), "bits": audit_bits, "passes_with_diff": audit_passes}
                     if audit is not None else "off"),
           "board": board_d, "temperature_c": [min(temps), max(temps)] if temps else None,
           "s_per_pass": round((time.time() - t_all) / max(1, len(per_pass)), 1), "per_pass": per_pass,
           "errors": errors}
    if n_fail == 0 and n_vec:   # the rule of three: 0 in N gives a one-sided 95 % upper bound of 3 / N
        res["upper_95"] = {"per_vector_run": round(3 / n_vec, 8), "per_set": round(3 / max(1, n_set), 8)}
    if interrupted:
        res["interrupted"] = True
    if stopped:
        res["stopped"] = stopped
    if out_dir is not None:
        res["files"] = [str(out_dir / "q11_vectors.csv"), str(out_dir / "q11_sets.csv")]
    return res


# -- the report of a qualification session (<stem>_summary.md, like a campaign's) -----------------------------------------
CHECKS = {
    "Q0": "PING round trip over the UART (median at most 5 ms)",
    "Q1": "every vector of the loaded set signed and verified byte-exact against the reference",
    "Q2": "main bursts, no clock stop, no injection",
    "Q3": "clock stopped and started between bursts (idle), then a burst",
    "Q4": "clock stopped at a random moment inside a burst (during), no injection",
    "Q5": "one fixed flip-flop flipped twice with the clock stopped, then a burst",
    "Q6": "firmware-forced watchdog reset (N times): boot cause forced, then a clean burst",
    "Q7": "configuration bits left in place, removed by each recovery rung",
    "Q8": "the planner's populations against the server's bit counts (within 2 %)",
    "Q9": "time of each step of a fault (no pass criterion)",
    "Q10": "twiddle-bit flips fail the workload, also after a reset, until ONE blind flip-back (no readback)",
    "Q11": "the whole input pool with the campaign's per-fault sequence, no injection",
    "Q12": "a block-RAM bit flipped twice inside a running burst: no burst broken",
    "Q13": "a design flip-flop flipped twice inside a running burst: no burst broken",
    "Q14": "double flips of ess and lutram (idle and inside a burst), ff and bram (idle): no burst broken",
    "Q15": "configuration readback: ess flips seen and restored, columns written back, the audit, the capture",
    "Q16": "the campaigns' own per-fault code on every class and timing, with their settings",
    "Q17": "programming inside a session (the last recovery rung), then a clean workload",
}


def _cell(r: dict, name: str) -> tuple:
    """(n, failed, detail) of one test for the table; n and failed are None where they do not apply."""
    if "error" in r and "pass" in r and not r.get("pass"):
        return None, None, f"error: {r['error']}"
    if name == "Q0":
        return r.get("pings"), None, f"median {r.get('median_ms')} ms, max {r.get('max_ms')} ms"
    if name == "Q1":
        return r.get("vectors"), 0 if r.get("pass") else None, (f"firmware {r.get('firmware')}; main burst "
                                                                f"{r.get('burst_ms')} ms, duty {r.get('duty', 0):.0%}")
    if name == "Q2":
        return r.get("bursts"), r.get("failed"), f"duty {r.get('duty')}, {r.get('s_per_burst')} s per burst"
    if name in ("Q3", "Q4", "Q5"):
        d = {"Q4": f"late stops {r.get('late')}", "Q5": f"flip-flop {r.get('target')}"}.get(name, "")
        return r.get("cycles"), r.get("failed"), d
    if name == "Q12":
        if "seen" in r:              # a record of host 3.4.x (read, flip, read, flip back, read)
            return r.get("cycles"), r.get("failed"), f"host 3.4 test: seen {r.get('seen')}, restored {r.get('restored')}"
        return r.get("cycles"), r.get("failed"), (f"late stops {r.get('late')}, {r.get('targets')} block-RAM bits, "
                                                  f"inject_at {r.get('inject_ms')} ms")
    if name == "Q13":
        return r.get("cycles"), r.get("failed"), (f"late stops {r.get('late')}, {r.get('targets')} design flip-flops, "
                                                  f"inject_at {r.get('inject_ms')} ms")
    if name == "Q14":
        return r.get("cycles"), r.get("failed"), "; ".join(
            f"{k} {v.get('failed', '-')}/{v.get('cycles', '-')}"
            + (f" ({v['not_restored']} column{'s' if v['not_restored'] != 1 else ''} not restored, repaired: "
               f"{', '.join(f'{x} {y}' for x, y in v.get('recovered', {}).items())})" if v.get("not_restored") else "")
            + (f" (STOPPED: {v['stopped']})" if v.get("stopped") else "")
            for k, v in r.get("cells", {}).items())
    if name == "Q15":
        a, b, c = r.get("columns", {}), r.get("audit", {}), r.get("capture", {})
        n = (a.get("columns") or 0) + 1 + (c.get("targets") or 0)
        bad = ((a.get("columns") or 0) - min(a.get(k, 0) for k in ("seen", "restored", "written_back", "checks_clean"))
               + (0 if b.get("pass") else 1) + (c.get("targets", 0) - c.get("seen", 0)))
        return n, bad, (f"{a.get('columns')} columns: seen {a.get('seen')}, restored {a.get('restored')}, written back "
                        f"unchanged {a.get('written_back')}; audit: flip found {b.get('found_exact')}, after the flip-back "
                        f"{b.get('left_after_flipback')} bits; capture saw {c.get('seen')} of {c.get('targets')}")
    if name == "Q16":
        h = r.get("campaign_hours", {})
        return r.get("faults"), r.get("n_problems"), (
            f"{r.get('faults')} of {r.get('planned')} faults, {r.get('controls')} control faults; final check "
            + ("clean" if r.get("final_check_clean") else "NOT clean") + f", audit {r.get('audit_bits')} bits"
            + ("; " + ", ".join(f"{k} about {v['hours']} h" for k, v in h.items()) if h else ""))
    if name == "Q17":
        return 1, 0 if r.get("pass") else 1, f"programmed in {r.get('program_s')} s; main workload {r.get('main')}"
    if name == "Q6":
        n = r.get("resets", 1)
        if "resets" in r:            # host 3.2.0: Q6:N
            bad = r.get("failed", 0) + r.get("not_forced", 0) + r.get("no_boot", 0)
        else:                        # a record of an earlier host: one reset
            bad = 0 if r.get("pass") else 1
        return n, bad, str(r.get("boot", ""))
    if name == "Q7":
        rungs = r.get("rungs", {})
        run = {k: v for k, v in rungs.items() if isinstance(v, dict) and v.get("pass") is not None}

        def word(v) -> str:
            if not isinstance(v, dict) or v.get("pass") is None:
                return "skipped"
            return "pass" if v["pass"] else "FAIL"
        return len(run), sum(1 for v in run.values() if not v["pass"]), ", ".join(f"{k} {word(v)}"
                                                                                for k, v in rungs.items())
    if name == "Q8":
        parts = []
        for k, v in r.get("counts", {}).items():
            s = v.get("server")
            h, raw = v.get("host", v.get("host_raw", 0)), v.get("host_raw", 0)
            parts.append(f"{k} {raw:,} / " + (f"{s:,}" if isinstance(s, int) else str(s))
                         + (f" ({h:,} injected)" if h != raw else ""))
        return len(parts), 0 if r.get("pass") else None, "; ".join(parts) + (" (host / server; injected: after the "
                                                                              "population rules' exclusions)")
    if name == "Q9":
        return None, None, ", ".join(f"{k} {v}" for k, v in r.items() if v is not None)
    if name == "Q10":
        if "controls" not in r:      # a record of host 3.4.x (seen and restored by readback)
            t = r.get("targets", 0)
            return t, max(t - r.get("seen", 0), t - r.get("restored", 0)), "host 3.4 test (readback)"
        t = r.get("controls", 0)
        rb = r.get("readback", {})
        return t, sum(1 for x in r.get("rows", []) if not x.get("ok")), (
            f"main failed {r.get('failed_main')}, still failing after a reset {r.get('persisted')}, clean after one "
            f"flip-back {r.get('restored')}; block-RAM readback " + ("masked" if rb.get("masked") else "not masked"))
    if name == "Q11":
        f = r.get("failed", {})
        c = r.get("cycles", {})
        a = r.get("audit")
        d = (f"{r.get('passes')} of {r.get('planned')} passes, {r.get('sets')} sets with a sham stop"
             + (", each after a reset (D11)" if r.get("reset_before_fault") else "") + "; cycle counts "
             f"outside +-{c.get('tol')}: {c.get('outside_tol')}; audit "
             + ("off" if a == "off" or not isinstance(a, dict) else f"{a.get('bits')} bits"))
        return r.get("vector_runs"), sum(f.values()) if f else None, d
    return None, None, ""


def _bound(n, failed) -> str:
    """One-sided 95 % upper bound of the failure rate for 0 failures in n (the rule of three, 3 / n)."""
    return f"{3 / n:.2g}" if failed == 0 and n and n >= 10 else "-"


def write_summary(path: Path, rec: dict, stem: str = "") -> Path:
    """The readable report of one qualification record (<stem>_qualify.json), next to it."""
    tests, secs = rec.get("tests", {}), rec.get("seconds", {})
    order = sorted(tests, key=lambda k: int(k[1:]) if k[1:].isdigit() else 99)
    failed = [k for k in order if isinstance(tests[k], dict) and "pass" in tests[k] and not tests[k]["pass"]]
    spec_names = [x.strip().partition(":")[0].upper() for x in str(rec.get("spec", "")).split(",") if x.strip()]
    not_run = [k for k in spec_names if k not in tests and k != "Q1"]
    total = rec.get("total_s")
    head = (f"Rig selftest of design {str(rec.get('design_id', ''))[:16]}: "
            f"`fi.py selftest --qualify --q {rec.get('spec', '')}`. SK-RAFT server {rec.get('server')}, firmware "
            f"{rec.get('firmware')}, host {rec.get('host')}. Started {rec.get('started', '-')}, ended "
            f"{rec.get('created', '-')}" + (f" ({total / 60:.0f} min with attach and programming)." if total else "."))
    verdict = "PASS" if not failed else "FAIL (" + ", ".join(failed) + ")"
    smoke = bool(rec.get("smoke"))
    if smoke:
        head = head.replace("`fi.py selftest --qualify --q", "`fi.py sequence --smoke`, tests `", 1)
        if rec.get("golden"):
            head += f" The pool's golden run was recorded in this session first ({rec['golden']})."
    L = [f"# {'Smoke test' if smoke else 'Qualification'} {stem}", "", head, "",
         f"**Result: {verdict}**. " + (
             "A smoke test: every test with small counts, to show the rig works end to end before the real run. It is "
             "NOT a qualification: it lies in results\\smoke, which no campaign reads, and the real run qualifies with "
             "the full counts." if smoke else
             "Campaigns read the latest record of each test of this design made with the same SK-RAFT server version "
             "(host 3.5.0 or later) and do not start until every test they need has passed "
             "(campaign.require_qualification); Q9 and Q11 gate nothing.") + (
             f" Not run (the session stopped): {', '.join(not_run)}." if not_run else ""),
         "", "## Tests", "",
         "| test | what it checks | n | failed | result | 95 % upper bound | detail | time (s) |",
         "|---|---|---|---|---|---|---|---|"]
    for k in order:
        r = tests[k]
        if not isinstance(r, dict):
            continue
        n, nf, d = _cell(r, k)
        res = "-" if "pass" not in r else ("pass" if r["pass"] else "FAIL")
        ns = "-" if n is None else f"{n:,}"
        fs = "-" if nf is None else str(nf)
        L.append(f"| {k} | {CHECKS.get(k, '')} | {ns} | {fs} | {res} | {_bound(n, nf)} | {d.replace('|', '/')} | "
                 f"{secs.get(k, '-')} |")
    L += ["", "The upper bound is the one-sided 95 % bound of the failure rate when no failure was seen in n trials "
          "(the rule of three, 3 / n; shown for n of at least 10). n counts pings (Q0), vectors (Q1), bursts (Q2), "
          "stop cycles (Q3 to Q5, Q12 to Q14), recovery rungs run (Q7), classes (Q8), control bits (Q10), "
          "single-vector bursts (Q11), columns, the audit and captures (Q15) and faults (Q16; failed = problems "
          "found)."]

    r = tests.get("Q11")
    if isinstance(r, dict) and "vector_runs" in r:
        f, c, sh, a, bd = r["failed"], r["cycles"], r["shams"], r["audit"], r.get("board", {})
        nv = max(1, r["vector_runs"])
        end = (" (interrupted)" if r.get("interrupted") else "") + (f" (stopped: {r['stopped']})" if r.get("stopped") else "")
        if a == "off" or not isinstance(a, dict):
            aud = "off"
        else:
            aud = f"{a['reads']} full readbacks, {a['bits']} bits changed" + (
                f" (passes {a['passes_with_diff']})" if a["passes_with_diff"] else "")
        temp = r.get("temperature_c")
        L += ["", "## Q11: the no-injection run", "",
              f"- Passes: {r['passes']} of {r['planned']}, {r['vectors_per_pass']:,} vectors and {r['sets_per_pass']:,} sets per "
              f"pass, {r.get('s_per_pass')} s per pass{end}.",
              f"- Vector runs: {r['vector_runs']:,}, each vector alone in a burst: sign, verify, verify of a tampered "
              f"signature.",
              f"- Sets: {r['sets']:,}, each " + ("started by a reset, its inputs and a clean check burst (D11), then "
                                                    if r.get("reset_before_fault") else "") +
              f"with a sham fault and the post-check: idle {sh['idle']:,}, during "
              f"{sh['during']:,} (late {sh['late']}), capture {sh['capture']:,}.",
              "- Failures: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in f.items()) + ".",
              f"- Cycle counts against the golden run: exact {c['exact']:,} of {nv:,} ({c['exact'] / nv:.1%}), within "
              f"+-{c['tol']} {c['within_tol']:,}, outside {c['outside_tol']:,}; largest difference {c['max_dev']} "
              f"cycles; vectors whose counts changed between passes: {c['vectors_unstable']:,}.",
              f"- Configuration audit: {aud}.",
              "- Board over Q11: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in bd.items()) + ".",
              "- Die temperature: " + (f"{temp[0]:.1f} to {temp[1]:.1f} C" if temp else "not read") + "."]
        if "upper_95" in r:
            u = r["upper_95"]
            L.append(f"- 95 % upper bounds (0 failures): {u['per_vector_run']:.2g} per vector run, {u['per_set']:.2g} "
                     f"per set.")
        L += ["", "| pass | failed | cycle counts off | audit bits | boots | temperature (C) | time (s) |",
              "|---|---|---|---|---|---|---|"]
        for pp in r.get("per_pass", []):
            t = pp.get("temperature_c")
            ts = "-" if t is None else f"{t:.1f}"
            L.append(f"| {pp['pass']} | {pp['failed']} | {pp['cycles_outside_tol']} | {pp['audit_bits']} | "
                     f"{pp['boots']} | {ts} | {pp['s']} |")
        if c.get("outside"):
            L += ["", "Cycle counts outside the tolerance (first 20): " + "; ".join(
                f"pass {m['pass']} vector {m['vector']} sign {m['sign']} (golden {m['golden_sign']}, difference "
                f"{m['dev']})" for m in c["outside"]) + "."]
        if r.get("errors"):
            L += ["", "First failures (up to 10):", ""] + [f"- `{e}`" for e in r["errors"][:10]]
        if r.get("files"):
            L += ["", "Every vector run and set: " + ", ".join(f"`{Path(x).name}`" for x in r["files"]) + "."]

    r = tests.get("Q10")
    if isinstance(r, dict) and r.get("rows"):
        rb = r.get("readback", {})
        L += ["", "## Q10: block-RAM positive control", "",
              f"Block-RAM readback of column {rb.get('column')} before any flip: {rb.get('frames')} frames, "
              + ("all identical, " if rb.get("identical") else "") + f"{rb.get('ones')} ones, "
              f"{rb.get('ones_off_mask')} of them off the mask positions; the control bit reads {rb.get('target_reads')}"
              + (" (the server's mask: nothing is decided from it)." if rb.get("masked") else "."), "",
              "| control | target | main workload with the flip | check after a reset | check after ONE flip-back | ok |",
              "|---|---|---|---|---|---|"]
        for x in r["rows"]:
            L.append(f"| {x.get('info')} | {x.get('target')} | {x.get('main')} | {x.get('after_reset')} | "
                     + ("clean" if x.get("clean_after_flipback") else f"NOT clean: {x.get('after_flipback')}")
                     + f" | {'yes' if x.get('ok') else 'NO'} |")

    r = tests.get("Q14")
    if isinstance(r, dict) and r.get("cells"):
        L += ["", "## Q14: double flips per class and timing", "",
              "| cell | stops | failed | inject_at (ms) | 95 % upper bound |", "|---|---|---|---|---|"]
        for k, v in r["cells"].items():
            L.append(f"| {k} | {v.get('cycles', '-')} | {v.get('failed', v.get('error', '-'))} | "
                     f"{v.get('inject_ms', '-')} | {_bound(v.get('cycles'), v.get('failed'))} |")

    r = tests.get("Q15")
    if isinstance(r, dict) and r.get("columns"):
        a, b, c = r["columns"], r.get("audit", {}), r.get("capture", {})
        L += ["", "## Q15: configuration readback", "",
              f"- Columns: {a.get('columns')}, flip seen exactly {a.get('seen')}, restored by the flip-back "
              f"{a.get('restored')}, written back as read and unchanged {a.get('written_back')}, check clean after "
              f"{a.get('checks_clean')}.",
              f"- Audit: golden of {b.get('frames', 0):,} configuration frames, {b.get('noise_bits')} bits change by "
              f"themselves, {b.get('read_s')} s per read; a flip left in place found as {b.get('flip_found')} "
              f"(exactly the flip: {b.get('found_exact')}); after the flip-back {b.get('left_after_flipback')} bits "
              f"differ.",
              f"- Flip-flop capture: {c.get('seen')} of {c.get('targets')} flips seen, {c.get('capture_s')} s per "
              f"capture."]
        if a.get("errors"):
            L += ["", "Columns with a problem:", ""] + [f"- `{e}`" for e in a["errors"][:10]]

    r = tests.get("Q16")
    if isinstance(r, dict) and "faults" in r:
        L += ["", "## Q16: the campaigns' per-fault code, end to end", "",
              f"- {r['faults']} of {r['planned']} faults ({r.get('per_class')} per class at idle and the same bits at "
              f"during, plus {r.get('controls')} control faults), {r.get('s')} s; settings: {r.get('settings')}.",
              "- Outcomes: " + "; ".join(f"{k}: " + ", ".join(f"{o} {n}" for o, n in v.items())
                                         for k, v in sorted(r.get("outcomes", {}).items())) + ".",
              "- At the end: check " + ("clean" if r.get("final_check_clean") else f"NOT clean ({r.get('final_check')})")
              + f", audit {r.get('audit_bits')} configuration bits changed"
              + (f" ({', '.join(r['audit_diff'])})" if r.get("audit_diff") else "") + ".",
              f"- Problems: {r.get('n_problems')}" + (f" (stopped: {r['stopped']})" if r.get("stopped") else "") + "."]
        if r.get("problems"):
            L += [""] + [f"- `{x}`" for x in r["problems"][:20]]
        spf = r.get("s_per_fault", {})
        if spf:
            L += ["", "| class and timing | seconds per fault |", "|---|---|"] + [f"| {k} | {v} |" for k, v in spf.items()]
        hrs = r.get("campaign_hours")
        if hrs is not None:
            L += [""] + [(f"- {k}: {hrs[k]['faults']:,} faults, about {hrs[k]['hours']} h (the mean time per fault above, "
                          f"1 % of the idle flip-flops captured, one audit per 1,000 faults; plus about 14 min to attach "
                          f"and program).") if k in hrs else
                         f"- {k}: not estimated (a class without an unobserved fault at that timing in Q16)"
                         for k in ("idle_all", "during_all")]
        if r.get("file"):
            L += ["", f"Every fault: `{Path(r['file']).name}` in the `q16` folder."]

    r = tests.get("Q8")
    if isinstance(r, dict) and r.get("counts"):
        L += ["", "## Q8: populations", "", "| class | host (drawn from) | host before exclusions | server |",
              "|---|---|---|---|"]
        for k, v in r["counts"].items():
            s = v.get("server")
            ss = f"{s:,}" if isinstance(s, int) else str(s)
            L.append(f"| {k} | {v.get('host', 0):,} | {v.get('host_raw', 0):,} | {ss} |")

    r = tests.get("Q9")
    if isinstance(r, dict) and r:
        L += ["", "## Q9: time per step of a fault", "", "| step | value |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in r.items() if v is not None]

    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path
