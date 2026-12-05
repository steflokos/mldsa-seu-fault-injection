# check_bram_cascades.tcl -- implementation hook of the four builds (impl_1, STEPS.INIT_DESIGN.TCL.POST; set by setup_project.tcl).
#
# Runs automatically at the start of every implementation, right after the netlist is linked, and stops the run if any block RAM
# sits in a cascade (CASCADE_ORDER other than NONE). The accelerator must be synthesised with -max_bram_cascade_height 1 (its own
# synthesis run, hw_<build>_mldsa_accelerator_2_0_0_synth_1): SK-RAFT's BRAM hold pass cannot protect cascaded block RAMs (vendor
# README: "Reported, not changed"), and the four builds must have the same accelerator. That run setting survives regenerating the
# block design but is lost if the accelerator's run is deleted (for example when the accelerator cell is removed and added again);
# this check makes such a loss visible before an hour of implementation, instead of after.
# Read-only: it changes nothing in the design.

set _n 0
set _bad {}
foreach _c [get_cells -quiet -hierarchical -filter {PRIMITIVE_GROUP == BLOCKRAM}] {
    incr _n
    foreach _p {CASCADE_ORDER CASCADE_ORDER_A CASCADE_ORDER_B} {
        set _v [get_property -quiet $_p $_c]
        if {$_v ne "" && $_v ne "NONE"} { lappend _bad "$_c ($_p = $_v)"; break }
    }
}
puts "CASCADE-CHECK: $_n block RAMs, [llength $_bad] in a cascade"
if {[llength $_bad]} {
    foreach _b [lrange $_bad 0 9] { puts "CASCADE-CHECK:   $_b" }
    error "CASCADE-CHECK: [llength $_bad] block RAM(s) in a cascade. The accelerator was synthesised without -max_bram_cascade_height 1.\
 In the Tcl console: source hardware/scripts/setup_project.tcl, then reset the accelerator's synthesis run and build again."
}
unset -nocomplain _n _bad _c _p _v _b
