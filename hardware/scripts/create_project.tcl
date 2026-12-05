# create_project.tcl -- regenerates the Vivado 2025.2 project of one of the four builds of the thesis, ready for
# "Generate Bitstream".
#
#   cd hardware
#   vivado -mode batch -nojournal -log create_fi.log -source scripts/create_project.tcl -tclargs fi
#
# Builds (they differ only in the parts listed; the accelerator, config.xdc and the run settings are the same in all four):
#   baseline   SoC + accelerator                                                        -> hardware/hw_baseline/hw_baseline.xpr
#   wdt        + AXI Timebase watchdog                                                  -> hardware/hw_wdt/hw_wdt.xpr
#   region     + the SoC in its own clock region (pb_soc = X0Y4, exclusive)             -> hardware/hw_floor/hw_floor.xpr
#   fi         + SK-RAFT clock gate, block-RAM hold pass, logic-location file           -> hardware/hw_fi/hw_fi.xpr
#
# Options (after the build name):
#   -ip <dir>    folder of the accelerator IP (default: the HLS export, hls/hlsIntegration/mldsa/mldsa2/impl/ip)
#   -dir <dir>   create the project in <dir> instead of hardware/<project> (the folder must be empty or absent)
#   -boards <dir> the board repository that holds the TE0841 files (default: Vivado's board store)
#   -launch      also run synthesis, implementation and write_bitstream (8 jobs)
#
# The block designs (scripts/bd/*_bd.tcl) were exported with write_bd_tcl from the projects the thesis reports. The run
# settings come from scripts/setup_project.tcl and, for fi, scripts/setup_fi.tcl.

set scriptVersion 2026-12-05
if {[version -short] ne "2025.2"} { error "this script is for Vivado 2025.2 (running [version -short])" }

set builds {baseline hw_baseline wdt hw_wdt region hw_floor fi hw_fi}
set variant [lindex $argv 0]
if {![dict exists $builds $variant]} { error "usage: -tclargs baseline|wdt|region|fi \[-ip <dir>\] \[-dir <dir>\] \[-boards <dir>\] \[-launch\]" }
set launch [expr {"-launch" in $argv}]
proc option {name default} {
    set i [lsearch -exact $::argv $name]
    if {$i < 0} { return $default }
    if {$i + 1 >= [llength $::argv]} { error "$name needs a value" }
    return [file normalize [lindex $::argv [expr {$i + 1}]]]
}

set here [file dirname [file normalize [info script]]]
set root [file normalize [file join $here ..]]
set proj [dict get $builds $variant]
set projDir [option -dir [file join $root $proj]]
set ipDir [option -ip [file join $root hls hlsIntegration mldsa mldsa2 impl ip]]

proc say {m} { puts "CP [clock format [clock seconds] -format %H:%M:%S] $m"; flush stdout }

# ---- checks before anything is created -------------------------------------------------------------------------------------
if {[file exists $projDir] && [llength [glob -nocomplain -directory $projDir *]]} {
    error "$projDir is not empty; delete it or choose another folder with -dir"
}
if {![llength [glob -nocomplain -directory $ipDir -types f component.xml]] && \
    ![llength [glob -nocomplain -directory $ipDir */component.xml]]} {
    error "no accelerator IP in $ipDir: run the HLS step first (hardware/README.md, step 2) or give the folder with -ip"
}
# the TE0841 board files: Vivado's board store (Tools > Vivado Store > Boards) installs them under %APPDATA%\Xilinx on
# Windows and ~/.Xilinx on Linux; -boards <dir> names another board repository
set storeTail Vivado/2025.2/xhub/board_store/xilinx_board_store/XilinxBoardStore/Vivado/2025.2/boards
if {[info exists ::env(APPDATA)]} {
    set boardStore [file normalize "$::env(APPDATA)/Xilinx/$storeTail"]
} else {
    set boardStore [file normalize "~/.Xilinx/$storeTail"]
}
set boardStore [option -boards $boardStore]
if {[file isdirectory $boardStore]} { set_param board.repoPaths [list $boardStore] }
if {![llength [get_board_parts -quiet trenz.biz:te0841_40_1c:part0:2.0]]} {
    error "board part trenz.biz:te0841_40_1c:part0:2.0 not found: install the TE0841 board files from the Vivado Store\
        first, or give their board repository with -boards <dir>"
}

# ---- project ---------------------------------------------------------------------------------------------------------------
say "build $variant -> $projDir (script $scriptVersion)"
create_project $proj $projDir -part xcku040-sfva784-1-c
set_property board_part trenz.biz:te0841_40_1c:part0:2.0 [current_project]
set_property target_language VHDL [current_project]
set_property ip_repo_paths [list $ipDir] [current_project]
update_ip_catalog

# FI: the four VHDL files of the SK-RAFT clock gate, copied into the project (the block design references the module)
if {$variant eq "fi"} {
    import_files -fileset sources_1 -norecurse [lsort [glob [file join $root skraft_gating *.vhd]]]
    update_compile_order -fileset sources_1
}

# constraints: config.xdc in every build; the region and FI files for implementation only
set xdcDir [file join $projDir $proj.srcs constrs_1 new]
file mkdir $xdcDir
set xdcs [list [list [file join $root constraints config.xdc] config.xdc 1]]
switch $variant {
    region { lappend xdcs [list [file join $root constraints hw_floor_soc_floorplan.xdc] soc_floorplan.xdc 0] }
    fi {
        lappend xdcs [list [file join $root constraints hw_fi_soc_floorplan.xdc] soc_floorplan.xdc 0]
        lappend xdcs [list [file join $root constraints hw_fi_skraft_clock_gate.xdc] skraft_clock_gate.xdc 0]
        lappend xdcs [list [file join $root constraints hw_fi_skraft_bram_hold.xdc] skraft_bram_hold.xdc 0]
    }
}
foreach x $xdcs {
    lassign $x src name synth
    file copy [file normalize $src] [file join $xdcDir $name]
    add_files -fileset constrs_1 -norecurse [file join $xdcDir $name]
    if {!$synth} { set_property USED_IN_SYNTHESIS false [get_files $name] }
}
# the target constraints file (where the GUI writes new constraints): set in the region and FI projects of the thesis only
if {$variant in {region fi}} { set_property TARGET_CONSTRS_FILE [get_files config.xdc] [current_fileset -constrset] }

# block design, exported from the thesis project with write_bd_tcl; it creates, validates and saves the design <proj>
source [file join $here bd ${proj}_bd.tcl]
set bd [get_files $proj.bd]
if {$bd eq "" || ![llength [get_bd_cells -quiet]]} { error "the block design $proj.bd was not created (see the messages above)" }
set_property synth_checkpoint_mode Hierarchical $bd
add_files -norecurse [make_wrapper -files $bd -top]
set_property top ${proj}_wrapper [current_fileset]
update_compile_order -fileset sources_1
generate_target all $bd
create_ip_run $bd

# run settings of every build, then the FI hooks (in this order: setting the strategy resets the step hooks)
source [file join $here setup_project.tcl]
if {$variant eq "fi"} { source [file join $here setup_fi.tcl] }

if {$launch} {
    launch_runs impl_1 -to_step write_bitstream -jobs 8
    wait_on_run impl_1
    say "impl_1: [get_property STATUS [get_runs impl_1]]"
}
close_project
say "CP-OK $variant: open [file join $projDir $proj.xpr] and click Generate Bitstream"
