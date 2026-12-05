# Campaign 2026-12-02_2307_idle_all

All classes of the accelerator at idle timing: ess, ff, lutram, bram by the formula (seed 42)

## Outcomes per class

| class | timing | n | MASKED | SDC | DUE_HANG | DUE_CRASH | LATENT | INFRA | multi-bit (left out) | valid | VF (95 % CI) | VF lenient (95 % CI) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bram | idle | 9588 | 9455 | 56 | 77 | 0 | 0 | 0 | 0 | 9588 | 0.014 (0.012-0.016) | 0.014 (0.012-0.016) |
| ess | idle | 9636 | 5736 | 2933 | 930 | 0 | 3 | 0 | 34 | 9602 | 0.403 (0.393-0.412) | 0.367 (0.357-0.376) |
| ff | idle | 9070 | 8295 | 390 | 385 | 0 | 0 | 0 | 0 | 9070 | 0.085 (0.080-0.091) | 0.083 (0.077-0.088) |
| lutram | idle | 9549 | 9549 | 0 | 0 | 0 | 0 | 0 | 0 | 9549 | 0.000 (0.000-0.000) | 0.000 (0.000-0.000) |

INFRA and multi-bit rows (the observer saw other bits of the column change too: not a single-bit upset) are left out of every rate; the top-up drew a replacement for each.

## Sizing: planned against reached

| class | mode | timing | N | N used | n planned | n drawn | valid | margin reached (Leveugle, 95 %) | note |
|---|---|---|---|---|---|---|---|---|---|
| ess | formula | idle | 44,770,068 | 44,770,068 | 9,602 | 9636 | 9602 | 0.0098 |  |
| ff | formula | idle | 163,153 | 163,153 | 9,070 | 9070 | 9070 | 0.0056 |  |
| lutram | formula | idle | 1,658,880 | 1,658,880 | 9,549 | 9549 | 9549 | 0.0000 | 0 failures: VF < 0.0003 (rule of three, 95 %) |
| bram | formula | idle | 5,732,352 | 5,732,352 | 9,588 | 9588 | 9588 | 0.0023 |  |

## Was the flip seen (observer)

| class | n | SEEN | SEEN+OTHER | ELSEWHERE | NOT_SEEN | restored after flip-back | still flipped after the burst |
|---|---|---|---|---|---|---|---|
| ess | 9636 | 9602 | 34 | 0 | 0 | 9636/9636 | - |
| ff | 83 | 83 | 0 | 0 | 0 | - | - |

## SDC detail

| class | n | TRANSIENT | PERSISTENT | kinds | faulty signature verifies |
|---|---|---|---|---|---|
| bram | 56 | 0 | 56 | SIG_WRONG 29, VER_FALSE_REJECT 27 | 0 |
| ess | 2944 | 372 | 2572 | SIG_WRONG 1547, VER_FALSE_REJECT 1399, VER_BADCODE 2 | 346 |
| ff | 390 | 29 | 361 | SIG_WRONG 199, VER_FALSE_REJECT 194, SIG_NOWRITE 1 | 27 |

## Recovery needed

-: 35907, reset: 1915, frame: 19, program: 2

## Clean-state audits

39 audits, 0 found a leftover configuration flip.

## Time per fault (median, ms)

gate 1.7, inject 8.7, observer reads 0.0, main burst 8.2, total 42.0

## Populations (host / server)

- ess: 44,770,068 / 46612973
- ff: 163,153 / 175814
- lutram: 1,658,880 / 1658880
- bram: 5,732,352 / 5732352
