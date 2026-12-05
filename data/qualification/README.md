# Qualification of the rig

Before a campaign, the host tests the rig on the FI build with `fi.py selftest --qualify`. A campaign starts only when
every test it needs has passed for this design and this SK-RAFT server version (`campaign.require_qualification`). The
tests are described in [software/host/README.md](../../software/host/README.md#qualification).

Two runs qualified the two campaigns:

| Folder | Tests | Host | Ran before | Started, length | Original name |
|---|---|---|---|---|---|
| `all_tests/` | every test, Q0 to Q17 | 3.5.1 | the idle campaign | 2026-12-02 22:20, 47 min | `qualification/2026-12-02_2220_493f6d79` |
| `in_burst_tests/` | the tests of the in-burst path again (Q1, Q4, Q12, Q13, Q14, Q16), on the host of the during campaign | 3.5.3 | the during campaign | 2026-12-03 08:40, 14 min | `qualification/2026-12-03_0840_493f6d79` |

The commands were `fi.py selftest --qualify --q Q0,Q2:200,Q3:100,Q4:500,Q5:100,Q6:100,Q7,Q8,Q9,Q10,Q12:500,Q13:500,Q14:300,Q15,Q16:25,Q17,Q11:4`
and `fi.py selftest --qualify --q Q4:500,Q12:500,Q13:500,Q14:300,Q16:25`. Both used SK-RAFT server 1.0.11, the FI build
(design `493f6d798d7a98c3`) and firmware `fw3 Nov 15 2026 09:52:38`.

## Results of both runs

Every test that ran passed, in both runs. A blank cell: the test was not part of that run. The measurements, the 95 %
upper bounds and the times of each test are in `<run>/<run>_summary.md`.

| Test | What it checks | `all_tests`: n | failed | result | `in_burst_tests`: n | failed | result |
|---|---|---|---|---|---|---|---|
| Q0 | PING round trip over the UART (median at most 5 ms) | 50 | - | pass | | | |
| Q1 | every vector of the loaded set signed and verified byte-exact against the reference | 4 | 0 | pass | 4 | 0 | pass |
| Q2 | main bursts, no clock stop, no injection | 200 | 0 | pass | | | |
| Q3 | clock stopped and started between bursts (idle), then a burst | 100 | 0 | pass | | | |
| Q4 | clock stopped at a random moment inside a burst (during), no injection | 500 | 0 | pass | 500 | 0 | pass |
| Q5 | one fixed flip-flop flipped twice with the clock stopped, then a burst | 100 | 0 | pass | | | |
| Q6 | firmware-forced watchdog reset (N times): boot cause forced, then a clean burst | 100 | 0 | pass | | | |
| Q7 | configuration bits left in place, removed by each recovery rung | 2 | 0 | pass | | | |
| Q8 | the planner's populations against the server's bit counts (within 2 %) | 4 | 0 | pass | | | |
| Q9 | time of each step of a fault (no pass criterion) | - | - | - | | | |
| Q10 | twiddle-bit flips fail the workload, also after a reset, until ONE blind flip-back (no readback) | 8 | 0 | pass | | | |
| Q11 | the whole input pool with the campaign's per-fault sequence, no injection | 16,384 | 0 | pass | | | |
| Q12 | a block-RAM bit flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 500 | 0 | pass |
| Q13 | a design flip-flop flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 500 | 0 | pass |
| Q14 | double flips of ess and lutram (idle and inside a burst), ff and bram (idle): no burst broken | 1,800 | 0 | pass | 1,800 | 0 | pass |
| Q15 | configuration readback: ess flips seen and restored, columns written back, the audit, the capture | 23 | 0 | pass | | | |
| Q16 | the campaigns' own per-fault code on every class and timing, with their settings | 216 | 0 | pass | 216 | 0 | pass |
| Q17 | programming inside a session (the last recovery rung), then a clean workload | 1 | 0 | pass | | | |

## The files of a run

The same files as a campaign folder (`<run>_manifest.json`, `<run>_plan.csv`, `<run>_state.json`, `<run>_summary.md`,
`events.log`, `session.log`; [data/README.md](../README.md#a-campaign-folder)), plus:

| File | What |
|---|---|
| `<run>_qualify.json` | every test with its verdict and measurements |
| `qualify_record.json` | the record the host checks before it starts a campaign |
| `q11_sets.csv`, `q11_vectors.csv` | `all_tests/` only. Q11, the campaign's per-fault sequence over the whole pool without injection: one row per set and per vector |
| `q16/` | Q16, the campaigns' own per-fault code on a few targets per class and timing |

The host reads these folders under their new names, from `software/host`: `fi.py status ../../data/qualification/all_tests`.
