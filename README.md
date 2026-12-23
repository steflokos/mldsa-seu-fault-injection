# Single-event upsets in an ML-DSA accelerator on a Kintex UltraScale FPGA

How often does one flipped bit make a hardware ML-DSA implementation fail? This repository holds the MSc thesis
*Reliability of an ML-DSA Hardware Implementation under Fault Injection* (Stefanos Flokos, University of Piraeus,
Department of Informatics, December 2026) and the materials needed to check its results: the data of both
fault-injection campaigns, the analysis scripts, the hardware sources, the firmware and the fault-injection host.

The accelerator signs and verifies with ML-DSA-44 (FIPS 204) on a Trenz TE0841 board with an AMD XCKU040. Two campaigns
injected single-bit upsets into essential configuration bits, flip-flops, distributed RAM and shift registers (LUTRAM),
and block RAM (BRAM). The host scheduled each injection either before a burst of twelve operations (`idle`) or at a
random point within its estimated duration (`during`). A burst includes time spent in firmware between operations.

## Main results

The campaigns recorded 76,225 valid trials, including 37,808 pairs with matching target bits and inputs. The table gives
the share of trials that failed, with 95% Wilson intervals. A trial failed if an operation gave an unexpected result or
did not complete.

| Upset in | Before a burst (`idle`) | During a burst (`during`) |
|---|---:|---:|
| essential configuration bits | 40.26% (39.29 to 41.25) | 39.26% (38.29 to 40.25) |
| flip-flops | 8.54% (7.99 to 9.14) | 9.77% (9.19 to 10.38) |
| LUTRAM contents | no failure in 9,549 trials | 0.26% (0.18 to 0.38) |
| BRAM contents | 1.39% (1.17 to 1.64) | 1.87% (1.62 to 2.17) |

- **Failure rate:** combined with published radiation data, these results give an estimate of about 600 FIT (failures per
  billion device hours) at sea level for high-energy neutrons. Essential configuration bits account for about 99% of it.
- **Critical registers:** the control registers of FIFO buffers were about 9% of the sampled flip-flops but accounted
  for most of their failures.

The failure percentages were measured on this accelerator, placement and workload. The failure rates are model estimates,
not radiation measurements. The thesis also proposes protection measures, which are not implemented here.

## Layout

| Folder | What | Details |
|---|---|---|
| `thesis/` | the thesis (LaTeX) | [below](#build-the-thesis) |
| `data/` | the campaigns, the qualification runs and the build reports | [data/README.md](data/README.md) |
| `analysis_scripts/` | the scripts that recompute the main thesis numbers from `data/` | [below](#recompute-the-main-thesis-numbers) |
| `hardware/` | HLS accelerator, project generator, block designs, constraints, build hooks and checks | [hardware/README.md](hardware/README.md) |
| `software/firmware/` | the self-checking firmware of the MicroBlaze V, and the tools that put it into the bitstream | [software/firmware/README.md](software/firmware/README.md) |
| `software/host/` | the fault-injection host (`fi.py`, package `mldsafi`), its campaign files and the input pool | [software/host/README.md](software/host/README.md) |

## Recompute the main thesis numbers

This needs no board and no FPGA tools, only Python 3.11 or newer. It takes about two minutes.

```
git clone https://github.com/steflokos/mldsa-seu-fault-injection.git
cd mldsa-seu-fault-injection/analysis_scripts
python -m pip install dilithium-py
python -I vulnerability_factors.py
python -I cross_checks.py
python -I failure_rates.py
```

Run these three in this order, because each one reads the output of the scripts before it. The other four scripts can run
in any order. Every script prints its report, and the first four in the table also write it to `analysis_scripts/out/`.

| Script | What it computes | Thesis |
|---|---|---|
| `vulnerability_factors.py` | outcomes and failure percentages per class, timing and kernel, and the paired comparison | 5.4.1, 5.4.2 |
| `cross_checks.py` | cycles per operation, estimated activity at the clock stops, location of the essential-bit failures | 3.3.5, 5.1.1, 6.2 |
| `failure_rates.py` | weight of each class, comparison with AMD's vulnerability factor, FPGA and ASIC failure rates | 5.4.1, 5.4.3, 5.4.4 |
| `fault_localization.py` | failures per flip-flop role and block-RAM group | Chapter 6 |
| `carry_over.py` | whether a failed trial affects the next ones | 3.3.9 |
| `idle_vs_during.py` | further consistency checks between the two campaigns | |
| `stops_near_burst_end.py` | failures by the time left in the burst at the clock stop | |

A few derived values are not printed by any script, such as the alpha-particle cases of the sensitivity tables.

Only `cross_checks.py` needs a package from PyPI. On its first run it signs every pool vector with the reference
`dilithium-py` to count the iterations of the signing loop, which takes about 1.5 minutes, and keeps the counts in
`analysis_scripts/out/sign_iterations.json`. If Python cannot find the package, install it in a virtual environment: the
option `-I` ignores packages installed for the current user only.

Rows used for the rates: the last attempt per target, without INFRA rows, without multi-bit configuration faults
(`obs` = `SEEN+OTHER` outside the `ff` class) and without `during-late` rows.

## Rebuild the hardware and run a campaign

1. Generate the accelerator IP and one of the four Vivado projects, then click Generate Bitstream
   ([hardware/README.md](hardware/README.md)).
2. Build the firmware in Vitis and merge it into the FI bitstream ([software/firmware/README.md](software/firmware/README.md)).
3. Qualify the rig and run the campaigns with the host ([software/host/README.md](software/host/README.md)).

What this needs:

- the board: Trenz TE0841-40-1C (XCKU040-1SFVA784C), a JTAG adapter and the board's USB UART;
- AMD Vivado and Vitis 2025.2, with a license that covers the XCKU040, and the TE0841 board files from the Vivado Store;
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

## Cite

```bibtex
@mastersthesis{flokos2026mldsa,
  author = {Stefanos Flokos},
  title  = {Reliability of an {ML-DSA} Hardware Implementation under Fault Injection},
  school = {University of Piraeus, Department of Informatics},
  year   = {2026},
  month  = dec,
  url    = {https://github.com/steflokos/mldsa-seu-fault-injection}
}
```

## Licenses

| Part | License |
|---|---|
| code of this work: `software/`, `analysis_scripts/`, `hardware/scripts/` (except the vendor files below), `hardware/constraints/` | MIT ([LICENSE](LICENSE)) |
| the thesis (`thesis/`) and the data (`data/`) | CC BY 4.0 ([LICENSE-CC-BY-4.0.md](LICENSE-CC-BY-4.0.md)), with the exceptions listed there |
| `hardware/hls/`: the ML-DSA accelerator, a fork of [bsc-loca/PQC-Crystals-HLS-Accelerators](https://github.com/bsc-loca/PQC-Crystals-HLS-Accelerators) (upstream commit `d49395e`) | Solderpad Hardware License 0.51 ([hardware/hls/LICENSE](hardware/hls/LICENSE)) |
| `hardware/skraft_gating/` (the SK-RAFT client's reference clock gate and our wrapper of it) and the vendor files of `hardware/scripts/bram_hold/` (`bram_hold_hook.tcl`, `bram_hold_pass.tcl`, `bram_hold_pass_vendor_1.0.1.tcl`; SOLIDKOSMOS S.A., two of them changed) | Apache License 2.0 (`NOTICE.md` and `LICENSE-APACHE-2.0.md` in each folder) |

The host checks the board against [dilithium-py](https://github.com/GiacomoPope/dilithium-py), installed from PyPI and
not copied here.
