# =============================================================================
# soc_floorplan.xdc for the FI build (project hw_fi, block design hw_fi, instance hw_fi_i)
# Source: hardware/constraints/hw_fi_soc_floorplan.xdc; in the project: hw_fi.srcs/constrs_1/new/soc_floorplan.xdc.
# Steps: hardware/README.md. The same region and cells as hw_floor (constraints/hw_floor_soc_floorplan.xdc, reasons in thesis Ch4),
# plus the logic of the clock gate.
#
# USE  Implementation only (USED_IN_SYNTHESIS false). Vivado reads it; SK-RAFT reads skraft_fi_pblock.xdc instead.
#
# REGION  clock region X0Y4 only (11,520 LUT, 23,040 FF, 36 block-RAM tiles, 96 DSP); the other 19 clock regions are the
#         injection target. Boundaries are whole clock regions, so no configuration frame is shared.
#
# ASSIGNED   the 14 SoC cells; the clocking wizard's 8 safe-startup flip-flops; the clock gate's logic by leaf cell (its two
#            synchroniser flip-flops and the logic of the USER1 register). The BRAM hold pass (hook before opt_design) creates
#            its cells next to each block RAM, so the hold cells of the SoC's block RAMs are inside these hierarchies too.
#            The LUT that opt_design creates for the gate after this file is read (xlnx_opt_CEAND) is added by the hook
#            pre_place_gate_lut.tcl. audit_isolation.tcl checks all of it.
# NOT ASSIGNED  the accelerator; the clocking wizard's MMCM and clock buffers (at the clock input, X0Y1); the gate's BSCANE2
#            (fixed configuration site, X3Y1) and its BUFG/BUFGCE (a clock buffer pinned into the region can break the
#            dedicated BUFGCE-to-BUFGCE route from the clocking wizard); the inline-HDL cells (no cells to place).
#            These few cells lie in the injected region: a fault there is a failure of the apparatus.
# NOTE  An XDC file cannot use `if`, so the gate lines have no guard: this file is for the FI design only.
# =============================================================================

create_pblock pb_soc
resize_pblock [get_pblocks pb_soc] -add {CLOCKREGION_X0Y4:CLOCKREGION_X0Y4}

# 14 hierarchical cells. No -quiet: a name that does not match shows up as a warning in the log.
add_cells_to_pblock [get_pblocks pb_soc] [get_cells [list \
    hw_fi_i/axi_timebase_wdt_0 \
    hw_fi_i/axi_uart16550_0 \
    hw_fi_i/mbox_ctx \
    hw_fi_i/mbox_m \
    hw_fi_i/mbox_out \
    hw_fi_i/mbox_pk \
    hw_fi_i/mbox_rnd \
    hw_fi_i/mbox_sig \
    hw_fi_i/mbox_sk \
    hw_fi_i/microblaze_riscv_0 \
    hw_fi_i/microblaze_riscv_0_axi_intc \
    hw_fi_i/microblaze_riscv_0_axi_periph \
    hw_fi_i/microblaze_riscv_0_local_memory \
    hw_fi_i/rst_clk_wiz_0_100M \
]]

# Clock gate logic: leaf cells only, without the BSCANE2, the clock buffers and the constants.
add_cells_to_pblock [get_pblocks pb_soc] [get_cells -hierarchical -filter { \
    PRIMITIVE_LEVEL == LEAF && NAME =~ hw_fi_i/skraft_clk_gate_0/* && \
    REF_NAME != BSCANE2 && REF_NAME !~ BUFG* && \
    REF_NAME != GND && REF_NAME != VCC }]

# Clocking wizard startup flip-flops (the enable of its output BUFGCE; after opt_design one input of the AND in front of the
# gate's BUFGCE), so that the whole clock-enable chain lies outside the injected region.
add_cells_to_pblock [get_pblocks pb_soc] [get_cells hw_fi_i/clk_wiz_0/inst/seq_reg1_reg*]

# A hard region that nothing else may enter.
set_property IS_SOFT FALSE [get_pblocks pb_soc]
set_property EXCLUDE_PLACEMENT 1 [get_pblocks pb_soc]
