# Fault-injection host

`fi.py` (package `mldsafi`) runs the fault-injection campaigns of the thesis. It drives the board over two cables:

- the **UART** (1.25 Mbaud) to the firmware ([software/firmware/README.md](../firmware/README.md)): inputs, bursts and
  their reports;
- **JTAG** through the SK-RAFT server: programming, the clock gate on BSCAN USER1, injection and readback.

SK-RAFT 1.0.11 (server, and its Python client 1.0.1) is proprietary software of SOLIDKOSMOS S.A. and is not part of this
repository. Everything else the host needs is here or on PyPI. The reasons for the workload of each fault are in
[DESIGN.md](DESIGN.md) (D1-D11), the method in Chapters 3 and 4 of the thesis.

| Path | What |
|---|---|
| `fi.py`, `mldsafi/` | the host |
| `config/default.toml` | the default configuration |
| `campaigns/` | campaign files: `idle_all.toml` and `during_all.toml`, the two campaigns of the thesis |
| `pools/pool_42_64x64.json` | the input pool of the thesis: 64 key pairs x 64 messages, with golden signatures and the golden run of the thesis build |
| `scenarios/` | the deployment-rate calculator's inputs ([scenarios/README.md](scenarios/README.md)) |
| `run_campaigns.cmd`, `run_smoke_test.cmd` | the whole sequence in one command (Windows) |
| `tests/` | offline tests with a byte-level model of the firmware and a fake SK-RAFT session |

## Setup

Python 3.11 or newer. In `software/host`:

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip install --no-index --find-links "<SK-RAFT folder>\bin\v1.0.11\wheels" skraft==1.0.1
```

(On Linux: `.venv/bin/python`.) `requirements.txt` holds `pyserial` and `dilithium-py`; the SK-RAFT client brings
`grpcio` and `protobuf`.

Then set the machine-specific values, in `config/default.toml` or in a file of your own given with `--config`
(it needs only the keys you change):

- `skraft.serial`: the serial number of the JTAG adapter, as SK-RAFT lists it;
- `board.port`: the board's UART (for example `COM3`).

Start the SK-RAFT server and the campaigns each in a console window of its own, not inside another application's
terminal: closing or updating that application ends every process it started.

Offline tests (no board, no SK-RAFT):

```
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

232 tests: the codec, the firmware's CRC table, the report layout, the observer verdicts, the classification, the
planner on a synthetic `.ll`, and whole campaigns at both timings with retries, crashes, recovery, resume and STOP.

## Run the thesis campaigns

`run_campaigns.cmd` runs `fi.py sequence campaigns\idle_all.toml campaigns\during_all.toml`:

1. a preflight (offline): design, firmware, instrumentation list, hold-pass report, pool, settings;
2. the pool's golden run on this build, if it is missing;
3. the qualification Q0-Q17, if it is incomplete (every campaign needs the tests it depends on);
4. `idle_all`, then `during_all`, each started, resumed or skipped when done.

Each step programs the board first (about 14 minutes with attaching). Steps already done are skipped, so after any stop
start the file again to continue. To stop cleanly, put a file named `STOP` in the running campaign's results folder
(remove it before starting again). Extra arguments go to `fi.py sequence`; `run_campaigns.cmd --dry` shows the plan
without attaching. `run_smoke_test.cmd` runs every test with small counts first (about 20 minutes). It qualifies nothing.

Exit codes: 0 done, 1 a test failed, 6 stopped (resumable), 7 a step crashed (start again), 8 configuration problem,
nothing ran.

Results go to `results/<YYYY-MM-DD_HHMM>_<name>/` at the repository root (`campaign.results_dir`). The files are described in
[data/README.md](../../data/README.md).

## Commands

`.venv\Scripts\python.exe fi.py <command>`, or `fi.py --help`:

| Command | What |
|---|---|
| `sequence <toml> ... [--smoke] [--dry]` | preflight, golden run, qualification, then the campaigns (above) |
| `campaign <toml> --dry` | offline: resolved configuration, sample size per class, time estimate; writes nothing |
| `campaign <toml> --dry --live` | the same with the populations counted on the board (once per new bitstream) |
| `campaign <toml>` / `campaign --resume <folder>` | one campaign, or continue one with its frozen configuration |
| `selftest --qualify [--q Q0,Q4:500,...]` | the qualification tests in one SK-RAFT session (below) |
| `selftest --qualify --q full` | every test with larger counts, and Q11 for 16 passes over the pool |
| `pool <toml> --build` / `--golden` | the input pool, and its golden run on the board |
| `selftest --port <port>`, `soak --bursts 1000` | UART only (clock started with `gate_start.tcl`), no injection |
| `trials [--n 500] [--skraft]` | differential test of the board against `dilithium-py`: random keys, messages and contexts |
| `report <folder>`, `status <folder>` | write `summary.md`; planned, done and to go |
| `python -m mldsafi.paired <idle> <during>` | paired idle / during comparison per bit (read only) |
| `python -m mldsafi.rates scenarios/scenarios.toml` | the deployment-rate calculator |

## Configuration

`config/default.toml` holds the defaults; every key is commented there. Override with `--config <file.toml>` or
`--set section.key=value` (TOML syntax). Relative paths are relative to the repository root. The main keys:

| Key | Default | Meaning |
|---|---|---|
| `skraft.bit`, `ll`, `ebd` | `hardware/hw_fi/hw_fi.runs/impl_1/...` | the merged bitstream and the files of the same run |
| `skraft.xdc`, `pblock` | `hardware/constraints/skraft_fi_pblock.xdc`, `mldsa_accel_fi` | the injection region |
| `skraft.instrumentation` | `"auto"` | the flip-flops the FI build adds, which the `ff` class leaves out: `instrumentation_ffs.tsv` next to the `.ll` |
| `skraft.timing` | `"idle"` | when the fault lands: `idle` (between bursts) or `during` (inside a running burst) |
| `skraft.during_window`, `stop_lead_ms`, `late_check_ms` | `[0.05, 0.95]`, 1.5, 2.0 | during timing: where in the burst the stop should land, how much earlier the host draws its moment (the stop reaches the board 0.6-1.5 ms after it), and when it checks that the burst had not ended |
| `workload.*` | 4 sets of S V N | the workload per fault (DESIGN.md, D1-D5) |
| `recovery.*` | `reset`, `frame`, `program` | the recovery ladder and the reset before every fault (D8, D11) |
| `campaign.results_dir` | `results` | where campaigns and qualification records are written |

## Campaign files

A campaign file in `campaigns/` holds only what differs from `config/default.toml`. It sets the seed and lists its
classes under `[classes.<name>]`:

| Key | Meaning |
|---|---|
| `campaign.name`, `description` | output folder `<YYYY-MM-DD_HHMM>_<name>` |
| `campaign.seed` | master seed. Each class draws from its own sub-seed, and the draw is prefix-stable: a larger n or a top-up extends the same sample |
| `campaign.timing` | default timing of the classes |
| `campaign.max_hours`, `max_faults` | per session: stop (resumable) after this |
| `campaign.audit_every` | every N faults a full configuration readback against the golden; 0 = off |
| `campaign.topup` | replace INFRA and `during-late` rows from the same seeded stream until each class has n valid rows |
| `campaign.require_qualification` | do not start until every test the campaign needs has passed for this design and server version |
| `[sampling]` | `confidence`, `margin`, `p` of the sample-size formula (Leveugle et al., DATE 2009): 0.95, 0.01, 0.5 |
| `[classes.<cls>]` `mode` | `formula`, `percent`, `count`, `all` (census) or `off` |
| `[classes.<cls>]` `timing`, `observe` | `idle`, `during` or `both`; whether the flip is read back |

Classes: `ess`, `ff`, `lutram`, `bram`, each inside the injection region and disjoint (DESIGN.md, D10). At during
timing a fault is a bit and an instant, so the population is unbounded and n = 9,604 per class.

## Per fault

Reset, load the fault's key and 4 messages, arm the watchdog, run one check burst that must be clean. Then:

- **idle:** stop the clock, read the target's column, flip the bit, read again, start the clock, run the main burst;
- **during:** start the main burst, stop the clock at a random moment inside it, flip the bit, start the clock again.

Afterwards: repair (configuration and block-RAM bits flipped back, LUT-RAM flipped back blind), a post-check burst, and
if anything is not clean the recovery ladder (watchdog, reset, frame write-back, programming). The outcomes (MASKED,
SDC, DUE_HANG, DUE_CRASH, LATENT, INFRA) are defined in [data/README.md](../../data/README.md).

## Resume

`fi.py campaign --resume <folder>` continues a campaign:

- it attaches and programs again (about 14 minutes): SK-RAFT loses the design on reconnect;
- it keeps the frozen configuration of the manifest. Only `board.*`, `--limit`, `--hours` and the reprogram budget
  (`recovery.max_programs`, `max_programs_total`) may change;
- it refuses other design files, and a finished campaign unless `--topup` is given;
- the counts are recomputed from `results.csv`, so a lost state file is rebuilt. A fault cut off by the end of a
  session gets an INFRA row and runs again. Each fault's random choices are seeded from (seed, id, attempt), so they are
  the same with or without an interruption.

## Qualification

`fi.py selftest --qualify` checks the rig once per design and server version (about 1 hour with attaching and
programming) and writes a record to `results/qualification/`. A campaign does not start until every test it needs has
passed. The definitions are in `mldsafi/qualify.py`.

| Test | Checks |
|---|---|
| Q0 link | UART round trip (median at most 5 ms) |
| Q1 golden | the board signs every vector exactly as the reference |
| Q2 soak | bursts without injection: 0 failures; duty cycle |
| Q3 idle, Q4 during | clock stops between bursts, and inside running bursts: 0 failures |
| Q5 ff | one flip-flop flipped twice at idle: 0 failures |
| Q6 reset | the forced watchdog reset comes back and the next burst is clean |
| Q7 drills | configuration bits left in place are removed by each recovery rung |
| Q8 counts | the host's populations equal the server's bit counts |
| Q9 timing | time per fault: gate, inject, readback, capture, burst |
| Q10 bram | block-RAM positive control: a twiddle bit of an NTT flipped, then flipped back blind |
| Q11 no-inject | the campaign's per-fault sequence over the whole pool, without injection: 0 failures |
| Q12 bram during, Q13 ff during, Q14 other classes | one bit flipped twice in the same stop: 0 failed bursts |
| Q15 readback | configuration flips are seen and restored; audit and capture are true |
| Q16 end to end | the campaigns' own per-fault code on a few targets per class and timing |
| Q17 program | programming inside a session (the last recovery rung), then a clean check |

## A new build

A new FI build has a new design id. The pool's golden run (`fi.py pool campaigns/idle_all.toml --golden`), the
populations (`fi.py campaign <toml> --dry --live`) and the qualification must then be done again; `run_campaigns.cmd`
does all of it. Merge the firmware once per build ([software/firmware/README.md](../firmware/README.md), step 6).
