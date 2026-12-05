# Data

The data behind the results of the thesis: the two fault-injection campaigns, the qualification runs of the rig that
they required, and the reports of the four hardware builds. Everything here was written by the tools that made it
(the host `fi.py`, Vivado, Vitis HLS). Only the folder and file names were changed, and absolute paths and machine
names were replaced by placeholders (below).

Common to the campaigns and qualification runs: SK-RAFT server 1.0.11, the FI build of `hardware/` (design id
`493f6d798d7a98c3`), firmware `fw3 Nov 15 2026 09:52:38`, input pool `software/host/pools/pool_42_64x64.json`, seed 42.

## Folders

| Folder | What | Host | Original name |
|---|---|---|---|
| `campaign_idle/` | the idle campaign: the fault is in place before the next burst of operations starts | 3.5.1 | `2026-12-02_2307_idle_all` |
| `campaign_during/` | the during campaign: the clock is stopped at a random moment inside a running burst and the fault injected there | 3.5.3 | `2026-12-03_0854_during_all` |
| `qualification/` | the qualification of the rig, both runs with one table of their results ([qualification/README.md](qualification/README.md)): `all_tests/` (every test, Q0-Q17, before the idle campaign) and `in_burst_tests/` (the in-burst tests again, before the during campaign) | 3.5.1, 3.5.3 | `qualification/2026-12-02_2220_493f6d79`, `qualification/2026-12-03_0840_493f6d79` |
| `builds/` | reports of the HLS run and the four Vivado builds | | |

The original names still appear inside the files (paths, the `stem` of the manifests, log lines). The host's read-only
commands work on these folders under their new names, from `software/host`: `fi.py status ../../data/campaign_idle` and
`python -m mldsafi.paired ../../data/campaign_idle ../../data/campaign_during`. `fi.py report` works too, but it rewrites
`<name>_summary.md` and adds a line to an `index.csv` next to the folder: run it on a copy.

Placeholders: `<thesis>` stands for the folder the runs and builds were made in (its `mldsa_mbv/` was the project
folder, its `results/` the results folder), `<work>` for a scratch folder next to it, `<appdata>` for the user's
application-data folder, `<host>` for the workstation and `<adapter>` for the serial number of the JTAG adapter.

## A campaign folder

| File | What |
|---|---|
| `<name>_campaign.toml` | the campaign file as given |
| `<name>_manifest.json` | the frozen configuration and what the run used: design, firmware, server, pool, populations, sample sizes, audits |
| `<name>_plan.csv` | the drawn targets, one row per target (`id, cls, far, word, bit, site, info, timing, pair, observe, pos`) |
| `<name>_results.csv` | one row per attempt (columns below) |
| `<name>_state.json` | progress, programming count, audits |
| `<name>_summary.md` | outcomes and vulnerability factor (VF) per class with Wilson intervals, observer table, recovery depth, times |
| `events.log`, `session.log` | the run's log |

Classes (`cls`): `ess` essential configuration bits, `ff` flip-flops, `lutram` LUT-RAM contents, `bram` block-RAM
contents, each inside the injection region of the accelerator.

Outcomes (`outcome`):

| Outcome | Meaning |
|---|---|
| MASKED | main burst and post-check clean |
| SDC | a wrong output in the main burst (`kinds`: wrong signature, false reject, false accept, ...) |
| DUE_HANG | the firmware reported an operation that never finished |
| DUE_CRASH | no report: the watchdog reset the processor |
| LATENT | main burst clean, post-check not |
| INFRA | the injection itself failed; left out and retried with another target |

Columns of `results.csv`: `id, cls, far, word, bit, site, info, attempt, timing, outcome, pattern, kinds, notes, n_ops,
n_fail, first_fail, last_fail, flags, obs, obs_before, obs_after, obs_n_other, obs_other, restored, restore_other,
persisted, repair, recovery, boot, sig_verifies, d_ms, burst_ms, t_gate_ms, t_inject_ms, t_obs_ms, t_main_ms,
t_total_ms, temp_c, error, ts, campaign, pair, inputs, pre, t_pre_ms, injection, late, burst_pred_ms`. A row whose
`late` column is set is a during stop that came after the burst had ended (`during-late`); the host replaced it with
another target.

The rates of the thesis use the last attempt per target, without INFRA rows, without multi-bit configuration faults
(`obs` = `SEEN+OTHER` outside the `ff` class: 34 per campaign, the same bits in both) and without `during-late` rows
(`analysis_scripts/`).

## Builds

| Folder | Build | Thesis tables |
|---|---|---|
| `builds/hls/` | the accelerator: Vitis HLS reports of the modified accelerator (`current/`) and of the unmodified upstream one (`unmodified/`), `blocks.txt` (the per-block comparison of the two), `ip_archives.sha256` (SHA-256 of both IP archives), `stream_map.tsv` (below) | `tab:resource-utilization`, `tab:resource-blocks` |
| `builds/baseline/` | Baseline (`hw_baseline`) | Baseline column of `tab:soc-utilization`, `tab:soc-power` |
| `builds/wdt/` | WDT (`hw_wdt`) | WDT column of `tab:soc-utilization`, `tab:soc-power`; Watchdog column of `tab:build-cost` |
| `builds/wdt_region/` | WDT + region (`hw_floor`) | WDT + region column of `tab:soc-utilization`, `tab:soc-power`; Region column of `tab:build-cost` |
| `builds/fi/` | FI (`hw_fi`), the build the campaigns ran on | FI column of `tab:soc-utilization`, `tab:soc-power`; Gate and hold pass column of `tab:build-cost` |

Each Vivado build folder holds the reports and run scripts of its implementation run (`impl_1/`), its synthesis run
(`synth_1/`) and the accelerator's own synthesis run (`accelerator_synth_1/`), the hardware description (`.hwh`),
`build_report.txt` (the output of `hardware/scripts/build_report.py`) and `deliverables.sha256`, the SHA-256 of the
large files that are not copied (bitstream, checkpoints, `.ll`, `.ebd`). `builds/fi/impl_1/` adds the reports of the
block-RAM passes (`bram_doreg_pass.rpt`, `bram_hold_pass.rpt`), `instrumentation_ffs.tsv` (the flip-flops the FI build
adds, which the `ff` class leaves out) and `fw_manifest.json` (what went into the bitstream with the firmware).

`builds/hls/stream_map.tsv` lists the FIFO channels of the two dataflow regions of the accelerator with their producer
and consumer processes, as `analysis_scripts/fault_localization.py` reads them from the RTL of the HLS run. The RTL itself is not
included; with the HLS output present (`hardware/README.md`, step 2) the script reads it from there.

## Licence

CC BY 4.0 ([LICENSE-CC-BY-4.0.md](../LICENSE-CC-BY-4.0.md)), with the exceptions listed there.
