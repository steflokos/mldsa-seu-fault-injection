# setup_project.tcl -- the run settings of the four builds (hw_baseline, hw_wdt, hw_floor, hw_fi), applied to the open Vivado 2025.2
# project. Launches nothing. Safe to run again (it sets values; a second run changes nothing). Every result is printed on a "SETUP:" line.
#
#   Open project, Tcl console:  source <repository>/hardware/scripts/setup_project.tcl
#   Generated projects:         scripts/create_project.tcl sources it by itself.
#
# The IP runs must exist first (they do once the block design's output products are generated, or after
#   generate_target all [get_files <project>.bd]; create_ip_run [get_files <project>.bd]).
# What it sets, and why: hardware/README.md, "Run settings". The project and its block design carry the same name.
#  1. Accelerator's synthesis run: max_bram_cascade_height = 1 (named run option; removed from More Options if it was put there).
#  2. synth_1: no automatic incremental synthesis.
#  3. impl_1: strategy Area_ExploreWithRemap (opt_design -directive ExploreWithRemap) with two custom changes: phys_opt_design on (the
#     strategy turns it off) and post-route phys_opt_design on; place and route at default; logic-location file (.ll) only in the FI
#     project (hw_fi); hook check_bram_cascades.tcl after link. Vivado shows the strategy as "Area_ExploreWithRemap*" (modified).

namespace eval ::setup {
    variable here [file dirname [file normalize [info script]]]
    proc say {m} { puts "SETUP: $m" }
}
::setup::say "project [get_property NAME [current_project]] ([get_property DIRECTORY [current_project]])"

# 1. Accelerator: no block-RAM cascades (BRAM hold pass; identical accelerator in the four builds)
set ::setup::acc [get_runs -quiet -filter {IS_SYNTHESIS && NAME =~ "*mldsa_accelerator_2_0*synth*"}]
if {[llength $::setup::acc] != 1} {
    error "SETUP: the accelerator's synthesis run does not exist yet ('$::setup::acc'). Create the IP runs first:\
 generate_target all \[get_files [get_property NAME [current_project]].bd\]; create_ip_run \[get_files [get_property NAME [current_project]].bd\]"
}
set ::setup::more [get_property {STEPS.SYNTH_DESIGN.ARGS.MORE OPTIONS} $::setup::acc]
regsub -all -- {-max_bram_cascade_height\s+\S+} $::setup::more {} ::setup::more
set_property -name {STEPS.SYNTH_DESIGN.ARGS.MORE OPTIONS} -value [string trim $::setup::more] -objects $::setup::acc
set_property STEPS.SYNTH_DESIGN.ARGS.MAX_BRAM_CASCADE_HEIGHT 1 $::setup::acc

# 2. Top-level synthesis
set_property AUTO_INCREMENTAL_CHECKPOINT 0 [get_runs synth_1]

# 3. Implementation (setting the strategy first resets the steps; the changes follow it)
set ::setup::impl [get_runs impl_1]
set_property strategy Area_ExploreWithRemap $::setup::impl
set_property STEPS.OPT_DESIGN.ARGS.DIRECTIVE ExploreWithRemap $::setup::impl
set_property STEPS.PHYS_OPT_DESIGN.IS_ENABLED true $::setup::impl
set_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED true $::setup::impl
set_property STEPS.WRITE_BITSTREAM.ARGS.LOGIC_LOCATION_FILE [expr {[get_property NAME [current_project]] eq "hw_fi"}] $::setup::impl
set_property STEPS.INIT_DESIGN.TCL.POST [file join $::setup::here check_bram_cascades.tcl] $::setup::impl
# (FI only: the BRAM hold pass and the clock-gate place hook are set by setup_fi.tcl, which must run after this script)

# Report
set ::setup::r $::setup::acc
::setup::say "$::setup::r: max_bram_cascade_height [get_property STEPS.SYNTH_DESIGN.ARGS.MAX_BRAM_CASCADE_HEIGHT $::setup::r],\
 more options {[get_property {STEPS.SYNTH_DESIGN.ARGS.MORE OPTIONS} $::setup::r]}"
::setup::say "synth_1: strategy {[get_property strategy [get_runs synth_1]]}, automatic incremental [get_property AUTO_INCREMENTAL_CHECKPOINT [get_runs synth_1]]"
set ::setup::r $::setup::impl
::setup::say "impl_1: strategy {[get_property strategy $::setup::r]}, opt [get_property STEPS.OPT_DESIGN.ARGS.DIRECTIVE $::setup::r],\
 place [get_property STEPS.PLACE_DESIGN.ARGS.DIRECTIVE $::setup::r], phys_opt [get_property STEPS.PHYS_OPT_DESIGN.IS_ENABLED $::setup::r],\
 route [get_property STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE $::setup::r],\
 post-route phys_opt [get_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.IS_ENABLED $::setup::r]/[get_property STEPS.POST_ROUTE_PHYS_OPT_DESIGN.ARGS.DIRECTIVE $::setup::r],\
 logic-location file [get_property STEPS.WRITE_BITSTREAM.ARGS.LOGIC_LOCATION_FILE $::setup::r]"
::setup::say "impl_1 hook after link: [get_property STEPS.INIT_DESIGN.TCL.POST $::setup::r]"
::setup::say "done, nothing launched. Next: Generate Bitstream, or  launch_runs impl_1 -to_step write_bitstream -jobs 8"
