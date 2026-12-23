# Single-event upsets in an ML-DSA accelerator on a Kintex UltraScale FPGA

This repository holds the MSc thesis *Reliability of an ML-DSA Hardware Implementation under Fault Injection*
(University of Piraeus, Department of Informatics, 2026) and the materials used in the study.

- the per-fault data of the two fault-injection campaigns and their qualification runs;
- scripts for the statistical analysis and failure-rate estimates in Chapters 5 and 6;
- the HLS source of the ML-DSA-44 accelerator and Tcl scripts for generating the four Vivado projects;
- the firmware of the MicroBlaze V and the fault-injection host program.

The accelerator signs and verifies with ML-DSA-44 (FIPS 204) on a Trenz TE0841 board with an AMD XCKU040.
Two campaigns tested single-bit upsets in essential configuration bits, flip-flops, distributed RAM and shift
registers, and block RAM. The host scheduled each injection either before a burst of twelve operations (`idle`)
or at a random point within its estimated duration (`during`). A burst includes time spent in firmware between
operations. The study recorded 76,225 valid trials, including 37,808 pairs with matching target bits and inputs.
The thesis distinguishes the observed outcomes from modelled failure rates and proposed protection measures.

## Layout

| Folder | What | Details |
|---|---|---|
| `thesis/` | the thesis (LaTeX) | build below |
| `data/` | the campaigns, the qualification runs and the build reports | [data/README.md](data/README.md) |
| `analysis_scripts/` | the scripts that recompute the main thesis numbers from `data/` | below |
| `hardware/` | HLS accelerator, project generator, block designs, constraints, build hooks and checks | [hardware/README.md](hardware/README.md) |
| `software/firmware/` | the self-checking firmware of the MicroBlaze V, and the tools that put it into the bitstream | [software/firmware/README.md](software/firmware/README.md) |
| `software/host/` | the fault-injection host (`fi.py`, package `mldsafi`), its campaign files and the input pool | [software/host/README.md](software/host/README.md) |

## Recompute the main thesis numbers (no board, no FPGA tools)

The analysis scripts need Python 3.11 or newer and the host package `mldsafi` (they import it from `software/host`). They
use the standard library, except `cross_checks.py`: on its first run it signs every pool vector with the reference
`dilithium-py` (`pip install dilithium-py`, about 1.5 minutes) to count the iterations of the signing loop, and caches
the counts in `analysis_scripts/out/sign_iterations.json`.

```
cd analysis_scripts
python -I vulnerability_factors.py   # outcomes and VF per class and timing, kernels, paired idle / during tables
python -I cross_checks.py            # duty cycle, stop instants, tampered-signature checks, reconciliations
python -I failure_rates.py           # the rest of Chapter 5: weights, DVF, FIT and mean times, coverage, ASIC estimate
python -I fault_localization.py      # Chapter 6: flip-flop roles and block-RAM groups, paired per role
python -I idle_vs_during.py          # the during campaign against the idle campaign
python -I stops_near_burst_end.py    # during stops near the end of the burst
python -I carry_over.py              # carry-over between consecutive faults
```

Run the first three in this order: `cross_checks.py` reads the output of `vulnerability_factors.py`, and
`failure_rates.py` reads both. Every script prints its report; the first four also write it to `analysis_scripts/out/`.

Rows used for the rates: the last attempt per target, without INFRA rows, without multi-bit configuration faults
(`obs` = `SEEN+OTHER` outside the `ff` class) and without `during-late` rows.

## Rebuild the hardware and run a campaign

1. Generate the accelerator IP and one of the four Vivado projects, then click Generate Bitstream
   ([hardware/README.md](hardware/README.md)).
2. Build the firmware in Vitis and merge it into the FI bitstream ([software/firmware/README.md](software/firmware/README.md)).
3. Qualify the rig and run the campaigns with the host ([software/host/README.md](software/host/README.md)).

What this needs:

- the board: Trenz TE0841-40-1C (XCKU040-1SFVA784C), a JTAG adapter and the board's USB UART;
- AMD Vivado and Vitis 2025.2, with a licence that covers the XCKU040, and the TE0841 board files from the Vivado Store;
- SK-RAFT 1.0.11 (server and Python client) for injection and readback. SK-RAFT is proprietary software of
  SOLIDKOSMOS S.A. and is **not** part of this repository;
- Python 3.11 or newer.

## Build the thesis

TeX Live 2026 (pdflatex, biber, latexmk). In `thesis/`:

```
latexmk -pdf main.tex
```

The PDF is written to `thesis/build/main.pdf`. The seven chapters included by `thesis/main.tex` form the thesis.
The older `thesis/chapters/appendix_*.tex` files are outside the manuscript.

## Licences

| Part | Licence |
|---|---|
| code of this work: `software/`, `analysis_scripts/`, `hardware/scripts/` (except the vendor files below), `hardware/constraints/` | MIT ([LICENSE](LICENSE)) |
| the thesis (`thesis/`) and the data (`data/`) | CC BY 4.0 ([LICENSE-CC-BY-4.0.md](LICENSE-CC-BY-4.0.md)), with the exceptions listed there |
| `hardware/hls/`: the ML-DSA accelerator, a fork of [bsc-loca/PQC-Crystals-HLS-Accelerators](https://github.com/bsc-loca/PQC-Crystals-HLS-Accelerators) (upstream commit `d49395e`) | Solderpad Hardware License 0.51 ([hardware/hls/LICENSE](hardware/hls/LICENSE)) |
| `hardware/skraft_gating/` (the SK-RAFT client's reference clock gate and our wrapper of it) and the vendor files of `hardware/scripts/bram_hold/` (`bram_hold_hook.tcl`, `bram_hold_pass.tcl`, `bram_hold_pass_vendor_1.0.1.tcl`; SOLIDKOSMOS S.A., two of them changed) | Apache License 2.0 (`NOTICE.md` and `LICENSE-APACHE-2.0.md` in each folder) |

The host checks the board against [dilithium-py](https://github.com/GiacomoPope/dilithium-py), installed from PyPI and
not copied here.
