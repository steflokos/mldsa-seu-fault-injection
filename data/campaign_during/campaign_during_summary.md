# Campaign 2026-12-03_0854_during_all

All classes of the accelerator at during timing: ess, ff, lutram and bram by the formula (seed 42)

## Outcomes per class

| class | timing | n | MASKED | SDC | DUE_HANG | DUE_CRASH | LATENT | INFRA | multi-bit (left out) | valid | VF (95 % CI) | VF lenient (95 % CI) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bram | during | 9604 | 9424 | 104 | 76 | 0 | 0 | 0 | 0 | 9604 | 0.019 (0.016-0.022) | 0.016 (0.014-0.019) |
| bram | during-late | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0.000 (0.000-0.793) | 0.000 (0.000-0.793) |
| ess | during | 9638 | 5833 | 2851 | 909 | 0 | 11 | 0 | 34 | 9604 | 0.393 (0.383-0.402) | 0.359 (0.349-0.368) |
| ff | during | 9604 | 8666 | 478 | 446 | 0 | 14 | 0 | 0 | 9604 | 0.098 (0.092-0.104) | 0.093 (0.087-0.099) |
| lutram | during | 9604 | 9579 | 25 | 0 | 0 | 0 | 0 | 0 | 9604 | 0.003 (0.002-0.004) | 0.002 (0.001-0.003) |

INFRA and multi-bit rows (the observer saw other bits of the column change too: not a single-bit upset) are left out of every rate; the top-up drew a replacement for each.

## Sizing: planned against reached

| class | mode | timing | N | N used | n planned | n drawn | valid | margin reached (Leveugle, 95 %) | note |
|---|---|---|---|---|---|---|---|---|---|
| ess | formula | during | 44,770,068 | inf | 9,604 | 9638 | 9604 | 0.0098 |  |
| ff | formula | during | 163,153 | inf | 9,604 | 9604 | 9604 | 0.0059 |  |
| lutram | formula | during | 1,658,880 | inf | 9,604 | 9604 | 9604 | 0.0010 |  |
| bram | formula | during | 5,732,352 | inf | 9,604 | 9605 | 9604 | 0.0027 |  |

## Was the flip seen (observer)

| class | n | SEEN | SEEN+OTHER | ELSEWHERE | NOT_SEEN | restored after flip-back | still flipped after the burst |
|---|---|---|---|---|---|---|---|
| ess | 9638 | 9604 | 34 | 0 | 0 | 9638/9638 | - |

## SDC detail

| class | n | TRANSIENT | PERSISTENT | kinds | faulty signature verifies |
|---|---|---|---|---|---|
| bram | 104 | 58 | 46 | SIG_WRONG 71, VER_FALSE_REJECT 33 | 26 |
| ess | 2862 | 779 | 2083 | SIG_WRONG 1484, VER_FALSE_REJECT 1380, VER_BADCODE 2 | 325 |
| ff | 478 | 181 | 297 | SIG_WRONG 257, VER_FALSE_REJECT 223, SIG_NOWRITE 1 | 45 |
| lutram | 25 | 25 | 0 | SIG_WRONG 18, VER_FALSE_REJECT 7 | 10 |

## Recovery needed

-: 36433, reset: 1997, frame: 19, program: 2

## Clean-state audits

40 audits, 0 found a leftover configuration flip.

## Time per fault (median, ms)

gate 1.5, inject 8.6, observer reads 0.0, main burst 18.0, total 43.0

## Populations (host / server)

- ess: 44,770,068 / 46612973
- ff: 163,153 / 175814
- lutram: 1,658,880 / 1658880
- bram: 5,732,352 / 5732352
