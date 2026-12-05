# setup_fi.tcl -- the run settings that only the FI build (project hw_fi) has, on top of setup_project.tcl. Launches nothing. Safe to run
# again. Every result is printed on a "SETUP-FI:" line; a missing piece stops it with an error.
#
#   Project hw open, Tcl console, AFTER setup_project.tcl (setting the strategy there resets the step hooks):
#     source <repository>/hardware/scripts/setup_fi.tcl   (scripts/create_project.tcl -tclargs fi does this)
#
# What it sets (impl_1):
#  1. Hook before opt_design: the SK-RAFT BRAM hold pass on every block RAM of the design (accelerator and SoC).
#     bram_hold/bram_hold_hook.tcl + bram_hold_pass.tcl: our copy of the vendor's pass (client 1.0.1, Apache-2.0; the original is
#     next to it as bram_hold_pass_vendor_1.0.1.tcl, NOTICE.md lists the changes) with remembered driver lookups and batched edits;
#     on an FI netlist its dump and report were byte-identical to the vendor's, 20 times faster. The hook first saves the netlist it starts from (hw_fi_wrapper_prehold.dcp)
#     for the same comparison on this design. Report: bram_hold_pass.rpt in the impl_1 folder.
#  2. Hook before place_design: pre_place_gate_lut.tcl (opt_design merges the clock wizard's BUFGCE with the gate's and creates
#     the AND of the two enables as a new LUT after the XDC was read; the hook puts that cell into pb_soc).
# What it checks: the project is hw; the logic-location file is on and the cascade check runs after link (setup_project.tcl); the
# four VHDL files of the gate are sources; the constraint set is exactly config.xdc (synthesis and implementation) plus
# soc_floorplan.xdc, skraft_clock_gate.xdc and skraft_bram_hold.xdc (implementation only), and skraft_fi_pblock.xdc is NOT in it.

namespace eval ::setupfi {
    variable here [file dirname [file normalize [info script]]]
    proc say {m} { puts "SETUP-FI: $m" }
    proc tail {path} { return [lindex [split $path /] end] }
}
set ::setupfi::p [get_property NAME [current_project]]
if {$::setupfi::p ne "hw_fi"} { error "SETUP-FI: this script is for the FI project hw_fi; the open project is $::setupfi::p" }
set ::setupfi::impl [get_runs impl_1]
if {![string match Area_ExploreWithRemap* [get_property strategy $::setupfi::impl]]} {
    error "SETUP-FI: run setup_project.tcl first (impl_1 strategy is [get_property strategy $::setupfi::impl])"
}
if {![get_property STEPS.WRITE_BITSTREAM.ARGS.LOGIC_LOCATION_FILE $::setupfi::impl]} {
    error "SETUP-FI: the logic-location file is off; run setup_project.tcl first"
}
if {[string first check_bram_cascades.tcl [get_property STEPS.INIT_DESIGN.TCL.POST $::setupfi::impl]] < 0} {
    error "SETUP-FI: the cascade check after link is not set; run setup_project.tcl first"
}

# top: the wrapper, not the gate module (the gate's VHDL is added before the block design, and Vivado then keeps it as the top)
set ::setupfi::top [get_property TOP [get_filesets sources_1]]
if {$::setupfi::top ne "hw_fi_wrapper"} {
    error "SETUP-FI: the top is '$::setupfi::top', not hw_fi_wrapper. Run: set_property top hw_fi_wrapper \[current_fileset\]; update_compile_order -fileset sources_1"
}
::setupfi::say "top: $::setupfi::top"

# gate sources
foreach f {bscan_interface.vhd bscan_primitive_wrapper.vhd bscan_user_register_io.vhd skraft_clk_gate.vhd} {
    if {[llength [get_files -quiet -of_objects [get_filesets sources_1] *$f]] != 1} { error "SETUP-FI: $f is not a source of the project (add hardware/skraft_gating/*.vhd)" }
}

# constraint set
array set ::setupfi::want {config.xdc {1 1} soc_floorplan.xdc {0 1} skraft_clock_gate.xdc {0 1} skraft_bram_hold.xdc {0 1}}
set ::setupfi::seen {}
foreach f [get_files -of_objects [get_filesets constrs_1]] {
    set n [::setupfi::tail [get_property NAME $f]]
    lappend ::setupfi::seen $n
    if {$n eq "skraft_fi_pblock.xdc"} { error "SETUP-FI: skraft_fi_pblock.xdc is in the Vivado project; it is for SK-RAFT only, remove it" }
    if {![info exists ::setupfi::want($n)]} { error "SETUP-FI: unexpected constraint file $n" }
    set used [list [get_property USED_IN_SYNTHESIS $f] [get_property USED_IN_IMPLEMENTATION $f]]
    if {$used ne $::setupfi::want($n)} { error "SETUP-FI: $n is used in synthesis/implementation = $used, expected $::setupfi::want($n)" }
    ::setupfi::say "constraint $n: synthesis [lindex $used 0], implementation [lindex $used 1]"
}
foreach n [array names ::setupfi::want] {
    if {[lsearch -exact $::setupfi::seen $n] < 0} { error "SETUP-FI: constraint file $n is missing" }
}

# hooks
set_property STEPS.OPT_DESIGN.TCL.PRE [file join $::setupfi::here bram_hold bram_hold_hook.tcl] $::setupfi::impl
set_property STEPS.PLACE_DESIGN.TCL.PRE [file join $::setupfi::here pre_place_gate_lut.tcl] $::setupfi::impl

set ::setupfi::r $::setupfi::impl
::setupfi::say "impl_1: strategy {[get_property strategy $::setupfi::r]}, logic-location file [get_property STEPS.WRITE_BITSTREAM.ARGS.LOGIC_LOCATION_FILE $::setupfi::r]"
::setupfi::say "impl_1 hook after link:        [get_property STEPS.INIT_DESIGN.TCL.POST $::setupfi::r]"
::setupfi::say "impl_1 hook before opt_design: [get_property STEPS.OPT_DESIGN.TCL.PRE $::setupfi::r]"
::setupfi::say "impl_1 hook before place:      [get_property STEPS.PLACE_DESIGN.TCL.PRE $::setupfi::r]"
::setupfi::say "done, nothing launched"
