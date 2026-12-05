# pre_place_gate_lut.tcl  --  Vivado pre-place hook for the fault-injection (FI) build
#
# WHY
#   soc_floorplan.xdc puts the clock gate's logic into the SoC region (pb_soc), but an XDC is read before
#   opt_design. opt_design's BUFG optimisation merges the clocking wizard's BUFGCE with the gate's BUFGCE and inserts
#   the AND of the two enables as a new LUT2, hw_fi_i/skraft_clk_gate_0/U0/xlnx_opt_CEAND. That cell does not exist when the
#   XDC is read, so it stays outside the region (in the injectable area, next to the buffers in clock region X0Y1).
#
# WHAT
#   Runs after opt_design and before place_design, finds every optimiser-created cell inside the gate
#   (name contains xlnx_opt_) and adds it to pb_soc. It changes no logic.
#
# USE (Tcl console of the project, or the batch script that creates the run)
#   set_property STEPS.PLACE_DESIGN.TCL.PRE \
#       <repository>/hardware/scripts/pre_place_gate_lut.tcl [get_runs impl_1]
#
# CHECK  the run log (hw_fi_wrapper.vdi) must contain one "pre_place_gate_lut:" line; afterwards audit_isolation.tcl must
#        report all gate logic cells inside the region.

set pb [get_pblocks -quiet pb_soc]
if {[llength $pb] == 0} {
    puts "pre_place_gate_lut: ERROR no pblock pb_soc in this design (is soc_floorplan.xdc part of the run?)"
    return
}
set cells [get_cells -quiet -hierarchical -filter {PRIMITIVE_LEVEL == LEAF && NAME =~ hw_fi_i/skraft_clk_gate_0/* && NAME =~ *xlnx_opt_*}]
if {[llength $cells] == 0} {
    puts "pre_place_gate_lut: no optimiser-created gate cell found, nothing to do"
} else {
    add_cells_to_pblock $pb $cells
    puts "pre_place_gate_lut: added [llength $cells] optimiser-created gate cell(s) to pb_soc: $cells"
}
