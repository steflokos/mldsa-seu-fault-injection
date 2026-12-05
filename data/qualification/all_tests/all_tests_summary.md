# Qualification 2026-12-02_2220_493f6d79

Rig selftest of design 493f6d798d7a98c3: `fi.py selftest --qualify --q Q0,Q2:200,Q3:100,Q4:500,Q5:100,Q6:100,Q7,Q8,Q9,Q10,Q12:500,Q13:500,Q14:300,Q15,Q16:25,Q17,Q11:4`. SK-RAFT server 1.0.11, firmware fw3 Nov 15 2026 09:52:38, host 3.5.1. Started 2026-12-02 22:20:07, ended 2026-12-02 23:07:16 (47 min with attach and programming).

**Result: PASS**. Campaigns read the latest record of each test of this design made with the same SK-RAFT server version (host 3.5.0 or later) and do not start until every test they need has passed (campaign.require_qualification); Q9 and Q11 gate nothing.

## Tests

| test | what it checks | n | failed | result | 95 % upper bound | detail | time (s) |
|---|---|---|---|---|---|---|---|
| Q0 | PING round trip over the UART (median at most 5 ms) | 50 | - | pass | - | median 0.99 ms, max 1.11 ms | 0.1 |
| Q1 | every vector of the loaded set signed and verified byte-exact against the reference | 4 | 0 | pass | - | firmware fw3 Nov 15 2026 09:52:38; main burst 5.6 ms, duty 78% | 0.6 |
| Q2 | main bursts, no clock stop, no injection | 200 | 0 | pass | 0.015 | duty 0.779, 0.009 s per burst | 1.8 |
| Q3 | clock stopped and started between bursts (idle), then a burst | 100 | 0 | pass | 0.03 |  | 1.1 |
| Q4 | clock stopped at a random moment inside a burst (during), no injection | 500 | 0 | pass | 0.006 | late stops 0 | 6.1 |
| Q5 | one fixed flip-flop flipped twice with the clock stopped, then a burst | 100 | 0 | pass | 0.03 | flip-flop 0x1504:0:12 | 3.0 |
| Q6 | firmware-forced watchdog reset (N times): boot cause forced, then a clean burst | 100 | 0 | pass | 0.03 | BOOT,101,forced,wdt=0x000059c8 | 20.8 |
| Q7 | configuration bits left in place, removed by each recovery rung | 2 | 0 | pass | - | frame pass, reset pass | 0.6 |
| Q8 | the planner's populations against the server's bit counts (within 2 %) | 4 | 0 | pass | - | ess 46,628,441 / 46,612,973 (44,770,068 injected); lutram 1,658,880 / 1,658,880; bram 5,732,352 / 5,732,352; ff 175,814 / 175,814 (163,153 injected) (host / server; injected: after the population rules' exclusions) | 8.7 |
| Q9 | time of each step of a fault (no pass criterion) | - | - | - | - | freeze_thaw_ms 1.43, column_frames 12, column_read_ms 5.1, inject_cram_ms 2.01, inject_ff_ms 9.06, inject_lutram_ms 7.57, inject_bram_ms 38.87, full_read_s 10.94, capture_s 10.86, main_burst_ms 9.0, check_burst_ms 9.0, reset_before_fault_ms 197.9 | 22.4 |
| Q10 | twiddle-bit flips fail the workload, also after a reset, until ONE blind flip-back (no readback) | 8 | 0 | pass | - | main failed 8, still failing after a reset 8, clean after one flip-back 8; block-RAM readback masked | 7.4 |
| Q11 | the whole input pool with the campaign's per-fault sequence, no injection | 16,384 | 0 | pass | 0.00018 | 4 of 4 passes, 4096 sets with a sham stop, each after a reset (D11); cycle counts outside +-100: 0; audit 0 bits | 1200.5 |
| Q12 | a block-RAM bit flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 0.006 | late stops 0, 500 block-RAM bits, inject_at 44.9 ms | 49.3 |
| Q13 | a design flip-flop flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 0.006 | late stops 0, 500 design flip-flops, inject_at 9.0 ms | 14.1 |
| Q14 | double flips of ess and lutram (idle and inside a burst), ff and bram (idle): no burst broken | 1,800 | 0 | pass | 0.0017 | ess idle 0/300; ess during 0/300; lutram idle 0/300; lutram during 0/300; ff idle 0/300; bram idle 0/300 | 85.8 |
| Q15 | configuration readback: ess flips seen and restored, columns written back, the audit, the capture | 23 | 0 | pass | 0.13 | 20 columns: seen 20, restored 20, written back unchanged 20; audit: flip found True, after the flip-back 0 bits; capture saw 2 of 2 | 88.4 |
| Q16 | the campaigns' own per-fault code on every class and timing, with their settings | 216 | 0 | pass | 0.014 | 216 of 216 faults, 16 control faults; final check clean, audit 0 bits; idle_all about 3.8 h, during_all about 3.2 h | 125.7 |
| Q17 | programming inside a session (the last recovery rung), then a clean workload | 1 | 0 | pass | - | programmed in 593 s; main workload clean | 593.5 |

The upper bound is the one-sided 95 % bound of the failure rate when no failure was seen in n trials (the rule of three, 3 / n; shown for n of at least 10). n counts pings (Q0), vectors (Q1), bursts (Q2), stop cycles (Q3 to Q5, Q12 to Q14), recovery rungs run (Q7), classes (Q8), control bits (Q10), single-vector bursts (Q11), columns, the audit and captures (Q15) and faults (Q16; failed = problems found).

## Q11: the no-injection run

- Passes: 4 of 4, 4,096 vectors and 1,024 sets per pass, 294.6 s per pass.
- Vector runs: 16,384, each vector alone in a burst: sign, verify, verify of a tampered signature.
- Sets: 4,096, each started by a reset, its inputs and a clean check burst (D11), then with a sham fault and the post-check: idle 2,046, during 2,046 (late 0), capture 4.
- Failures: vector runs 0, main bursts 0, post checks 0, loads 0, crashes 0, pre checks 0.
- Cycle counts against the golden run: exact 4,658 of 16,384 (28.4%), within +-100 16,384, outside 0; largest difference 23 cycles; vectors whose counts changed between passes: 2,376.
- Configuration audit: 4 full readbacks, 0 bits changed.
- Board over Q11: boots 4096, failed ops 0, timeouts 0, bus faults 0, crc errors 1, wdt armed True, resets by q11 0, routine resets 4096.
- Die temperature: 55.0 to 58.9 C.
- 95 % upper bounds (0 failures): 0.00018 per vector run, 0.00073 per set.

| pass | failed | cycle counts off | audit bits | boots | temperature (C) | time (s) |
|---|---|---|---|---|---|---|
| 1 | 0 | 0 | 0 | 1024 | 55.0 | 293.8 |
| 2 | 0 | 0 | 0 | 2048 | 57.4 | 295.8 |
| 3 | 0 | 0 | 0 | 3072 | 58.5 | 293.0 |
| 4 | 0 | 0 | 0 | 4096 | 58.9 | 295.9 |

Every vector run and set: `q11_vectors.csv`, `q11_sets.csv`.

## Q10: block-RAM positive control

Block-RAM readback of column 0x820080-0x8200ff before any flip: 128 frames, all identical, 1536 ones, 0 of them off the mask positions; the control bit reads 0 (the server's mask: nothing is decided from it).

| control | target | main workload with the flip | check after a reset | check after ONE flip-back | ok |
|---|---|---|---|---|---|
| control sign zetas101_U entry 200 bit 5 (table bit 1) | 0x00820099:66:0 | 1 failed ops, flags HANG ABORTED | 1 failed ops [0], flags HANG ABORTED | clean | yes |
| control sign zetas109_U entry 200 bit 5 (table bit 1) | 0x00820119:116:0 | 4 failed ops, flags - | 4 failed ops [0, 3, 6, 9], flags - | clean | yes |
| control sign zetas62_U entry 200 bit 5 (table bit 1) | 0x00800299:43:0 | 1 failed ops, flags HANG ABORTED | 1 failed ops [0], flags HANG ABORTED | clean | yes |
| control sign zetas86_U entry 200 bit 5 (table bit 1) | 0x00800099:86:0 | 1 failed ops, flags HANG ABORTED | 1 failed ops [0], flags HANG ABORTED | clean | yes |
| control sign zetas93_U entry 200 bit 5 (table bit 1) | 0x00800199:66:0 | 1 failed ops, flags HANG ABORTED | 1 failed ops [0], flags HANG ABORTED | clean | yes |
| control verify zetas117_U entry 200 bit 5 (table bit 1) | 0x00820399:33:0 | 4 failed ops, flags - | 4 failed ops [1, 4, 7, 10], flags - | clean | yes |
| control verify zetas69_U entry 200 bit 5 (table bit 1) | 0x00820499:43:0 | 4 failed ops, flags - | 4 failed ops [1, 4, 7, 10], flags - | clean | yes |
| control verify zetas77_U entry 200 bit 5 (table bit 1) | 0x00820499:33:0 | 4 failed ops, flags - | 4 failed ops [1, 4, 7, 10], flags - | clean | yes |

## Q14: double flips per class and timing

| cell | stops | failed | inject_at (ms) | 95 % upper bound |
|---|---|---|---|---|
| ess idle | 300 | 0 | 2.1 | 0.01 |
| ess during | 300 | 0 | 2.1 | 0.01 |
| lutram idle | 300 | 0 | 6.4 | 0.01 |
| lutram during | 300 | 0 | 6.4 | 0.01 |
| ff idle | 300 | 0 | 8.6 | 0.01 |
| bram idle | 300 | 0 | 43.6 | 0.01 |

## Q15: configuration readback

- Columns: 20, flip seen exactly 20, restored by the flip-back 20, written back as read and unchanged 20, check clean after 20.
- Audit: golden of 26,109 configuration frames, 0 bits change by themselves, 10.7 s per read; a flip left in place found as ['0x0000260a:118:16'] (exactly the flip: True); after the flip-back 0 bits differ.
- Flip-flop capture: 2 of 2 flips seen, [10.7, 10.6] s per capture.

## Q16: the campaigns' per-fault code, end to end

- 216 of 216 faults (25 per class at idle and the same bits at during, plus 16 control faults), 126 s; settings: reset before every fault, LUT-RAM flip-back, pool inputs, ess observed, one flip-flop captured at idle, lutram and bram unobserved.
- Outcomes: bram during: MASKED 25; bram idle: MASKED 25; control during: MASKED 4, DUE_HANG 2, SDC 2; control idle: SDC 4, DUE_HANG 4; ess during: MASKED 17, SDC 7, DUE_HANG 1; ess idle: MASKED 14, DUE_HANG 2, SDC 9; ff during: SDC 2, MASKED 21, DUE_HANG 2; ff idle: MASKED 22, SDC 1, DUE_HANG 2; lutram during: MASKED 25; lutram idle: MASKED 25.
- At the end: check clean, audit 0 configuration bits changed.
- Problems: 0.

| class and timing | seconds per fault |
|---|---|
| bram during | 0.319 |
| bram idle | 0.317 |
| ess during | 0.31 |
| ess idle | 0.34 |
| ff during | 0.294 |
| ff idle | 0.299 |
| ff idle observed | 21.898 |
| lutram during | 0.248 |
| lutram idle | 0.249 |

- idle_all: 37,809 faults, about 3.8 h (the mean time per fault above, 1 % of the idle flip-flops captured, one audit per 1,000 faults; plus about 14 min to attach and program).
- during_all: 38,416 faults, about 3.2 h (the mean time per fault above, 1 % of the idle flip-flops captured, one audit per 1,000 faults; plus about 14 min to attach and program).

Every fault: `q16_results.csv` in the `q16` folder.

## Q8: populations

| class | host (drawn from) | host before exclusions | server |
|---|---|---|---|
| ess | 44,770,068 | 46,628,441 | 46,612,973 |
| lutram | 1,658,880 | 1,658,880 | 1,658,880 |
| bram | 5,732,352 | 5,732,352 | 5,732,352 |
| ff | 163,153 | 175,814 | 175,814 |

## Q9: time per step of a fault

| step | value |
|---|---|
| freeze_thaw_ms | 1.43 |
| column_frames | 12 |
| column_read_ms | 5.1 |
| inject_cram_ms | 2.01 |
| inject_ff_ms | 9.06 |
| inject_lutram_ms | 7.57 |
| inject_bram_ms | 38.87 |
| full_read_s | 10.94 |
| capture_s | 10.86 |
| main_burst_ms | 9.0 |
| check_burst_ms | 9.0 |
| reset_before_fault_ms | 197.9 |
