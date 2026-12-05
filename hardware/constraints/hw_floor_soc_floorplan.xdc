# =============================================================================
# soc_floorplan.xdc for the WDT + region build (project hw_floor, block design hw_floor, instance hw_floor_i)
# Source: hardware/constraints/hw_floor_soc_floorplan.xdc; in the project it is
# hw_floor.srcs/constrs_1/new/soc_floorplan.xdc. Steps: hardware/README.md; the reasons for the region: thesis Ch4.
#
# USE  Implementation only: USED_IN_SYNTHESIS false (an implementation-only file does not invalidate synth_1).
#      Vivado reads it; SK-RAFT does not (its region file belongs to the FI build only).
#
# PURPOSE
#   Put the whole SoC (processor, local memory, the seven mailboxes, interconnect, UART, interrupt controller,
#   watchdog, reset block) into ONE exclusive clock region. EXCLUDE_PLACEMENT keeps every cell that is not
#   assigned here (the accelerator) out of it, so the other 19 clock regions hold the accelerator.
#   Boundaries are whole clock regions: a configuration frame is one clock region high, so no frame is shared.
#
# REGION  (xcku040: clock regions X0..X3 x Y0..Y4): the top-left corner, X0Y4 only
#
#          X0    X1    X2    X3
#     Y4  [SoC]  .     .     .        X0Y4: 11,520 LUT, 23,040 FF, 36 block-RAM tiles, 96 DSP
#     Y3   .     .     .     .
#     Y2   .     .     .     .
#     Y1   .     .     .     .        clk_wiz_0 (MMCM, BUFGCEs) and the 200 MHz clock pins in X0Y1, UART pins in X2Y1
#     Y0   .     .     .     .
#
#   Measured on the routed WDT design (2026-11-14, in-memory pblocks):
#   the SoC needs 4,324 LUT, 3,419 FF, 23 block-RAM tiles (local memory 16, mailboxes 7) and 4 DSP: in X0Y4 that is
#   38 % of the LUTs and 64 % of the block-RAM tiles; the accelerator keeps 19 regions at about 76 % LUT fill (74 % with
#   free placement). Columns X2 and X3 have only 24 block-RAM tiles per region (96 % full); the three-region L of the
#   2024.2 builds (X0Y3, X0Y4, X1Y4) would leave the accelerator 17 regions at about 85 %.
#
# NOT ASSIGNED ON PURPOSE
#   hw_floor_i/mldsa_accelerator_2_0     the device under test
#   hw_floor_i/clk_wiz_0                 its MMCM and clock buffers stay at the clock input (X0Y1); only its 8
#                                        safe-startup flip-flops (seq_reg1_reg*, the enable of its output BUFGCE) are
#                                        assigned, at the end of this file, as in the 2024.2 region and FI builds
#   hw_floor_i/microblaze_riscv_0_xlconcat, ilconstant_0, ilconstant_1
#                                        inline HDL: wires and constants, no cells to place
#
# MAINTENANCE  Any new SoC block must be added to the list, or it lands in the injected region.
#              The FI build (design hw_fi) needs its own copy with hw_fi_i/ and the clock-gate lines.
# =============================================================================

create_pblock pb_soc
resize_pblock [get_pblocks pb_soc] -add {CLOCKREGION_X0Y4:CLOCKREGION_X0Y4}

# 14 hierarchical cells (every top-level cell of the block design except the accelerator, the clocking wizard and
# the three inline-HDL cells). No -quiet: a name that does not match shows up as a warning in the log.
add_cells_to_pblock [get_pblocks pb_soc] [get_cells [list \
    hw_floor_i/axi_timebase_wdt_0 \
    hw_floor_i/axi_uart16550_0 \
    hw_floor_i/mbox_ctx \
    hw_floor_i/mbox_m \
    hw_floor_i/mbox_out \
    hw_floor_i/mbox_pk \
    hw_floor_i/mbox_rnd \
    hw_floor_i/mbox_sig \
    hw_floor_i/mbox_sk \
    hw_floor_i/microblaze_riscv_0 \
    hw_floor_i/microblaze_riscv_0_axi_intc \
    hw_floor_i/microblaze_riscv_0_axi_periph \
    hw_floor_i/microblaze_riscv_0_local_memory \
    hw_floor_i/rst_clk_wiz_0_100M \
]]

# Clocking wizard startup flip-flops (the enable of its output BUFGCE), as in the 2024.2 region and FI builds,
# so that the clock-enable chain lies outside the injected region.
add_cells_to_pblock [get_pblocks pb_soc] [get_cells hw_floor_i/clk_wiz_0/inst/seq_reg1_reg*]

# A hard region (2025.2 would switch IS_SOFT off itself for EXCLUDE_PLACEMENT, with a warning), and keep every cell that is
# not assigned to this pblock out of it.
set_property IS_SOFT FALSE [get_pblocks pb_soc]
set_property EXCLUDE_PLACEMENT 1 [get_pblocks pb_soc]
