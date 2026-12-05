"""Command line: python fi.py <command> ...   (README.md)

  campaign   a campaign file (campaigns/*.toml) end to end, in a dated folder under results/:
               fi.py campaign campaigns/idle_all.toml --dry      offline: resolved config, n of N per class, time
               fi.py campaign campaigns/idle_all.toml --dry --live the same with the populations counted on the board
               fi.py campaign campaigns/idle_all.toml            plan -> run -> report (no qualification: it reads
                                                                 the latest selftest --qualify record of its design)
               fi.py campaign --resume <results folder>          continue it (the frozen config of that folder)
  sequence   everything with one command (host 3.5.0), resumable by running it again:
               fi.py sequence campaigns/idle_all.toml campaigns/during_all.toml
             offline preflight (design, firmware, instrumentation list, hold pass, pool, agreed settings), the pool's
             golden run if missing, the qualification if incomplete (plus qualify.background Q11 passes), then each
             campaign: new, resumed, or skipped when done. --dry shows the plan and attaches nothing.
               fi.py sequence campaigns/idle_all.toml campaigns/during_all.toml --smoke
             the smoke test before the real run (~20 min, ~28 with the golden run): the same preflight, then ONE
             session that programs, records the pool's golden run if missing (kept for the real run), and runs every
             test Q0-Q17 with small counts (qualify.smoke). Written to results/smoke/, which no campaign reads: it
             qualifies nothing.
  selftest   UART only (no SK-RAFT): HELLO, round trip, golden check of every vector, refusals, a clean burst
  selftest --qualify [--q Q0,...]   the rig qualification Q0-Q17 in ONE SK-RAFT session, recorded per design and
             server version in results/qualification/; a campaign does not start until every test it needs has passed
             (host 3.5.0, campaign.require_qualification; README.md)
  selftest --qualify --q full       the complete selftest report: every test with larger n, Q11 16 passes (qualify.full)
  soak       UART only: N bursts without injection
  trials     the differential test against the reference: random keys, messages of 1-1,024 bytes, contexts of
             0-255 bytes, rnd; S byte-exact, V accepts, a one-bit-flipped signature rejected as the reference does
               fi.py trials                 UART only: the FI bitstream programmed and the clock started by hand
               fi.py trials --skraft        program through SK-RAFT first (attach and programming, ~14 min)
  pool       the input pool of a campaign (DESIGN.md, D3 / D7):
               fi.py pool campaigns/idle_all.toml --build   the keys, messages and golden signatures (host only, ~2 min)
               fi.py pool campaigns/idle_all.toml --golden  program, then every vector once on the board (resumable)
               fi.py pool campaigns/idle_all.toml           what the pool holds and which golden runs it has
  report     summary of a campaign folder, or the report of a qualification folder (results/qualification/...)
  status     planned / done / to go, and the resume state
Global: --config file.toml, --set section.key=value (repeatable), --port.
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path
from typing import Optional

from . import __version__
from . import config as C
from . import qualify as Q
from .board import BoardError
from .campaign import (Rig, Runner, StopRun, Store, apply_qualification, build_populations, design_fingerprint,
                       find_qualification, find_snapshot, fingerprint_id, plan_campaign, qualification_dir,
                       qualification_line, qualification_missing, spec_cells, write_snapshot)
from .skr import GateError
from .link import LinkError, Nak
from .pool import Pool, PoolError, golden_run
from .sampling import resolve, t_value
from .state import CampaignState
from .stats import final_rates, update_index, write_summary

HOST = Path(__file__).resolve().parent.parent
CACHE = HOST / ".cache"
# What --resume may change besides board.*: the reprogram budget. The data do not depend on it, and a campaign that
# used up a frozen budget could otherwise never finish (README.md, "Resume").
RESUME_KEYS = ("recovery.max_programs", "recovery.max_programs_total")


class Log:
    def __init__(self):
        self.files = []

    def __call__(self, s: str) -> None:
        line = time.strftime("%H:%M:%S ") + s
        print(line, flush=True)
        for f in self.files:
            f.write(line + "\n")
            f.flush()

    def to(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.files.append(open(path, "a", encoding="utf-8"))

    def close(self) -> None:
        for f in self.files:
            f.close()
        self.files = []


def _cfg(a) -> dict:
    sets = list(a.set or [])
    if a.port:
        sets.append(f'board.port="{a.port}"')
    return C.load(a.config, sets)


# ------------------------------------------------------------------------------------------------------------------------
def cmd_qualify(a, cfg, log) -> int:
    """selftest --qualify: ONE SK-RAFT session (attach + program) running the rig qualification (qualify.py), recorded
    per design in results/qualification/<stem>/<stem>_qualify.json. Campaigns read the latest record of each test of
    their design and SK-RAFT server version (host 3.5.0 or later) and do not start until every test they need has passed
    (campaign.require_qualification, campaign.required_tests).
    With a.smoke (fi.py sequence --smoke): the smoke test. The same session with small counts, recorded in results/smoke/
    with "smoke": true (find_qualification never reads it); the pool's golden run, if missing, is recorded first in the
    same session (it is checked against the reference vector by vector, so the real run keeps it); Q11 runs only the
    first SMOKE_Q11_KEYS keys of the pool."""
    smoke = bool(getattr(a, "smoke", False))
    paths = {k: C.path(cfg, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}
    for k, p in paths.items():
        if not p.exists():
            print(f"configuration: skraft.{k}: {p} is missing")
            return 8
    fp = design_fingerprint(paths)
    did = fingerprint_id(fp)
    qc = cfg.get("qualify", {})
    spec = a.q or qc.get("tests", DEFAULT_TESTS)
    if spec.strip().lower() == "full":   # the complete selftest report
        spec = qc.get("full", FULL_TESTS)
    try:
        names = {n for n, _ in _parse_q(spec)}
    except ValueError as e:
        print(f"--q {spec}: {e}")
        return 8
    if names & {"Q11", "Q16"} and not cfg["workload"].get("pool"):
        # Q11 runs the whole input pool, Q16 each fault with its own inputs as a campaign does: the campaigns' pool
        # (qualify.pool) unless workload.pool names one. The whole session then runs with it (Q1 checks its first set).
        cfg["workload"]["pool"] = cfg.get("qualify", {}).get("pool", "")
    golden_needed = False
    if names & {"Q11", "Q16"}:
        # their pool needs the board's golden run of this design (fi.py pool --golden): say so now, not after attaching
        # and programming (about 14 min); the smoke test records it in its own session instead
        try:
            pool = Pool.load(C.path(cfg, "workload", "pool"))
        except (OSError, ValueError, PoolError) as e:
            print(f"Q11 / Q16 need the input pool: {e}")
            return 8
        nk, nm = pool.shape
        golden_needed = not any(k.endswith("|" + did) and len(v) == nk * nm for k, v in pool.golden.items())
        if golden_needed and not smoke:
            print(f"Q11 and Q16 run the input pool, and it has no complete golden run for this design ({did}): run "
                  f"`fi.py pool campaigns\\idle_all.toml --golden` first (it programs the board), or leave Q11 and Q16 "
                  f"out with --q")
            return 8
    stem = f"{time.strftime('%Y-%m-%d_%H%M')}_{did[:8]}"
    rd = C.path(cfg, "campaign", "results_dir").resolve()
    store = Store((rd / "smoke" if smoke else qualification_dir(rd)) / stem, stem)
    log.to(store.dir / "session.log")
    store.write_manifest({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": "smoke" if smoke else "qualification",
                          "tests": spec, "design_fingerprint": fp, "design_id": did, "pblock": cfg["skraft"]["pblock"],
                          "host": __version__, "config": cfg})
    word = "SMOKE TEST" if smoke else "QUALIFY"
    rig = Rig(cfg, log)
    t_start, times = time.time(), {}
    try:
        rig.open_skraft(program=not a.no_program)
        t = time.time()
        info = rig.prepare()  # Q1, the golden check
        times["Q1"] = round(time.time() - t, 1)
        log(f"Q1 golden: firmware {info['build']}, every vector byte-exact; main burst {info['burst_ms']} ms, "
            f"duty {info['duty']:.0%}")
        golden_rec = None
        if golden_needed and rig.pool is not None and not rig.pool.golden_complete(rig.gk):
            # the smoke test only: the pool's golden run in this session, before any injection (as fi.py pool --golden)
            nk, nm = rig.pool.shape
            pool_path = C.path(cfg, "workload", "pool")
            log(f"the pool's golden run of {nk * nm} vectors for {rig.gk} (about 7 min; kept for the real run)")
            t = time.time()
            try:
                golden_run(rig.board, rig.pool, rig.gk, log, save=lambda: rig.pool.save(pool_path))
            except PoolError as e:
                log(f"{word} FAIL: golden run: {e}")
                return 1
            rig.pool.save(pool_path)
            rig.cur_set = None
            rig.reinit()
            times["golden"] = round(time.time() - t, 1)
            golden_rec = f"{len(rig.pool.golden[rig.gk])} vectors, every signature byte-exact, {times['golden']:.0f} s"
            log(f"GOLDEN RUN PASS: {golden_rec}")
        need = qualify_draws(names)
        # Q8 counts every class of the region against the server; Q7, Q9 and Q12 to Q16 inject into drawn targets
        classes = list(need) + ([c for c in ("ess", "ff", "lutram", "bram") if c not in need] if "Q8" in names else [])
        q8 = None
        if classes:
            t = time.time()
            pops, counts = build_populations(rig, classes, CACHE)   # StopRun when a class is off by more than 2 %
            times["Q8"] = round(time.time() - t, 1)
            q8 = {"pass": True, "counts": counts}
            if need:
                store.write_plan(pops.draw(need, int(cfg["campaign"].get("seed", 1)), 0, "by-class"))
        runner = Runner(rig, store, "idle", log, cache_dir=CACHE)
        res = run_qualify(rig, runner, store, spec, log, times=times, q8=q8, smoke=smoke)
        res["Q1"] = {"pass": True, "vectors": len(info["vectors"]), "firmware": info["build"],
                     "burst_ms": info["burst_ms"], "duty": info["duty"]}
        rec = {"created": time.strftime("%Y-%m-%d %H:%M:%S"),
               "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t_start)), "design_fingerprint": fp,
               "design_id": did, "server": rig.skr.version, "firmware": info["build"], "host": __version__, "spec": spec,
               "seconds": times, "total_s": round(time.time() - t_start), "tests": res}
        if smoke:
            rec["smoke"] = True
            if golden_rec:
                rec["golden"] = golden_rec
        out = store.dir / f"{stem}_qualify.json"
        out.write_text(json.dumps(rec, indent=1, default=str), encoding="utf-8")
        log(f"report: {Q.write_summary(store.summary_p, rec, stem)}")
        ok = all(r.get("pass") for r in res.values() if isinstance(r, dict) and "pass" in r)
        log(("smoke test: " if smoke else "qualification: ") + ", ".join(
            f"{k} {'pass' if r.get('pass') else 'FAIL'}" for k, r in res.items() if isinstance(r, dict) and "pass" in r))
        log(f"record: {out}")
        if smoke:
            log("SMOKE TEST " + ("PASS: the rig works end to end; the real run (run_campaigns.cmd) qualifies with the full "
                                 "counts" if ok else "FAIL: fix this before the real run (read the summary next to the "
                                 "record)"))
        else:
            log("QUALIFY " + ("PASS" if ok else "FAIL (a campaign does not start until every test it needs has passed)"))
        return 0 if ok else 1
    except (LinkError, BoardError, StopRun) as e:
        log(f"{word} FAIL: {type(e).__name__}: {e}")
        return 1
    finally:
        rig.close()


# The qualification of host 3.5.0 (qualify.py; README.md): everything both campaigns need on the
# server in use. The default (about 1 h with attach and programming) and the complete report (--q full).
DEFAULT_TESTS = "Q0,Q2:200,Q3:100,Q4:500,Q5:100,Q6:100,Q7,Q8,Q9,Q10,Q12:500,Q13:500,Q14:300,Q15,Q16:25,Q17"
FULL_TESTS = ("Q0,Q2:1000,Q3:1000,Q4:5000,Q5:1000,Q6:1000,Q7,Q8,Q9,Q10,Q12:4000,Q13:2000,Q14:1000,Q15:50,Q16:100,"
              "Q17,Q11:16")
# The smoke test (fi.py sequence --smoke): every test once with small counts, about 5 min of tests after the ~8 min of
# programming (plus ~7 min for the golden run when it is missing, and ~8 min for Q17's own programming). Q11 runs one
# pass over the first SMOKE_Q11_KEYS keys of the pool. Not a qualification (results/smoke/).
SMOKE_TESTS = "Q0,Q2:20,Q3:20,Q4:50,Q5:20,Q6:5,Q7,Q8,Q9,Q10,Q12:50,Q13:50,Q14:10,Q15:5,Q16:3,Q11:1,Q17"
SMOKE_Q11_KEYS = 4


def qualify_draws(names: set) -> dict:
    """Targets drawn for the qualification's plan, per class: Q7 and Q9 a few; Q12 to Q16 cycle through up to 1,000
    drawn bits of a class (Q16 takes its n from the end of each class)."""
    need: dict[str, int] = {}

    def at_least(cls: str, k: int) -> None:
        need[cls] = max(need.get(cls, 0), k)

    if names & {"Q7", "Q9"}:
        at_least("ess", 3)
    if "Q9" in names:
        at_least("lutram", 1)
        at_least("bram", 1)
    if "Q12" in names:
        at_least("bram", 1000)
    if "Q13" in names:
        at_least("ff", 1000)
    if names & {"Q14", "Q16"}:
        for c in ("ess", "ff", "lutram", "bram"):
            at_least(c, 1000)
    if "Q15" in names:
        at_least("ess", 1000)
        at_least("ff", 10)
    return need


def cmd_selftest(a, cfg, log) -> int:
    if a.qualify:
        return cmd_qualify(a, cfg, log)
    rig = Rig(cfg, log)
    res = {}
    try:
        b = rig.board.wait_boot(0.5)
        if b:
            res["boot"] = b.line
        res["Q0_link"] = Q.q0_link(rig)
        log(f"Q0 link: {res['Q0_link']}")
        info = rig.prepare()
        res["Q1_golden"] = info
        log(f"Q1 golden: firmware {info['build']}, boot {info['boot_cause']} #{info['boots']}; every vector byte-exact; "
            f"main burst {info['burst_ms']} ms, accelerator duty {info['duty']:.0%}")
        for v in info["vectors"]:
            log(f"   {v['name']:12s} mlen {v['mlen']:4d} ctx {v['ctxlen']:3d}  sign {v['sign_cycles']:>8,} cycles  "
                f"ret {v['ret']}  flipped-signature code {v['neg_code']}")
        ref_ok = True
        for name, fn in (("empty message", lambda: rig.board.sign(b"", b"", bytes(32))),
                         ("unknown command", lambda: rig.link.request(0x7F, b""))):
            try:
                fn()
                ref_ok = False
                log(f"   refusal {name}: NOT refused")
            except Nak as e:
                log(f"   refusal {name}: {e}")
        res["refusals_ok"] = ref_ok
        mr = rig.run_main()
        r = mr.report
        res["burst"] = {"ops": r.n_done, "failed": r.n_fail, "ms": round(r.total_cycles / 1e5, 2), "duty": round(r.duty, 3),
                        "bursts": len(mr.parts), "workload": info["workload"], "busy_share": info["busy_share"]}
        log(f"main workload ({info['workload']}): {r.n_done} ops, {r.n_fail} failed, {r.total_cycles / 1e5:.1f} ms; "
            f"busy time " + ", ".join(f"{k} {v:.0%}" for k, v in info["busy_share"].items() if v))
        ok = res["Q0_link"]["pass"] and ref_ok and r.clean and not mr.crashed
        if not res["Q0_link"]["pass"]:
            log("WARNING: round trip above 5 ms: set the FTDI latency timer of the COM port to 1 ms")
        log("SELFTEST " + ("PASS" if ok else "FAIL"))
        print("RESULT " + json.dumps(res, default=str))
        return 0 if ok else 1
    except (LinkError, BoardError) as e:
        log(f"SELFTEST FAIL: {type(e).__name__}: {e}")
        log("  no answer at all? the clock gate is stopped after programming (software/firmware/README.md, step 8.2)")
        return 1
    finally:
        rig.close()


def cmd_pool(a, cfg, log) -> int:
    """pool [campaign file] [--build] [--golden]: the input pool (DESIGN.md, D3 / D4 / D7)."""
    if a.file:
        sets = list(getattr(a, "set", None) or [])
        if getattr(a, "port", None):
            sets.append(f'board.port="{a.port}"')
        cfg = C.load_campaign(Path(a.file), sets)
    w = cfg["workload"]
    if not w.get("pool"):
        print('workload.pool is empty: give the campaign file (campaigns/idle_all.toml) or --set workload.pool="..."')
        return 8
    path = C.path(cfg, "workload", "pool")
    log.to(path.with_suffix(".log"))
    if a.build:
        if path.exists() and not a.force:
            log(f"{path} exists; --force builds it again (and drops its golden runs)")
        else:
            nk, nm, seed = int(w["pool_keys"]), int(w["pool_messages"]), int(w["pool_seed"])
            log(f"building the pool: {nk} keys x {nm} messages, seed {seed}")
            pool = Pool.build(seed, nk, nm, log)
            pool.save(path)
            log(f"pool {path}: {nk * nm} vectors, {path.stat().st_size / 1e6:.0f} MB, digest {pool.digest()}")
    if not path.exists():
        print(f"{path} does not exist: fi.py pool <campaign file> --build")
        return 8
    if a.golden:
        rig = Rig(cfg, log)
        try:
            if not a.no_program:
                rig.open_skraft(program=True)
            info = rig.prepare()
            nk, nm = rig.pool.shape
            log(f"golden check of the first set passed (firmware {info['build']}); golden run of {nk * nm} vectors "
                f"for {rig.gk}")
            golden_run(rig.board, rig.pool, rig.gk, log, save=lambda: rig.pool.save(path))
            rig.pool.save(path)
            rig.cur_set = None
            rig.reinit()
            log(f"GOLDEN RUN PASS: {len(rig.pool.golden[rig.gk])} vectors, every signature byte-exact, every valid "
                f"signature accepted, every tampered one rejected")
        except PoolError as e:
            log(f"GOLDEN RUN FAIL: {e}")
            return 1
        except (LinkError, BoardError) as e:
            log(f"GOLDEN RUN FAIL: {type(e).__name__}: {e} (resumable: run it again)")
            return 1
        finally:
            rig.close()
    pool = Pool.load(path)
    nk, nm = pool.shape
    print(f"pool {path}: seed {pool.seed}, {nk} keys x {nm} messages, digest {pool.digest()}")
    for gk, g in pool.golden.items():
        print(f"  golden run {gk}: {len(g)} of {nk * nm} vectors" + (" (complete)" if len(g) == nk * nm else ""))
    if not pool.golden:
        print("  no golden run yet: fi.py pool <campaign file> --golden")
    return 0


def cmd_soak(a, cfg, log) -> int:
    rig = Rig(cfg, log)
    try:
        rig.prepare()
        r = Q.q2_soak(rig, a.bursts, log)
        log(f"soak: {r}")
        return 0 if r["pass"] else 1
    finally:
        rig.close()


def cmd_trials(a, cfg, log, rig: Optional[Rig] = None) -> int:
    """The differential test against the reference (trials.py): UART only (the clock started with Vivado's
    sw/tools/gate_start.tcl), or --skraft (program through SK-RAFT, which starts the clock)."""
    from . import trials as TR
    rig = rig or Rig(cfg, log)
    try:
        fp = design_fingerprint(rig)
        meta = {"design_id": fingerprint_id(fp), "design_fingerprint": fp, "bit": str(C.path(cfg, "skraft", "bit"))}
        if a.skraft:
            rig.open_skraft(program=True)
            meta["programmed"] = "by this run, through SK-RAFT"
        else:
            meta["programmed"] = "by hand (UART only): the design id is that of the configured bitstream"
            try:
                rig.board.ping()
            except (LinkError, BoardError) as e:
                log(f"no answer from the board ({type(e).__name__}: {e}). Program the FI bitstream and start the clock "
                    f"(Vivado Hardware Manager, source sw/tools/gate_start.tcl), or run with --skraft.")
                return 3
        out = C.path(cfg, "campaign", "results_dir").resolve() / f"{time.strftime('%Y-%m-%d_%H%M')}_trials"
        log.to(out / "session.log")
        log(f"differential trials: {a.n} trials, seed {a.seed}, design {meta['design_id']} ({meta['programmed']})")
        s = TR.run(rig.board, out, a.n, a.seed, log, meta)
        return 0 if s["failed"] == 0 else 1
    finally:
        rig.close()


def _parse_q(spec: str) -> list[tuple[str, int | None]]:
    """"Q0,Q2:200,Q11:20" -> [("Q0", None), ("Q2", 200), ("Q11", 20)]; a count that is not a whole number is refused."""
    out = []
    for item in spec.split(","):
        name, _, n = item.strip().partition(":")
        name, n = name.strip().upper(), n.strip()
        if not name:
            continue
        if n and not n.isdigit():
            raise ValueError(f"{name}:{n}: the count must be a whole number")
        out.append((name, int(n) if n else None))
    return out


def run_qualify(rig: Rig, runner: Runner, store: Store, spec: str, log, times: Optional[dict] = None,
                q8: Optional[dict] = None, smoke: bool = False) -> dict:
    """The tests of `spec` in its order. Q1 (Rig.prepare) and Q8 (build_populations) run before, in cmd_qualify; the
    result of Q8 comes in as `q8`. `times` gets the seconds of each test."""
    res = {}
    fp = store.manifest().get("design_id", "") if store.manifest_p.exists() else ""
    plan = store.plan() if store.plan_p.exists() else []
    ctrl: dict = {}

    def controls() -> list:
        """The block-RAM positive controls (controls.py), found once for Q10 and Q16."""
        if "list" not in ctrl:
            from .controls import bram_controls
            ctrl["list"] = bram_controls(rig.cfg, CACHE, log)
            log(f"block-RAM controls: " + "; ".join(f"{t.far:#010x}:{t.word}:{t.bit} {t.info.split(':')[0]}"
                                                    for t in ctrl["list"]))
        return ctrl["list"]

    # Errors that end the session: the rig itself failed (UART, board, gate, server), or a test could not undo a flip.
    # The test is recorded as failed, the tests after it do not run, and the record is still written (cmd_qualify).
    stop_errors = (LinkError, BoardError, StopRun, GateError,
                   getattr(getattr(rig.skr, "_sk", None), "SkraftError", GateError))
    for name, n in _parse_q(spec):
        if name == "Q1":
            continue
        log(f"--- {name}")
        t0 = time.time()
        try:
            start = _clean_start(rig, runner, name, log) if name != "Q8" else ""
            r = _one_test(name, n, rig, runner, store, plan, controls, log, q8, smoke)
            if start and isinstance(r, dict):
                r["start"] = start
            stop = ""
        except stop_errors as e:
            stop = f"{type(e).__name__}: {e}"
            r = {"pass": False, "error": f"stopped: {stop}"}
            try:
                rig.skr.thaw()
            except Exception:  # noqa: BLE001 - the session ends anyway
                pass
        res[name] = r
        if times is not None and name != "Q8":
            times[name] = round(time.time() - t0, 1)
        if isinstance(r, dict) and "pass" in r:
            runner.state.qualify(name, r, fp, getattr(rig.skr, "version", ""))
        log(f"{name}: {json.dumps(r, default=str)}")
        store.event(f"QUALIFY {name} {json.dumps(r, default=str)}")
        if stop:
            log(f"QUALIFY stopped in {name}: {stop}; the tests after it did not run (reprogram before anything else)")
            break
    (store.dir / f"qualify_{time.strftime('%Y%m%d_%H%M%S')}.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def _clean_start(rig: Rig, runner: Runner, name: str, log) -> str:
    """Every test starts from a clean board (host 3.5.1): one check burst; if it is not clean, what an earlier test left
    (2026-12-02: Q14's lasting damage failed Q15's first column) is cleared by a reset, else by programming. Returns ""
    when the board was clean, else "reset" or "program" (recorded in the test's result as "start")."""
    ok, why = Q._check_clean(rig)
    if ok:
        return ""
    log(f"  the board is not clean before {name} ({why}): left by an earlier test; a reset")
    try:
        Q._reset(rig)
        if Q._check_clean(rig)[0]:
            return "reset"
    except (LinkError, BoardError) as e:
        log(f"  reset before {name}: {type(e).__name__}: {e}")
    Q._program(runner, f"not clean before {name}", log)
    return "program"


def _one_test(name: str, n, rig: Rig, runner: Runner, store: Store, plan: list, controls, log, q8,
              smoke: bool = False) -> dict:
    """One test of run_qualify."""
    if name == "Q8":
        r = q8 if q8 is not None else {"pass": False, "error": "Q8 counts the populations: fi.py selftest --qualify"}
    elif name == "Q0":
        r = Q.q0_link(rig)
    elif name == "Q2":
        r = Q.q2_soak(rig, n or 200, log)
    elif name == "Q3":
        r = Q.q3_idle(rig, n or 100)
    elif name == "Q4":
        r = Q.q4_during(rig, n or 500, log)
    elif name == "Q5":
        r = Q.q5_ff(rig, n or 100)
    elif name == "Q6":
        r = Q.q6_reset(rig, n or 1)
    elif name == "Q7":
        ess = [t for t in plan if t.cls == "ess"][-3:]
        r = Q.q7_drills(rig, runner, ess, log) if len(ess) == 3 else {"pass": False, "error": "needs a plan with ess"}
    elif name == "Q9":
        r = Q.q9_timing(rig, plan)
    elif name == "Q10":
        try:
            cs = controls()
        except (OSError, ValueError) as e:
            return {"pass": False, "error": f"no block-RAM positive controls: {e}"}
        r = Q.q10_bram(rig, runner, cs, log)
    elif name == "Q12":
        r = Q.q12_bram_during(rig, plan, n or 500, log, runner)
    elif name == "Q13":
        r = Q.q13_ff_during(rig, plan, n or 500, log, runner)
    elif name == "Q14":
        r = Q.q14_double_flips(rig, plan, n or 300, log, runner)
    elif name == "Q15":
        r = Q.q15_readback(rig, runner, plan, n or 20, log=log, cache_dir=CACHE)
    elif name == "Q16":
        try:
            cs = controls()
        except (OSError, ValueError) as e:
            return {"pass": False, "error": f"no block-RAM positive controls: {e}"}
        r = Q.q16_end_to_end(rig, plan, cs, n or 25, log, out_dir=store.dir, cache_dir=CACHE,
                             counts=(q8 or {}).get("counts"))
    elif name == "Q17":
        r = Q.q17_program(rig, runner, log)
    elif name == "Q11":
        runner.start_audit()   # the campaign's audit: golden read now, one check per pass (off if audit_every = 0)
        r = Q.q11_noinject(rig, n or 10, log, out_dir=store.dir, audit=runner.audit,
                           keys=SMOKE_Q11_KEYS if smoke else None)
    else:
        r = {"error": f"unknown {name}"}
    return r


def _report(store: Store, state: CampaignState, log) -> Path:
    """summary.md, the final rates in the manifest, and the line of results/index.csv (new-style folders)."""
    rows = store.results()
    m = store.manifest() if store.manifest_p.exists() else None
    if m is not None and rows and store.stem:  # the pilots' manifests stay as they were written
        m = store.update_manifest(final=final_rates(rows, m), audits=state.d["audits"], status=state.d["status"])
    p = write_summary(store.dir, rows, m, store.summary_p, state.d)
    if store.stem and m is not None:
        idx = update_index(store.dir.parent, store, m, rows, state.d)
        log(f"index: {idx}")
    return p


def cmd_report(a, cfg, log) -> int:
    store = Store(Path(a.campaign))
    if store.manifest_p.exists() and store.manifest().get("kind") == "qualification":
        recs = sorted(store.dir.glob("*_qualify.json"))
        if not recs:
            print(f"{store.dir}: no qualification record (the session stopped before the end)")
            return 1
        p = Q.write_summary(store.summary_p, json.loads(recs[-1].read_text(encoding="utf-8")), store.stem)
        print(p.read_text(encoding="utf-8"))
        return 0
    fp = store.manifest().get("design_id", "") if store.manifest_p.exists() else ""
    p = _report(store, CampaignState.load_or_rebuild(store, fp), log)
    print(p.read_text(encoding="utf-8"))
    return 0


def cmd_status(a, cfg, log) -> int:
    store = Store(Path(a.campaign))
    plan = store.plan() if store.plan_p.exists() else []
    done = store.done_ids(3)
    print(f"{store.dir}: planned {len(plan)}, done {len(done)}, to go {len(plan) - len(done)}")
    m = store.manifest() if store.manifest_p.exists() else {}
    st = CampaignState.load_or_rebuild(store, m.get("design_id", ""))
    for line in st.summary_lines():
        print("  " + line)
    left: dict[str, int] = {}
    for t in plan:
        if t.id not in done:
            left[t.cls] = left.get(t.cls, 0) + 1
    if st.d["counts"] or left:
        print("  class|timing        done   valid  failures")
        for k, c in st.d["counts"].items():
            print(f"  {k:18s} {c['done']:>6} {c['valid']:>7} {c['failures']:>9}")
        mcfg = m.get("config") or C.load()
        est = mcfg.get("estimate", {})
        try:                      # the dry run's estimate per fault: the fault, the burst and the per-fault pool reload
            specs = C.class_specs(mcfg)
            secs = sum(n * _est_per_fault(mcfg, cls, specs.get(cls, {})) for cls, n in left.items())
        except Exception:  # noqa: BLE001 - an old manifest without a full config: the fault times alone
            secs = sum(n * float(est.get(cls, 0.2)) for cls, n in left.items())
        if left:
            print(f"  to go: " + ", ".join(f"{c} {n}" for c, n in sorted(left.items())) +
                  f"; about {_fmt_s(secs)} of injection (+{est.get('session_min', 14)} min to attach and program)")
        else:
            print("  to go: nothing (the plan is done; `report` writes the summary)")
    return 0


# ------------------------------------------------------------------------------------------------------------------------
# campaign files
def _qualification_needs(cfg: dict, specs: dict, qual: Optional[dict]) -> list[str]:
    """What a campaign holds back for lack of a passed qualification of this design (Runner.hold_back)."""
    camp = cfg["campaign"]
    active = {c: s for c, s in specs.items() if s["mode"] != "off"}
    tests = (qual or {}).get("tests", {})
    out = []
    if camp.get("require_q4", True) and any(s["timing"] in ("during", "both") for s in active.values()) \
            and not tests.get("Q4", {}).get("pass"):
        out.append("Q4 has not passed for this design: every 'during' target waits")
    if camp.get("require_q10", True) and "bram" in active and not tests.get("Q10", {}).get("pass"):
        out.append("Q10 has not passed for this design: every bram target waits (block-RAM content flips did not take "
                   "effect in pilots 1-3)")
    during = lambda c: c in active and active[c]["timing"] in ("during", "both")   # noqa: E731
    if camp.get("require_q12", True) and during("bram") and not tests.get("Q12", {}).get("pass"):
        out.append("Q12 has not passed for this design: every bram target at during timing waits (a block-RAM access "
                   "inside a running burst must break nothing)")
    if camp.get("require_q13", True) and during("ff") and C.injection(cfg) != "double_flip" \
            and not tests.get("Q13", {}).get("pass"):
        out.append("Q13 has not passed for this design and server: every ff target at during timing waits (a flip-flop "
                   "flipped twice inside a running burst must break nothing; server 1.0.3 fails it)")
    if camp.get("require_qualification", True):
        missing = qualification_missing(lambda k: tests[k]["pass"] if k in tests else None, spec_cells(active), cfg)
        if missing:
            out.append("the campaign does not start until the qualification of this design on the server in use is "
                       "complete (host 3.5.0): " + ", ".join(missing))
    return out


def _workload_extra_s(cfg: dict) -> float:
    """Seconds per fault beyond the pilots' workload (8 S + 8 V + 8 N in one burst), from the pilot op times."""
    est = cfg.get("estimate", {})
    c = C.workload_counts(cfg)
    extra_ms = (c["signs"] - 8) * float(est.get("sign_ms", 0.79)) + \
        (c["verifies"] + c["negatives"] - 16) * float(est.get("verify_ms", 0.25))
    return extra_ms / 1e3


def _sign_share(cfg: dict) -> float:
    est = cfg.get("estimate", {})
    c = C.workload_counts(cfg)
    s = c["signs"] * float(est.get("sign_ms", 0.79))
    v = (c["verifies"] + c["negatives"]) * float(est.get("verify_ms", 0.25))
    return s / (s + v) if s + v else 0.0


def _est_per_fault(cfg: dict, cls: str, spec: dict) -> float:
    est = cfg.get("estimate", {})
    base = max(0.01, float(est.get(cls, 0.2)) + _workload_extra_s(cfg))
    if cfg["workload"].get("pool"):   # every fault loads its own key and vectors over the UART (DESIGN.md, D4)
        base += float(est.get("pool_reload_s", 0.13))
    if C.reset_before_fault(cfg):     # the reset and the clean check burst before every fault (DESIGN.md, D11)
        base += float(est.get("reset_before_fault_s", 0.25))
    if cls != "ff":
        return base
    obs = spec.get("observe")
    cap = float(est.get("ff_capture", 21.4))
    if obs is True:
        return cap
    if isinstance(obs, float):
        return base + obs * cap
    return base


def _fmt_s(s: float) -> str:
    return f"{s / 3600:.1f} h" if s >= 5400 else f"{s / 60:.0f} min"


def dry_run(cfg: dict, specs: dict, source: str, live: bool, log, a) -> int:
    """Print the resolved configuration and what the campaign would inject. Writes nothing (--live refreshes the
    population snapshot in .cache, nothing else)."""
    camp = cfg["campaign"]
    paths = {k: C.path(cfg, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}
    missing = [f"skraft.{k}: {p}" for k, p in paths.items() if not p.exists()]
    pb = cfg["skraft"]["pblock"]
    results_dir = C.path(cfg, "campaign", "results_dir").resolve()
    warnings: list[str] = list(f"design file missing, {m}" for m in missing)
    fp = None if missing else design_fingerprint(paths)
    active = {c: s for c, s in specs.items() if s["mode"] != "off"}
    if not C.reset_before_fault(cfg) and len(active) > 1:
        warnings.append("recovery.reset_before_fault is off: a fault meets whatever state the previous fault left when "
                        "its post-check was clean (DESIGN.md, D11); set it to true in the campaign file")
    snap = None
    if live and fp:
        rig = Rig(cfg, log)
        try:
            rig.open_skraft(program=True)
            _, counts = build_populations(rig, active, CACHE)
            p = write_snapshot(CACHE, fp, pb, counts, rig.skr.version)
            log(f"population snapshot written: {p}")
            snap = {"counts": counts, "sources": [str(p)], "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "server": rig.skr.version}
        finally:
            rig.close()
    elif fp:
        snap = find_snapshot(CACHE, fp, pb, [HOST / "runs", results_dir])

    print("\nresolved configuration (each line works as --set):")
    for k, v in C.flatten({s: v for s, v in cfg.items() if s != "classes"}):
        print(f"  {k} = {C.toml_value(v)}")
    for cls, t in (cfg.get("classes") or {}).items():
        for k, v in t.items():
            print(f"  classes.{cls}.{k} = {C.toml_value(v)}")

    print(f"\n=== campaign {camp['name']}  ({source})")
    if camp.get("description"):
        print(f"    {camp['description']}")
    print(f"seed {camp['seed']}   fault model {camp.get('fault_model', 'sbu')}   default timing {C.campaign_timing(cfg)}   "
          f"order {camp.get('order', 'shuffle')}   top-up {'on' if camp.get('topup', True) else 'off'}")
    if fp:
        print(f"design   bit {fp['bit'][:12]}...  pblock {pb}  design id {fingerprint_id(fp)}")
    if snap:
        print(f"populations from {', '.join(Path(s).name if s.endswith('.json') and '.cache' in s else s for s in snap['sources'])}"
              + (f" (server {snap['server']}, {snap['created']})" if snap.get("server") else ""))
    else:
        warnings.append("no population snapshot for this design and pblock (a new bitstream?): run once with "
                        "--dry --live, or the first campaign's plan stage writes it. Formula sizes below are the "
                        "infinite-population upper bounds")
    stale = [c for c in active if c in ("ess", "ff") and c not in (snap or {}).get("counts", {})]
    if snap and stale:
        warnings.append(f"no count of {', '.join(stale)} under the current population rules (DESIGN.md D10: ess without "
                        f"the .ll state bits and the frames' middle words, ff the design flip-flops only): run once with "
                        f"--dry --live")
    sampling = cfg.get("sampling", {})
    if any(s["mode"] == "formula" for s in active.values()):
        conf = float(sampling.get("confidence", 0.95))
        print(f"sampling (formula, Leveugle et al. 2009): {conf * 100:g} % (t = {t_value(conf):.3f}), "
              f"e = {float(sampling.get('margin', 0.01)) * 100:g} %, p = {sampling.get('p', 0.5)}"
              "; N = the bits at idle, infinite at during")
    print(f"workload  {C.workload_text(cfg)}; about {_sign_share(cfg):.0%} of the accelerator's time signing "
          f"(pilot op times; measured at the start of the run)")

    print(f"\n{'class':10s} {'mode':8s} {'timing':7s} {'N (host / server)':>28s} {'n':>9s} {'n / N':>9s} "
          f"{'faults':>8s} {'est.':>9s}  note")
    total_faults, total_s = 0, 0.0
    counts = (snap or {}).get("counts", {})
    for cls, s in specs.items():
        if s["mode"] == "off":
            print(f"{cls:10s} {'off':8s}")
            continue
        c = counts.get(cls)
        N = c["host"] if c else None
        r = resolve(s, N, s["timing"])
        n = r["n"]
        faults = (2 * n if s["timing"] == "both" else n) if n is not None else None
        per = _est_per_fault(cfg, cls, s)
        est = faults * per if faults is not None else None
        total_faults += faults or 0
        total_s += est or 0
        srv = c["server"] if c else None
        raw = c.get("host_raw", c["host"]) if c else None
        ns = f"{raw:,} / {f'{srv:,}' if isinstance(srv, int) else srv}" if c else "unknown"
        frac = f"{100 * n / N:.3f} %" if n is not None and N else "-"
        note = r.get("note", "")
        if c and raw != c["host"]:
            why = {"ess": "without the .ll state bits and the frames' middle words",
                   "ff": "the design flip-flops only"}.get(cls, "")
            note = "; ".join(x for x in (note, f"drawn from {c['host']:,}" + (f" ({why})" if why else "")) if x)
        if s["mode"] == "formula" and s["timing"] in ("during", "both"):
            note = "; ".join(x for x in (note, "during: N infinite (bits x instants)") if x)
        if s["mode"] == "all" and s["timing"] in ("during", "both"):
            note = "; ".join(x for x in (note, "every bit once, each at its own random instant") if x)
        if s["mode"] == "formula" and (s["p"] != 0.5) and n and min(n * s["p"], n * (1 - s["p"])) < 10:
            warnings.append(f"{cls}: n*p < 10 with p = {s['p']}: the normal approximation behind the formula is poor")
        print(f"{cls:10s} {s['mode']:8s} {s['timing']:7s} {ns:>28s} "
              f"{(f'{n:,}' if n is not None else str(r.get('n_upper', '?')) + '?'):>9s} {frac:>9s} "
              f"{(f'{faults:,}' if faults is not None else '-'):>8s} {(_fmt_s(est) if est is not None else '-'):>9s}  {note}")
        if s["mode"] == "all" and est and float(camp.get("max_hours", 0) or 0) and est > 3600 * float(camp["max_hours"]):
            warnings.append(f"{cls}: the census takes about {_fmt_s(est)}, more than campaign.max_hours "
                            f"{camp['max_hours']}: it would be refused; raise max_hours (0 = no limit)")
        if cls == "ff" and faults:
            frac = 1.0 if s.get("observe") is True else (s["observe"] if isinstance(s.get("observe"), float) else 0.0)
            cap = faults * frac * float(cfg["estimate"].get("ff_capture", 21.4))
            if cap > 3600:
                warnings.append(f"ff: the capture observer checks ~{faults * frac:,.0f} faults at "
                                f"~{cfg['estimate'].get('ff_capture', 21.4)} s each ({_fmt_s(cap)}): use a smaller fraction")
        if cls == "lutram" and s.get("observe") is True:
            warnings.append("lutram: readback cannot see LUT-RAM (every LUT-RAM bit reads 0), so the observer only says "
                            "NOT_SEEN: set observe = false (the design is the only observer)")
    audit_every = int(camp.get("audit_every", 0) or 0)
    audit_s = 0.0
    if audit_every and total_faults:
        audit_s = (2 + total_faults / audit_every) * float(cfg["estimate"].get("audit_s", 11))
    fixed = 60 * float(cfg["estimate"].get("session_min", 14))
    print(f"\ntotal {total_faults:,} faults, about {_fmt_s(total_s)} of injection + {_fmt_s(audit_s)} of audits "
          f"+ {_fmt_s(fixed)} to attach and program = about {_fmt_s(total_s + audit_s + fixed)}")
    if float(camp.get("max_hours", 0) or 0) and total_s + audit_s > 3600 * float(camp["max_hours"]):
        warnings.append(f"the estimate exceeds campaign.max_hours = {camp['max_hours']}: the run stops there (resumable)")
    qual = find_qualification(results_dir, fp) if fp else None
    print(f"qualification  {qualification_line(qual)}")
    for w in _qualification_needs(cfg, specs, qual):
        warnings.append(f"{w}; run `fi.py selftest --qualify` (about {cfg['estimate'].get('session_min', 14)} min to "
                        f"attach and program + {cfg['estimate'].get('qualify_min', 5)} min)")
    print(f"audit    " + (f"every {audit_every} faults, a full configuration readback against the golden"
                          if audit_every else "off"))
    print(f"output   {results_dir / (time.strftime('%Y-%m-%d_%H%M') + '_' + camp['name'])}\\")
    if warnings:
        print("\nwarnings:")
        for w in warnings:
            print(f"  - {w}")
    print("\ndry run: nothing was written" + (" except the population snapshot" if live else "") + ".")
    return 0


def _campaign_estimate_refusal(cfg: dict, specs: dict, counts: dict) -> str:
    mh = float(cfg["campaign"].get("max_hours", 0) or 0)
    if not mh:
        return ""
    for cls, s in specs.items():
        if s["mode"] == "all" and cls in counts:
            n = counts[cls]["host"] * (2 if s["timing"] == "both" else 1)
            est = n * _est_per_fault(cfg, cls, s)
            if est > 3600 * mh:
                return (f"{cls}: a census of {n:,} faults takes about {_fmt_s(est)}, more than campaign.max_hours = {mh}; "
                        f"raise max_hours (0 = no limit) to run it")
    return ""


def _require_qualification(cfg: dict, fp: dict, cells) -> None:
    """Before attaching (host 3.5.0): refuse a campaign whose design has no passed qualification record of host 3.5.0 or
    later for every test it needs (campaign.require_qualification), so that it does not attach and program (about 14
    min) only to stop. Any server version counts here; Runner.run checks again for the version of the server it is
    attached to."""
    if not cfg["campaign"].get("require_qualification", True):
        return
    qual = find_qualification(C.path(cfg, "campaign", "results_dir").resolve(), fp)
    q = (qual or {}).get("tests", {})
    missing = qualification_missing(lambda k: q[k]["pass"] if k in q else None, cells, cfg)
    if missing:
        raise ValueError("the qualification of this design is not complete (host 3.5.0): " + ", ".join(missing)
                         + ". Run `fi.py selftest --qualify` first (README.md); the campaign "
                         "checks it again for the SK-RAFT server version once attached. campaign.require_qualification "
                         "= false runs without it.")


def cmd_campaign(a, log) -> int:
    resumed = bool(a.resume)
    sets = list(a.set or [])
    if a.port:
        sets.append(f'board.port="{a.port}"')
    try:
        if resumed:
            store = Store(Path(a.resume))
            if not store.manifest_p.exists():
                raise ValueError(f"{a.resume}: no campaign manifest (*_manifest.json) in this folder")
            m = store.manifest()
            cfg = m["config"]
            bad = [s for s in sets if C.parse_set(s)[0] != "board" and "{}.{}".format(*C.parse_set(s)[:2]) not in RESUME_KEYS]
            if bad:
                raise ValueError("--resume keeps the campaign's frozen configuration; only board.* and the reprogram "
                                 f"budget ({', '.join(RESUME_KEYS)}) may change ({bad})")
            for s in sets:
                sec, name, v = C.parse_set(s)
                if sec != "board":
                    note = f"{sec}.{name} = {v} (was {cfg.get(sec, {}).get(name)}); a budget, the data do not depend on it"
                    log(f"resume: {note}")
                    store.event(f"RESUME {note}")
                cfg.setdefault(sec, {})[name] = v
            specs = m.get("classes") or C.class_specs(cfg)
            paths = {k: C.path(cfg, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}
            for k, p in paths.items():
                if not p.exists():
                    raise ValueError(f"skraft.{k}: {p} is missing")
            if design_fingerprint(paths) != m.get("design_fingerprint"):
                raise ValueError("the design files differ from the ones this campaign started with (bitstream, .ll, .ebd "
                                 "or XDC): a campaign never mixes designs; start a new campaign for the new design")
            state = CampaignState.load_or_rebuild(store, m.get("design_id", ""))
            if state.d["status"] == "done" and not a.topup:
                log(f"{store.dir.name}: the campaign is done (--topup to check the sizes again and top up)")
                return 0
            if store.plan_p.exists():
                done = store.done_ids(3)
                cells = {(t.cls, "during" if (t.timing or C.campaign_timing(cfg)).startswith("during") else "idle")
                         for t in store.plan() if t.id not in done}
            else:
                cells = spec_cells(specs)
            todo = cells or (spec_cells(specs) if a.topup else set())
            if any(tm == "during" for _, tm in todo) and "stop_lead_ms" not in cfg.get("skraft", {}):
                # host 3.5.3: its frozen configuration has no stop lead, so its during stops land ~1 ms after the drawn
                # moment and some after the burst;
                # more faults would mix two stop schemes in one sample
                raise ValueError(f"{store.dir.name} was started before host 3.5.3: its during stops land about 1 ms "
                                 "late. It is not "
                                 "continued or topped up; start a new campaign (fi.py sequence does)")
            if cells or a.topup:
                _require_qualification(cfg, m["design_fingerprint"], cells or spec_cells(specs))
        else:
            if not a.file:
                raise ValueError("give a campaign file (campaigns/*.toml) or --resume <folder>")
            if a.timing:
                sets.append(f'campaign.timing="{a.timing}"')
            cfg = C.load_campaign(Path(a.file), sets)
            specs = C.class_specs(cfg)
            if a.dry:
                return dry_run(cfg, specs, a.file, a.live, log, a)
            results_dir = C.path(cfg, "campaign", "results_dir").resolve()
            stem = f"{time.strftime('%Y-%m-%d_%H%M')}_{cfg['campaign']['name']}"
            if (results_dir / stem).exists():
                stem = f"{time.strftime('%Y-%m-%d_%H%M%S')}_{cfg['campaign']['name']}"
            paths = {k: C.path(cfg, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}
            for k, p in paths.items():
                if not p.exists():
                    raise ValueError(f"skraft.{k}: {p} is missing")
            fp = design_fingerprint(paths)
            snap = find_snapshot(CACHE, fp, cfg["skraft"]["pblock"], [HOST / "runs", results_dir])
            why = _campaign_estimate_refusal(cfg, specs, (snap or {}).get("counts", {}))
            if why:
                raise ValueError(why)
            _require_qualification(cfg, fp, spec_cells(specs))
            store = Store(results_dir / stem, stem)
            shutil.copyfile(a.file, store.campaign_p)
            store.write_manifest({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "stem": stem,
                                  "campaign_file": str(Path(a.file).resolve()), "sets": sets, "host": __version__,
                                  "fault_model": cfg["campaign"].get("fault_model", "sbu"),
                                  "pblock": cfg["skraft"]["pblock"], "design_fingerprint": fp,
                                  "design_id": fingerprint_id(fp), "seed": cfg["campaign"]["seed"],
                                  "classes": specs, "config": cfg})
            state = CampaignState.load_or_rebuild(store, fingerprint_id(fp))
            state.set_status("new")
            log(f"campaign folder {store.dir}")
    except (ValueError, OSError) as e:
        print(f"configuration: {e}")
        return 8

    log.to(store.dir / "session.log")
    rig = Rig(cfg, log)
    runner = None
    try:
        rig.open_skraft(program=not a.no_program)
        info = rig.prepare()
        log(f"board ready: firmware {info['build']}, main burst {info['burst_ms']} ms, duty {info['duty']:.0%}")
        store.event(f"SESSION {'resume' if resumed else 'start'} server {rig.skr.version} firmware {info['build']}")
        runner = Runner(rig, store, C.campaign_timing(cfg), log, state=state, cache_dir=CACHE)
        state.session_start({"server": rig.skr.version, "firmware": info["build"], "host": __version__,
                             "resumed": resumed})
        if not store.plan_p.exists():
            log("=== plan")
            plan_campaign(rig, store, specs, cfg["campaign"]["seed"], cfg["campaign"].get("order", "shuffle"), CACHE)
            state.set_status("planned")
        # the rig qualification is not part of a campaign: `fi.py selftest --qualify` records it per design, and the
        # campaign reads the latest record of its design made with this server version (host 3.4.0; Runner.hold_back
        # keeps waiting what needs a failed test)
        m = store.manifest()
        qual = find_qualification(C.path(cfg, "campaign", "results_dir").resolve(), m["design_fingerprint"],
                                  server=rig.skr.version)
        apply_qualification(state, qual, m.get("design_id", ""))
        store.update_manifest(qualification=qual)
        log(f"qualification  {qualification_line(qual)}")
        for w in _qualification_needs(cfg, specs, qual):
            log(f"  {w}")
        log("=== run")
        res = runner.run(a.limit, a.hours)
        log(f"run: {res}")
        log(f"summary: {_report(store, state, log)}")
        return 6 if res.get("stopped") else 0
    except StopRun as e:
        log(f"stopped: {e} (resumable: fi.py campaign --resume {store.dir})")
        state.session_end(0, str(e), False)
        return 6
    except KeyboardInterrupt:
        log(f"interrupted (resumable: fi.py campaign --resume {store.dir})")
        state.session_end(0, "interrupted (Ctrl-C)", False)
        return 6
    finally:
        rig.close()


# ------------------------------------------------------------------------------------------------------------------------
# fi.py sequence (host 3.5.0): everything from the golden run to the last campaign with one command, resumable by running
# the same command again. Every step is the tested command it stands for (pool --golden, selftest --qualify, campaign);
# each opens its own SK-RAFT session and programs the board.
# A campaign that stopped for one of these reasons is resumed (programming the board again) up to --retries times; any
# other stop (STOP file, Ctrl-C, a limit, a qualification or a hold) ends the sequence.
SEQUENCE_RETRY = ("recovery failed", "inputs k", "the board did not come back", "audit (", "crashed:", "INFRA in a row")


def _campaign_folder(results_dir: Path, name: str, fp: dict, during: bool = False) -> Optional[Path]:
    """The latest folder of campaign `name` for this design made by host 3.5.0 or later (older folders belong to
    superseded runs); with `during` (the campaign has during targets) by host 3.5.3 or later, whose stops land inside the
    burst (campaign.MIN_HOST_DURING): the seed-42 during_all of host 3.5.1 is superseded, so the sequence starts a new
    one, and its idle_all stays done."""
    from .campaign import MIN_HOST_DURING, MIN_QUALIFY_HOST, _version
    lowest = MIN_HOST_DURING if during else MIN_QUALIFY_HOST
    best = None
    for d in sorted(results_dir.glob(f"*_{name}")):   # stems start with the date: the latest last
        try:
            st = Store(d)
            m = st.manifest() if st.manifest_p.exists() else None
        except (OSError, ValueError):
            continue
        if not m or m.get("design_fingerprint") != fp or _version(m.get("host", "0")) < lowest \
                or m.get("config", {}).get("campaign", {}).get("name") != name:
            continue
        best = d
    return best


def _has_during(specs: dict) -> bool:
    return any(tm == "during" for _, tm in spec_cells(specs))


def _folder_state(folder: Path, fp: dict) -> CampaignState:
    store = Store(folder)
    return CampaignState.load_or_rebuild(store, fingerprint_id(fp))


def _sequence_preflight(camps: list) -> tuple[list[str], list[str], dict]:
    """Offline checks before anything attaches: (problems, checks passed, facts). The campaign files must share the design,
    the results folder and the input pool, and carry the agreed settings."""
    from .campaign import bram_during_check, sha256_file
    problems, ok, facts = [], [], {}
    f0, cfg0, _ = camps[0]
    paths = {k: C.path(cfg0, "skraft", k) for k in ("bit", "ll", "ebd", "xdc")}
    missing = [f"skraft.{k}: {p}" for k, p in paths.items() if not p.exists()]
    if missing:
        return [f"design file missing: {m}" for m in missing], ok, facts
    fp = design_fingerprint(paths)
    facts.update(fp=fp, did=fingerprint_id(fp), results_dir=C.path(cfg0, "campaign", "results_dir").resolve(),
                 pool=C.path(cfg0, "workload", "pool") if cfg0["workload"].get("pool") else None)
    ok.append(f"design {facts['did']} ({paths['bit'].name})")
    man = paths["bit"].parent / "fw_manifest.json"
    if man.exists():
        try:
            sha = json.loads(man.read_text(encoding="utf-8")).get("sha256", {})
            bad = [k for k, key in (("bit", "bit_fw"), ("ll", "ll"), ("ebd", "ebd"))
                   if sha.get(key) and sha_cached(paths[k], sha256_file) != sha[key]]
            if bad:
                problems.append(f"{man}: the {', '.join(bad)} differ from the files the firmware was merged with "
                                f"(merge_fw.py again)")
            else:
                ok.append(f"firmware {json.loads(man.read_text(encoding='utf-8')).get('firmware_build')} merged into "
                          f"this bitstream (fw_manifest.json)")
        except (OSError, ValueError) as e:
            problems.append(f"{man}: {e}")
    for f, cfg, specs in camps:
        name = cfg["campaign"]["name"]
        if design_fingerprint({k: C.path(cfg, "skraft", k) for k in paths}) != fp:
            problems.append(f"{name}: another design than {camps[0][1]['campaign']['name']}")
        if C.path(cfg, "campaign", "results_dir").resolve() != facts["results_dir"]:
            problems.append(f"{name}: another results folder")
        pool = C.path(cfg, "workload", "pool") if cfg["workload"].get("pool") else None
        if pool is None or pool != facts["pool"]:
            problems.append(f"{name}: workload.pool must be the campaigns' pool ({facts['pool']})")
        for sec, key, want in (("campaign", "require_qualification", True), ("recovery", "reset_before_fault", True),
                               ("recovery", "lutram_flipback", True)):
            if cfg[sec].get(key) is not want:
                problems.append(f"{name}: {sec}.{key} must be {str(want).lower()} (the agreed setting)")
        if "ess" in specs and specs["ess"]["mode"] != "off" and \
                not (cfg["observer"].get("enabled", False) and specs["ess"].get("observe") is True):
            # host 3.5.1: only the column read finds a multi-bit injection (SEEN+OTHER), which the rates leave out
            problems.append(f"{name}: ess needs observe = true and observer.enabled (the column read finds the "
                            f"multi-bit injections the rates leave out, and keeps the frame repair)")
        if cfg["skraft"]["pblock"] != "mldsa_accel_fi":
            problems.append(f"{name}: skraft.pblock is {cfg['skraft']['pblock']!r}, not the accelerator")
        if any(c == "bram" and tm == "during" for c, tm in spec_cells(specs)):
            why = bram_during_check(cfg)
            if why:
                problems.append(f"{name}: bram at during timing: {why}")
        if "ff" in specs and specs["ff"]["mode"] != "off":
            rel = cfg["skraft"].get("instrumentation", "auto")
            p = paths["ll"].parent / "instrumentation_ffs.tsv" if rel == "auto" else C.path(cfg, "skraft", "instrumentation")
            if not rel or not p.exists():
                problems.append(f"{name}: ff needs the build's instrumentation list ({p}) so that the hold, enable and "
                                f"DO_REG registers are not injected")
    if facts["pool"] is not None and not facts["pool"].exists():
        problems.append(f"the input pool {facts['pool']} does not exist (fi.py pool <campaign file> --build)")
    if not problems:
        ok.append("every campaign: the same design, results folder and pool; qualification required; reset before "
                  "every fault; LUT-RAM flip-back; ess observed (multi-bit injections left out of the rates); "
                  "injection region mldsa_accel_fi")
        if any("ff" in s for _, _, s in camps):
            ok.append("ff without the instrumentation flip-flops (instrumentation_ffs.tsv next to the .ll)")
        if any(c == "bram" and tm == "during" for _, _, s in camps for c, tm in spec_cells(s)):
            ok.append("bram at during: every block-RAM port held (bram_hold_pass.rpt)")
    return problems, ok, facts


_SHA_CACHE: dict = {}


def sha_cached(p: Path, fn) -> str:
    st = p.stat()
    k = (str(p), st.st_size, st.st_mtime_ns)
    if k not in _SHA_CACHE:
        _SHA_CACHE[k] = fn(p)
    return _SHA_CACHE[k]


def _golden_done(pool_path: Optional[Path], did: str) -> bool:
    if pool_path is None:
        return True
    pool = Pool.load(pool_path)
    nk, nm = pool.shape
    return any(k.endswith("|" + did) and len(v) == nk * nm for k, v in pool.golden.items())


def _sequence_missing(camps: list, facts: dict) -> list[str]:
    """The qualification tests some campaign of the sequence needs and that have not passed (records of host 3.5.0 or
    later of this design; the server version is checked again by each campaign once attached)."""
    qual = find_qualification(facts["results_dir"], facts["fp"])
    q = (qual or {}).get("tests", {})
    out = []
    for _, cfg, specs in camps:
        for m in qualification_missing(lambda k: q[k]["pass"] if k in q else None, spec_cells(specs), cfg):
            if m not in out:
                out.append(m)
    return out


def _only_tests(spec: str, missing: list[str]) -> str:
    """The entries of a test list (\"Q0,Q4:500,...\") whose test is named in `missing` (\"Q4 not run\", \"Q13 FAIL\"), in
    the list's order and with its counts; a missing test the list lacks is added with its default count."""
    names = [m.split()[0].upper() for m in missing]
    keep = [x.strip() for x in spec.split(",") if x.strip() and x.split(":")[0].strip().upper() in names]
    have = {x.split(":")[0].upper() for x in keep}
    return ",".join(keep + [n for n in names if n not in have])


def _qualify_cfg(a, cfg0: dict) -> dict:
    """The configuration of the sequence's qualification: the defaults with the campaigns' board, design, workload (the
    pool), results folder and seed (host 3.5.1: the qualification draws its targets with the campaigns' seed), and the
    reset before every fault on (Q11 follows it, as the campaigns run)."""
    import copy
    q = C.load(a.config, list(a.set or []) + ([f'board.port="{a.port}"'] if a.port else []))
    for sec in ("board", "skraft", "workload"):
        q[sec] = copy.deepcopy(cfg0[sec])
    q["campaign"]["results_dir"] = cfg0["campaign"]["results_dir"]
    q["campaign"]["seed"] = cfg0["campaign"]["seed"]
    q["recovery"]["reset_before_fault"] = True
    return q


def cmd_sequence(a, log) -> int:
    """fi.py sequence <campaign files>: preflight, the pool's golden run if missing, the qualification if incomplete (with
    Q11 background passes), then each campaign: started, resumed, or skipped when done. Run it again to continue."""
    sets = list(a.set or []) + ([f'board.port="{a.port}"'] if a.port else [])
    try:
        camps = []
        for f in a.files:
            cfg = C.load_campaign(Path(f), sets)
            camps.append((Path(f), cfg, C.class_specs(cfg)))
        problems, ok, facts = _sequence_preflight(camps)
    except (ValueError, OSError) as e:
        print(f"configuration: {e}")
        return 8
    if not facts.get("results_dir"):
        print("preflight:\n" + "\n".join(f"  PROBLEM {p}" for p in problems))
        return 8
    rd, fp, did = facts["results_dir"], facts["fp"], facts["did"]
    if not a.dry:
        log.to(rd / "sequences" / f"{time.strftime('%Y-%m-%d_%H%M%S')}_sequence.log")
    log(f"sequence: {', '.join(c['campaign']['name'] for _, c, _ in camps)}; design {did}; results {rd}; host "
        f"{__version__}")
    for x in ok:
        log(f"  ok       {x}")
    for p in problems:
        log(f"  PROBLEM  {p}")
    if problems:
        log("sequence: not started (fix the problems above)")
        return 8
    qcfg = _qualify_cfg(a, camps[0][1])
    golden = _golden_done(facts["pool"], did)
    smoke = bool(getattr(a, "smoke", False))
    if smoke:
        spec = a.q or qcfg["qualify"].get("smoke") or SMOKE_TESTS
        log("SMOKE TEST (not a qualification: results\\smoke, which no campaign reads; no campaign runs)")
        log("1. one session: attach and program (about 8 min)" + (
            "" if golden else ", then the pool's golden run (about 7 min; NEEDED, and kept for the real run)"))
        log(f"2. the tests with small counts: {spec}" + (" (Q17 programs again: about 8 min)" if "Q17" in spec.upper()
                                                          else ""))
        missing = _sequence_missing(camps, facts)
        log("after it: the real run (run_campaigns.cmd) " + ("qualifies with the full counts" if missing
                                                             else "has its qualification already")
            + (" and skips the golden run" if golden else " and skips the golden run once this records it"))
    else:
        spec = a.q or qcfg["qualify"]["tests"]
        missing = _sequence_missing(camps, facts)
        earlier = find_qualification(rd, fp)
        partial = bool(not a.q and not a.requalify and missing and earlier)
        if partial:
            # host 3.5.3: a qualification exists and only some tests lack a record that counts (the in-burst tests
            # count from host 3.5.3): run those, with their default counts, not the whole list again
            spec = _only_tests(spec, missing)
        bg = a.background if a.background is not None else int(qcfg["qualify"].get("background", 0) or 0)
        if partial and "Q11" in (earlier or {}).get("tests", {}) and a.background is None:
            bg = 0                         # the no-injection background was measured with the first qualification
        if bg and "Q11" not in spec.upper():
            spec += f",Q11:{bg}"
        _sequence_plan(a, log, camps, facts, golden, missing, spec)
        if partial:
            log("   (only the tests without a record that counts; the in-burst tests Q4, Q12, Q13, Q14 and Q16 count "
                "from host 3.5.3)")
    if a.dry:
        return 0
    return _sequence_run(a, log, camps, facts, golden, missing, spec, qcfg, smoke)


def _sequence_plan(a, log, camps, facts, golden, missing, spec) -> None:
    rd, fp = facts["results_dir"], facts["fp"]
    log(f"1. golden run of the pool: " + ("done" if golden else "NEEDED (about 14 min to attach and program, then one "
                                                                "pass over the pool)"))
    log(f"2. qualification: " + ("complete for every campaign (records of host 3.5.0 or later)" if not missing and
                                 not a.requalify else f"NEEDED: `selftest --qualify --q {spec}`"
                                 + (f" ({', '.join(missing)})" if missing else " (--requalify)")))
    for i, (f, cfg, specs) in enumerate(camps):
        name = cfg["campaign"]["name"]
        folder = _campaign_folder(rd, name, fp, _has_during(specs))
        st = _folder_state(folder, fp).d["status"] if folder else ""
        log(f"{i + 3}. {name}: " + ("done" if st == "done" else f"resume {folder.name} ({st})" if folder
                                    else f"new ({f})"))


def _sequence_run(a, log, camps, facts, golden, missing, spec, qcfg, smoke) -> int:
    def step(title: str, fn) -> int:
        from .campaign import _keep_awake
        log(f"=== {title}")
        sub = Log()
        sub.files = list(log.files)        # the step's lines go to the sequence log too ...
        try:
            _keep_awake(True)              # no sleep during the golden run and the qualification either (a campaign's
            rc = fn(sub)                   # Runner.run releases it at its end; the next step takes it again)
        except KeyboardInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - a failed session (link, server): the step decides what follows
            import traceback
            log(f"{title}: {type(e).__name__}: {e}")
            log(traceback.format_exc())
            rc = 7
        finally:
            sub.files = [x for x in sub.files if x not in log.files]   # ... but closing it closes only its own
            sub.close()
        log(f"=== {title}: exit {rc}")
        return rc

    try:
        if smoke:
            rc = step("smoke test", lambda lg: cmd_qualify(argparse.Namespace(q=spec, no_program=False, qualify=True,
                                                                              smoke=True), qcfg, lg))
            log(f"sequence --smoke: exit {rc}: " + ("PASS; start the real run with run_campaigns.cmd" if rc == 0 else
                                                     "read results\\smoke\\<stamp>\\*_summary.md and fix it before the "
                                                     "real run"))
            return rc
        return _sequence_steps(a, log, step, camps, facts, golden, missing, spec, qcfg)
    finally:
        from .campaign import _keep_awake
        _keep_awake(False)


def _sequence_steps(a, log, step, camps, facts, golden, missing, spec, qcfg) -> int:
    rd, fp, did = facts["results_dir"], facts["fp"], facts["did"]
    if not golden:
        rc = step("golden run", lambda lg: cmd_pool(argparse.Namespace(
            file=str(camps[0][0]), set=list(a.set or []), port=a.port, build=False, force=False, golden=True,
            no_program=False), None, lg))
        if rc != 0 or not _golden_done(facts["pool"], did):
            log("sequence: stopped: the golden run did not complete (run the same command again)")
            return rc or 1
    if missing or a.requalify:
        rc = step("qualification", lambda lg: cmd_qualify(argparse.Namespace(q=spec, no_program=False, qualify=True),
                                                          qcfg, lg))
        missing = _sequence_missing(camps, facts)
        qual = find_qualification(rd, fp)
        q11 = (qual or {}).get("tests", {}).get("Q11")
        if q11 is not None and not q11["pass"]:
            log("WARNING: Q11 (no injection over the pool) saw failures: the background of every failure rate is not 0; "
                "read the qualification summary (it gates nothing)")
        if missing:
            log(f"WARNING: the qualification is not complete ({', '.join(missing)}): the campaigns that need these "
                f"tests are skipped, the others run; read results\\qualification\\<stamp>\\*_summary.md")
    retries, skipped = a.retries, []
    qual = find_qualification(rd, fp)
    qt = (qual or {}).get("tests", {})
    for f, cfg, specs in camps:
        name = cfg["campaign"]["name"]
        left = retries
        need = qualification_missing(lambda k: qt[k]["pass"] if k in qt else None, spec_cells(specs), cfg)
        if need:
            log(f"{name}: SKIPPED: needs {', '.join(need)}")
            skipped.append(name)
            continue
        while True:
            folder = _campaign_folder(rd, name, fp, _has_during(specs))
            if folder is not None and _folder_state(folder, fp).d["status"] == "done":
                log(f"{name}: done ({folder})")
                break
            if folder is None:
                ns = argparse.Namespace(file=str(f), resume=None, set=list(a.set or []), port=a.port, dry=False,
                                        live=False, topup=False, timing=None, no_program=False, limit=None, hours=None,
                                        config=None)
            else:
                ns = argparse.Namespace(file=None, resume=str(folder), set=[], port=a.port, dry=False, live=False,
                                        topup=False, timing=None, no_program=False, limit=None, hours=None, config=None)
            rc = step(f"{name} ({'resume ' + folder.name if folder else 'new'})", lambda lg: cmd_campaign(ns, lg))
            folder = _campaign_folder(rd, name, fp, _has_during(specs))
            state = _folder_state(folder, fp) if folder else None
            if rc == 0 and state is not None and state.d["status"] == "done":
                log(f"{name}: done ({folder})")
                break
            # exit 7: the step raised (the session broke); the state file still holds the previous session's reason
            reason = "crashed: exit 7" if rc == 7 else (state.d.get("stop_reason", "") if state else "")
            stop_file = folder is not None and (folder / "STOP").exists()
            if rc in (0, 6, 7) and not stop_file and reason.startswith(SEQUENCE_RETRY) and left > 0:
                left -= 1
                log(f"{name}: stopped ({reason}); resuming ({retries - left} of {retries})")
                continue
            log(f"sequence: stopped in {name} (exit {rc}"
                + (f", {reason}" if reason else "") + (", STOP file" if stop_file else "") + "); run the same command "
                "again to continue" + (" (remove the STOP file first)" if stop_file else ""))
            return rc or 6
    if skipped:
        log(f"sequence: done except {', '.join(skipped)} (the qualification they need has not passed)")
        return 1
    log("sequence: every campaign is done")
    return 0


# ------------------------------------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    # The global options work before or after the command name (fi.py --port COM3 selftest == fi.py selftest --port COM3).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--set", action="append", metavar="SECTION.KEY=VALUE", default=argparse.SUPPRESS)
    common.add_argument("--port", default=argparse.SUPPRESS)
    ap = argparse.ArgumentParser(prog="fi.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("campaign", parents=[common], help="run a campaign file (campaigns/*.toml)")
    s.add_argument("file", nargs="?", help="the campaign file")
    s.add_argument("--dry", action="store_true", help="print the resolved config and n of N per class; write nothing")
    s.add_argument("--live", action="store_true", help="with --dry: count the populations on the board (attach, program)")
    s.add_argument("--resume", metavar="FOLDER", help="continue the campaign of this results folder")
    s.add_argument("--topup", action="store_true", help="with --resume: check the sizes of a finished campaign again")
    s.add_argument("--timing", choices=C.TIMINGS, help="the default timing of the classes (campaign.timing)")
    s.add_argument("--no-program", action="store_true", help="do not program (the server then knows no design bits)")
    s.add_argument("--limit", type=int, help="stop after this many faults (resumable); overrides campaign.max_faults")
    s.add_argument("--hours", type=float, help="stop after this many hours (resumable); overrides campaign.max_hours")
    s = sub.add_parser("selftest", parents=[common])
    s.add_argument("--qualify", action="store_true", help="run the rig qualification Q0-Q17 (SK-RAFT session) and "
                   "record it for the campaigns of this design")
    s.add_argument("--q", help="the tests, e.g. Q0,Q2:200,Q4:500,Q10,Q12:500 (default: qualify.tests, everything both "
                   "campaigns need, about 1 h with attach and programming); Q11:N = N passes over the input pool "
                   "without injection (not in the default); full = qualify.full, the complete selftest report")
    s.add_argument("--no-program", action="store_true", help="do not program (the server then knows no design bits)")
    s = sub.add_parser("soak", parents=[common])
    s.add_argument("--bursts", type=int, default=1000)
    s = sub.add_parser("trials", parents=[common], help="the differential test against the reference (thesis Ch4)")
    s.add_argument("--n", type=int, default=500, help="number of trials (default 500)")
    s.add_argument("--seed", type=int, default=20261126, help="seed of the inputs (default 20261126)")
    s.add_argument("--skraft", action="store_true", help="program through SK-RAFT first (which starts the clock); "
                   "without it the board must already run the FI bitstream with the clock started (gate_start.tcl)")
    s = sub.add_parser("pool", parents=[common], help="the input pool of a campaign (DESIGN.md, D3 / D7)")
    s.add_argument("file", nargs="?", help="the campaign file whose workload.pool is meant")
    s.add_argument("--build", action="store_true", help="build the pool file (keys, messages, golden signatures)")
    s.add_argument("--force", action="store_true", help="with --build: build it again even if it exists")
    s.add_argument("--golden", action="store_true", help="the golden run: every vector once on the board, no fault")
    s.add_argument("--no-program", action="store_true", help="with --golden: use the board as it is (UART only)")
    s = sub.add_parser("sequence", parents=[common], help="the golden run, the qualification and the campaigns, in "
                       "order, with one command (run it again to continue)")
    s.add_argument("files", nargs="+", help="the campaign files, in the order to run them")
    s.add_argument("--dry", action="store_true", help="the preflight and what each step would do; nothing attaches")
    s.add_argument("--q", help="the qualification's tests (default: qualify.tests, plus Q11:qualify.background)")
    s.add_argument("--background", type=int, help="Q11 passes over the pool added to the qualification (default "
                   "qualify.background; 0 = none)")
    s.add_argument("--requalify", action="store_true", help="run the qualification even if records of it exist")
    s.add_argument("--retries", type=int, default=2, help="resumes of a campaign that stopped because the board did "
                   "not come back (default 2)")
    s.add_argument("--smoke", action="store_true", help="the smoke test before the real run (~20 min, ~28 with the "
                   "golden run): the preflight, then one session with the golden run if missing and every test with "
                   "small counts (qualify.smoke; --q overrides), in results/smoke; qualifies nothing, runs no campaign")
    for name in ("report", "status"):
        s = sub.add_parser(name, parents=[common])
        s.add_argument("campaign")
    a = ap.parse_args(argv)
    for k in ("config", "set", "port"):
        if not hasattr(a, k):
            setattr(a, k, None)
    log = Log()
    if a.cmd in ("campaign", "sequence"):
        if a.config:
            print(f"configuration: the {a.cmd} command takes campaign files as its arguments, not --config")
            return 8
        try:
            return cmd_campaign(a, log) if a.cmd == "campaign" else cmd_sequence(a, log)
        except KeyboardInterrupt:
            log("interrupted (the run is resumable)")
            return 6
        finally:
            log.close()
    try:
        cfg = _cfg(a)
    except (ValueError, OSError) as e:
        print(f"configuration: {e}")
        return 8
    fn = {"selftest": cmd_selftest, "soak": cmd_soak, "report": cmd_report, "status": cmd_status,
          "pool": cmd_pool, "trials": cmd_trials}[a.cmd]
    try:
        return fn(a, cfg, log)
    except KeyboardInterrupt:
        log("interrupted (the run is resumable)")
        return 6
    finally:
        log.close()
