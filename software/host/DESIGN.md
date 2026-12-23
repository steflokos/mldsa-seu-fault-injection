# The workload per fault: design decisions D1-D11

The host code cites these decisions as `DESIGN.md, D<n>`. They fix what the board runs while a fault is in place, how a
fault starts, and how the board recovers after it. The number of faults per class is not decided here: it comes from
the sample-size formula of Leveugle et al. (DATE 2009) with `[sampling]` in `config/default.toml` (about 9,600 per class
for a margin of 1 percentage point at 95 % confidence, p = 0.5). The thesis (`thesis/`, Chapters 3 and 4) gives the
reasons in full.

| # | Decision | Value |
|---|---|---|
| D1 | Operation sets per fault | **4 sets** (12 operations): sign, verify and tampered verify, one round over 4 distinct vectors. Repeating the same inputs a second round exposed no further fault. |
| D2 | Tampered verify (N) | The vector's valid signature with one bit flipped; it must be rejected. N is the only operation that can observe a **false accept** (`VER_FALSE_ACCEPT`). |
| D3 | Inputs | A fixed, seeded pool of **64 key pairs x 64 messages = 4,096 vectors** (`fi.py pool --build`). Key 0 is the NIST ACVP key of tgId 13 / tcId 184; keys 1-63 come from `ML-DSA.KeyGen_internal(ξ)` with a seeded ξ. Messages of 1-1,024 bytes, contexts of 0-255 bytes, deterministic and hedged signing. Golden signatures from the reference implementation (`dilithium-py`). |
| D4 | Rotation | **Per fault**: each fault loads its own key and 4 of that key's messages, drawn from a seed keyed on the target (class, frame, word, bit). The draw is reproducible, and the same bit gets the same inputs in both campaigns, so the idle and during samples pair bit for bit. |
| D5 | Order | **Interleaved**: one burst, per vector S, V, N. The failing operation and its vector are known exactly, and a stop inside a burst lands in each kind in proportion to its busy time. |
| D6 | Post-check | After the repair, one round of the same 4 sets. A failure there with a clean main workload is a latent effect (`LATENT`). |
| D7 | Golden run | Every pool vector once, without a fault, on the board before the campaign (`fi.py pool --golden`): the signature must equal the reference byte for byte, the verify must accept, N must reject. The run records the expected return and reject codes and the cycle counts. |
| D8 | Recovery | The ladder `reset`, `frame`, `program` (`recovery.rungs`), **no scrub**. Configuration and block-RAM flips are undone before the reset, also after a hang or a crash; the outcome is decided by the main burst before that. |
| D9 | Reads and timing | **Nothing is read inside a running burst.** The flip-flop capture runs at idle only. At during timing the configuration and LUT-RAM observers read the target's column before and after the burst. Block RAM is never read (the server masks block-RAM content readback): its flip is injected inside the stop and undone once after the burst. Block RAM at during timing needs a build in which every block-RAM port is held (`hardware/scripts/bram_hold/`). |
| D10 | Classes | **Disjoint populations** inside the injection region: `ess` the essential configuration bits without the `.ll` state bits and the frames' middle words (44,770,068), `ff` the design's flip-flops without the ones the FI build adds (163,153), `lutram` (1,658,880) and `bram` (5,732,352) the memory contents. |
| D11 | Start of a fault | **A reset before every fault** (`recovery.reset_before_fault`): the firmware-forced watchdog reset, the fault's inputs, the watchdog armed, one check burst that must be clean, then the injection. Without it a fault meets whatever control state the previous fault left behind a clean post-check. About 0.25 s per fault. |

The populations in D10 are the host's counts for the FI build of this repository; `fi.py campaign --dry` prints them
for a build, and the campaigns' `summary.md` files in `data/` list them next to the server's own counts.
