# =============================================================================
# skraft_clock_gate.xdc for the FI build (project hw_fi): timing constraints of hw_fi_i/skraft_clk_gate_0
# Source: hardware/constraints/hw_fi_skraft_clock_gate.xdc; in the project: hw_fi.srcs/constrs_1/new/skraft_clock_gate.xdc.
#
# USE  Implementation only (USED_IN_SYNTHESIS false): the clock wizard's output clock is created by the IP's own constraints when the
#      design is linked, so it does not exist during top-level synthesis.
#
# WHAT The gate has its own BSCANE2 on USER1 (the design has no other BSCAN user). The vendor's bscan_interface puts TCK on a BUFG
#      (tck_BUFG_inst); the USER1 register runs on it, and the enable bit is re-registered on the design clock by two ASYNC_REG
#      flip-flops. As in the SK-RAFT reference (auxiliary_components/bscan/README.md, "XDC: the TCK clock"): a clock at the 15 MHz
#      TCK of the cable (66.667 ns), asynchronous to the design clock. Unlike the reference, the clock is declared on the TCK pin of
#      the BSCANE2 (a valid primary clock source; it propagates through tck_BUFG_inst unchanged): the vendor's form on the BUFG
#      output gave the critical methodology warning TIMING-2. Same name, period and clock group.
#
# NAMES  clk_out1_hw_fi_clk_wiz_0_0 is the clock of clk_wiz_0's clk_out1 in design hw_fi (in hw_baseline it is
#        clk_out1_hw_baseline_clk_wiz_0_0). It covers the ungated net (the two synchroniser flip-flops and the BUFGCE input) and the
#        gated net, because a BUFGCE creates no new clock.
# =============================================================================

create_clock -name skraft_bscan_tck -period 66.667 -waveform {0.000 33.333} \
    [get_pins hw_fi_i/skraft_clk_gate_0/U0/u_bscan/bscan_primitive_uX/BSCANE2_inst/TCK]

set_clock_groups -asynchronous \
    -group [get_clocks skraft_bscan_tck] \
    -group [get_clocks -include_generated_clocks clk_out1_hw_fi_clk_wiz_0_0]

# CDC review (report_cdc), as in the 2024.2 FI build:
#   TCK -> clk_out1  enable bit    CDC-3 Info: two ASYNC_REG flip-flops, nothing in front of the first. No waiver needed.
#   clk_out1 -> TCK  read-back bit CDC-1 Critical "1-bit unknown CDC circuitry": clk_en_sync_reg -> data_user_reg_data_out_reg[0],
#                    the vendor register's parallel load of the enable (clk_en_rb(0) <= clk_en_sync, as in the vendor README; the
#                    vendor code has no synchroniser there and is used unmodified). Waived: the bit is quasi-static (it changes only
#                    as the result of the host's own write and is read milliseconds later), the host polls the read-back until it is
#                    stable, and a metastable capture can only return the old or the new value.
# (the names are braced: an unbraced [0] would be parsed by Tcl as a command)
create_waiver -type CDC -id CDC-1 \
    -from [get_pins {hw_fi_i/skraft_clk_gate_0/U0/clk_en_sync_reg/C}] \
    -to   [get_pins {hw_fi_i/skraft_clk_gate_0/U0/u_bscan/bscan_interface_read_write_uX/data_user_reg_data_out_reg[0]/D}] \
    -description {quasi-static enable read back over JTAG; the host polls until stable (see skraft_clock_gate.xdc)}
