# Qualification 2026-12-03_0840_493f6d79

Rig selftest of design 493f6d798d7a98c3: `fi.py selftest --qualify --q Q4:500,Q12:500,Q13:500,Q14:300,Q16:25`. SK-RAFT server 1.0.11, firmware fw3 Nov 15 2026 09:52:38, host 3.5.3. Started 2026-12-03 08:40:48, ended 2026-12-03 08:54:26 (14 min with attach and programming).

**Result: PASS**. Campaigns read the latest record of each test of this design made with the same SK-RAFT server version (host 3.5.0 or later) and do not start until every test they need has passed (campaign.require_qualification); Q9 and Q11 gate nothing.

## Tests

| test | what it checks | n | failed | result | 95 % upper bound | detail | time (s) |
|---|---|---|---|---|---|---|---|
| Q1 | every vector of the loaded set signed and verified byte-exact against the reference | 4 | 0 | pass | - | firmware fw3 Nov 15 2026 09:52:38; main burst 5.6 ms, duty 78% | 0.6 |
| Q4 | clock stopped at a random moment inside a burst (during), no injection | 500 | 0 | pass | 0.006 | late stops 0 | 6.1 |
| Q12 | a block-RAM bit flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 0.006 | late stops 0, 500 block-RAM bits, inject_at 43.2 ms | 47.3 |
| Q13 | a design flip-flop flipped twice inside a running burst: no burst broken | 500 | 0 | pass | 0.006 | late stops 0, 500 design flip-flops, inject_at 8.8 ms | 14.4 |
| Q14 | double flips of ess and lutram (idle and inside a burst), ff and bram (idle): no burst broken | 1,800 | 0 | pass | 0.0017 | ess idle 0/300; ess during 0/300; lutram idle 0/300; lutram during 0/300; ff idle 0/300; bram idle 0/300 | 85.2 |
| Q16 | the campaigns' own per-fault code on every class and timing, with their settings | 216 | 0 | pass | 0.014 | 216 of 216 faults, 16 control faults; final check clean, audit 0 bits; idle_all about 3.8 h, during_all about 3.3 h | 128.9 |

The upper bound is the one-sided 95 % bound of the failure rate when no failure was seen in n trials (the rule of three, 3 / n; shown for n of at least 10). n counts pings (Q0), vectors (Q1), bursts (Q2), stop cycles (Q3 to Q5, Q12 to Q14), recovery rungs run (Q7), classes (Q8), control bits (Q10), single-vector bursts (Q11), columns, the audit and captures (Q15) and faults (Q16; failed = problems found).

## Q14: double flips per class and timing

| cell | stops | failed | inject_at (ms) | 95 % upper bound |
|---|---|---|---|---|
| ess idle | 300 | 0 | 2.1 | 0.01 |
| ess during | 300 | 0 | 2.2 | 0.01 |
| lutram idle | 300 | 0 | 6.6 | 0.01 |
| lutram during | 300 | 0 | 6.5 | 0.01 |
| ff idle | 300 | 0 | 8.9 | 0.01 |
| bram idle | 300 | 0 | 43.4 | 0.01 |

## Q16: the campaigns' per-fault code, end to end

- 216 of 216 faults (25 per class at idle and the same bits at during, plus 16 control faults), 128 s; settings: reset before every fault, LUT-RAM flip-back, pool inputs, ess observed, one flip-flop captured at idle, lutram and bram unobserved.
- Outcomes: bram during: MASKED 25; bram idle: MASKED 25; control during: SDC 4, DUE_HANG 4; control idle: SDC 4, DUE_HANG 4; ess during: MASKED 14, SDC 9, DUE_HANG 2; ess idle: MASKED 14, DUE_HANG 2, SDC 9; ff during: SDC 1, MASKED 22, DUE_HANG 2; ff idle: MASKED 22, SDC 1, DUE_HANG 2; lutram during: MASKED 25; lutram idle: MASKED 25.
- At the end: check clean, audit 0 configuration bits changed.
- Problems: 0.

| class and timing | seconds per fault |
|---|---|
| bram during | 0.319 |
| bram idle | 0.319 |
| ess during | 0.346 |
| ess idle | 0.342 |
| ff during | 0.297 |
| ff idle | 0.297 |
| ff idle observed | 22.061 |
| lutram during | 0.249 |
| lutram idle | 0.25 |

- idle_all: 37,809 faults, about 3.8 h (the mean time per fault above, 1 % of the idle flip-flops captured, one audit per 1,000 faults; plus about 14 min to attach and program).
- during_all: 38,416 faults, about 3.3 h (the mean time per fault above, 1 % of the idle flip-flops captured, one audit per 1,000 faults; plus about 14 min to attach and program).

Every fault: `q16_results.csv` in the `q16` folder.
