# Hardware: the accelerator and the four Vivado builds

This folder regenerates the hardware of the thesis. Vitis HLS builds the accelerator IP from source, and one Tcl script
creates each of the four Vivado projects from the block designs, constraints and run settings kept here. Opening the
project and clicking **Generate Bitstream** then builds the bitstream. No Vivado project is stored in the repository.

| Path | What |
|---|---|
| `hls/` | the ML-DSA-44 accelerator: a fork of [bsc-loca/PQC-Crystals-HLS-Accelerators](https://github.com/bsc-loca/PQC-Crystals-HLS-Accelerators) (upstream commit `d49395e`) with the FIPS 204 changes listed in `hls/hlsIntegration/README.md`. Solderpad Hardware License 0.51 |
| `scripts/create_project.tcl` | the project generator |
| `scripts/bd/` | the four block designs, exported with `write_bd_tcl` |
| `scripts/setup_project.tcl`, `scripts/setup_fi.tcl` | the run settings (below) |
| `scripts/check_bram_cascades.tcl`, `scripts/pre_place_gate_lut.tcl`, `scripts/bram_hold/` | the build hooks |
| `scripts/audit_isolation.tcl`, `scripts/check_doreg_routed.tcl`, `scripts/build_report.py` | the checks after a build |
| `constraints/` | `config.xdc` (every build), the region and FI constraints, and `skraft_fi_pblock.xdc` (the injection region, for SK-RAFT only) |
| `skraft_gating/` | the clock gate of the FI build (VHDL) |

## The four builds

**SoC (every build):** MicroBlaze V (32-bit, no caches, no debug module), 64 KB local memory, seven 4 KB mailboxes, AXI
UART 16550, interrupt controller, 100 MHz from the 200 MHz board clock. Each mailbox is a true-dual-port block RAM: port
A for the processor, port B wired point to point to one `m_axi` port of the accelerator. The SoC has no debug module, so
the firmware reaches the processor only inside the bitstream.

| Build | Argument | Project | Adds |
|---|---|---|---|
| Baseline | `baseline` | `hw_baseline` | SoC + accelerator |
| WDT | `wdt` | `hw_wdt` | AXI Timebase Watchdog (reset and interrupt, counter width 21) |
| WDT + region | `region` | `hw_floor` | the SoC in its own region: `pb_soc` = clock region X0Y4, exclusive (`constraints/hw_floor_soc_floorplan.xdc`) |
| FI | `fi` | `hw_fi` | SK-RAFT clock gate, block-RAM hold pass with DO_REG conversion, logic-location file (`.ll`) |

Only the additions differ between the builds: the same accelerator netlist, `config.xdc` and run settings throughout.
The FI build is the one the campaigns ran on. Its reasons are in Chapter 4 of the thesis.

## Steps

1. **Install the tools.** AMD Vivado and Vitis 2025.2 (the generator refuses other versions) with a licence that covers
   the XCKU040. In Vivado, install the board files of the Trenz TE0841 (Tools > Vivado Store > Boards; board part
   `trenz.biz:te0841_40_1c:part0:2.0`).

2. **Build the accelerator IP** (Vitis HLS). In `hardware/hls/hlsIntegration`, with no `mldsa/` folder from an earlier
   run:
   ```
   vitis-run --mode hls --tcl scripts/mldsa2.tcl
   ```
   The IP is written to `hls/hlsIntegration/mldsa/mldsa2/impl/ip/`, where the generator looks for it. The 200 MHz target
   of the HLS run is deliberate: the hold registers of the FI build add half-cycle paths, and 200 MHz leaves a 2:1 margin
   for them at the 100 MHz system clock.

3. **Create the project.** In `hardware/`:
   ```
   vivado -mode batch -nojournal -log create_fi.log -source scripts/create_project.tcl -tclargs fi
   ```
   Use `baseline`, `wdt` or `region` for the other builds. The project is created in `hardware/<project>/` and the run
   ends with `CP-OK fi: open .../hw_fi/hw_fi.xpr and click Generate Bitstream`. Options after the build name: `-ip <dir>`
   for an IP folder elsewhere, `-dir <dir>` for another project folder, `-boards <dir>` for a board repository outside
   Vivado's store, `-launch` to run the whole build in batch.

4. **Build.** Open `hardware/<project>/<project>.xpr` in Vivado and click **Generate Bitstream**. Synthesis,
   implementation and the hooks run with the settings below. Run one implementation at a time. In the FI build the hook
   before `opt_design` adds about 10 minutes.

5. **Check the build** (below). For the FI build, also run `check_doreg_routed.tcl`: the host needs the
   `instrumentation_ffs.tsv` it writes.

6. **FI build only: add the firmware.** Export the hardware and build the firmware in Vitis, then merge it into the
   bitstream ([software/firmware/README.md](../software/firmware/README.md)). The host programs
   `hw_fi/hw_fi.runs/impl_1/hw_fi_wrapper_fw.bit` and gives SK-RAFT the `.ll`, the `.ebd` and
   `constraints/skraft_fi_pblock.xdc` (the injection region `mldsa_accel_fi`, the 19 clock regions outside X0Y4). That
   file is never added to Vivado.

The FI deliverables must all come from the same `impl_1` run: `hw_fi_wrapper.bit`, `.ll`, `.ebd` and `.mmi`.

## What the generator reproduces

For each build, the generated project was compared with the project of the thesis: the part and board, the sources, the
constraint files (their rules and flags), the block design (every cell with its IP and every parameter, every net and
interface connection, port and address segment) and the run settings and hooks. The four pairs were identical. The
implementation was not repeated for that comparison. The bitstream header holds the build time, so the SHA-256 in
`data/builds/*/deliverables.sha256` will not match a new build. Compare the reports in `data/builds/` instead.

## Run settings

`scripts/setup_project.tcl`, every build:

| Setting | Why |
|---|---|
| accelerator synthesis run: `max_bram_cascade_height 1` | the hold pass cannot protect cascaded block RAMs; kept in every build so the accelerator netlist is the same. Lost if the accelerator's run is deleted: source the script again |
| `synth_1`: no automatic incremental synthesis | a rerun gives the same result as a clean run |
| `impl_1`: Area_ExploreWithRemap, with phys_opt and post-route phys_opt on | the accelerator fills about 89 % of the LUTs left to it in the region builds |
| hook after link: `check_bram_cascades.tcl` | stops the run if any block RAM is cascaded; logs `CASCADE-CHECK: N block RAMs, 0 in a cascade` |
| bitstream (`config.xdc`): uncompressed, a CRC per frame, readback allowed, essential-bits file, SPI x4 | SK-RAFT's file conventions, the same in every build |

`scripts/setup_fi.tcl` adds, in the FI build only:

- the hook before `opt_design`, `bram_hold/bram_hold_hook.tcl`. It converts every block-RAM port with an output register
  into one without it plus a fabric register (`bram_doreg_pass.tcl`), puts a hold register behind every block-RAM output
  (`bram_hold_pass.tcl`), checks the result and saves its input netlist as `hw_fi_wrapper_prehold.dcp`;
- the hook before `place_design`, `pre_place_gate_lut.tcl`: it puts the clock gate's merged enable LUT into `pb_soc`;
- the logic-location file (`.ll`) in `write_bitstream`.

The clock gate (`skraft_gating/`) stops the design clock while a bit is rewritten: a BSCANE2 on USER1, two synchronizer
flip-flops and a BUFGCE. It is stopped after programming until 1 is written to USER1 (by SK-RAFT, or by
`software/firmware/tools/gate_start.tcl`).

## Checks after a build

Run from `hardware/`. `<p>` is the project (`hw_fi`, ...).

| Check | Expected |
|---|---|
| timing at 100 MHz (`<p>_wrapper_timing_summary_routed.rpt`) | WNS and WHS at least 0, no failing endpoint |
| `<p>/<p>.runs/impl_1/runme.log` | `CASCADE-CHECK: ... 0 in a cascade`; FI: one `pre_place_gate_lut: added ... to pb_soc` line |
| region builds (`hw_floor`, `hw_fi`): `vivado -mode batch -nojournal -log audit.log -source scripts/audit_isolation.tcl -tclargs hw_fi/hw_fi.runs/impl_1/hw_fi_wrapper_postroute_physopt.dcp` | `AUDIT VERDICT: PASS`: no accelerator cell inside X0Y4, no SoC cell outside it |
| FI: `impl_1/bram_doreg_pass.rpt`, `impl_1/bram_hold_pass.rpt` | hold pass: `cells not changed: 0`, `errors: 0`, `ports skipped, DO_REG = 1: 0`; log line `CACHE-AUDIT ... mismatches 0` |
| FI: `vivado -mode batch -nolog -nojournal -source scripts/check_doreg_routed.tcl -tclargs hw_fi/hw_fi.runs/impl_1/hw_fi_wrapper_postroute_physopt.dcp hw_fi/hw_fi.runs/impl_1` | `DOREG-CHECK VERDICT: PASS`; writes `instrumentation_ffs.tsv` (the flip-flops the FI build adds) next to the `.ll` |
| FI: `report_cdc`, `methodology_drc_routed` | the only CDC-1 is the waived read-back bit of the gate; no TIMING-2 |
| against the previous build: `python -I scripts/build_report.py wdt=hw_wdt/hw_wdt.runs/impl_1 floor=hw_floor/hw_floor.runs/impl_1 --ref wdt --ip-params --netlist` | `FLOW IDENTICAL`, the same accelerator netlist, only the added parts differ |
| against the thesis | utilization, timing and power as in `data/builds/<build>/impl_1/` |

## Licences

The code of this folder is MIT ([LICENSE](../LICENSE)), except `hls/` (Solderpad Hardware License 0.51,
[hls/LICENSE](hls/LICENSE)), `skraft_gating/` and the three vendor files of `scripts/bram_hold/` (Apache License 2.0,
see `NOTICE.md` in each folder). `scripts/bram_hold/bram_doreg_pass.tcl` is this work's, under MIT.
