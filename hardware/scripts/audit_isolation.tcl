# audit_isolation.tcl -- read-only check of the SoC region (pb_soc) for the WDT + region build (hw_floor) and the FI build (hw_fi)
#
# The groups and the verdict of the thesis's "Placement audit" table, for the cell names of design v2 and any block-design name (the instance <name>_i is found in the checkpoint).
#
# 1. Before a build (pre-flight), in the GUI: after synthesis, in the Tcl console (with no design open the script opens synth_1
#    itself, as Open Synthesized Design does: it links the IP netlists and reads the implementation constraints, soc_floorplan.xdc
#    included):
#      source <repository>/hardware/scripts/audit_isolation.tcl
#    Checks that every SoC cell is assigned to pb_soc and no accelerator cell is, and prints what the SoC needs against what the
#    region offers (report_utilization -pblocks). (A synth_1 .dcp opened on its own is not enough: it keeps the IP as black boxes.)
# 2. After a build, in batch on the ROUTED checkpoint (its constraints are inside):
#      vivado -mode batch -nojournal -log audit.log -source audit_isolation.tcl -tclargs hw_floor/hw_floor.runs/impl_1/hw_floor_wrapper_routed.dcp
#    or sourced in the GUI with the implemented design open. Adds the placement of every leaf cell against the clock regions.
# Read-only: nothing is saved. Sourced in the GUI it uses the open design and does not exit.
#
# Groups (the region is the clock regions of pb_soc):
#   ACCEL  everything under <top>/mldsa_accelerator_2_0                 must have 0 cells inside the region
#   SOC    the 14 SoC cells listed in the floorplan file                 must have 0 cells outside the region
#   CLKEN  the clocking wizard's 8 startup flip-flops (seq_reg1_reg*)    expected inside (information)
#   GATE   the clock gate's logic (FI build only; no BSCANE2/BUFG*/GND/VCC)  if present, all inside
#   OTHER  the rest of the clocking wizard, inline HDL, anything outside <top>   expected outside (the residue)

# print whole lists; in the GUI the old value is put back at the end (Vivado copies session parameters into runs launched later)
set ::auditOldLimit [get_param tcl.collectionResultDisplayLimit]
set_param tcl.collectionResultDisplayLimit 0
set ::auditBatch [expr {[info exists argc] && $argc >= 1 && [string match -nocase *.dcp [lindex $argv 0]]}]
proc finish {code} {
    if {$::auditBatch} { exit $code }
    set_param tcl.collectionResultDisplayLimit $::auditOldLimit
    return -level 2 $code
}
if {$::auditBatch} {
    open_checkpoint [lindex $argv 0]
    # optional: a floorplan file to read in memory (a test on a checkpoint built without it)
    if {$argc >= 2} { read_xdc [lindex $argv 1] }
} else {
    # sourced in the GUI (or a project script): use the open design; with none open, open the project's finished synth_1
    # (2025.2 only warns "No current design set" here, so test the result instead of catching an error)
    if {[llength [current_design -quiet]] == 0} {
        set r [get_runs -quiet synth_1]
        if {[llength [current_project -quiet]] && [llength $r] && [get_property PROGRESS $r] eq "100%"} {
            puts "AUDIT: no design is open: opening synth_1 (as Open Synthesized Design does)"
            open_run synth_1 -name synth_1
        } else {
            puts "AUDIT: no design is open and the open project has no finished synth_1; open the synthesized or implemented design first, or run in batch with -tclargs <routed.dcp>"
            finish 1
        }
    }
    catch {current_instance -quiet}
}

# the clock regions of pb_soc, from its own ranges (CLOCKREGION_XaYb:CLOCKREGION_XcYd)
set socCR {}
if {[llength [get_pblocks -quiet pb_soc]]} {
    foreach r [get_property GRID_RANGES [get_pblocks pb_soc]] {
        if {[regexp {^CLOCKREGION_X(\d+)Y(\d+):CLOCKREGION_X(\d+)Y(\d+)$} $r -> x0 y0 x1 y1]} {
            for {set x $x0} {$x <= $x1} {incr x} { for {set y $y0} {$y <= $y1} {incr y} { lappend socCR X${x}Y${y} } }
        }
    }
}
puts "AUDIT SoC clock regions: $socCR"
set tops [get_cells -quiet -filter {NAME =~ "*_i" && IS_PRIMITIVE == 0}]
if {[llength $tops] != 1} { puts "AUDIT FAIL: expected one block-design instance <name>_i at the top, found: $tops"; finish 1 }
set top [get_property NAME [lindex $tops 0]]
puts "AUDIT design instance: $top"

set socNames {axi_timebase_wdt_0 axi_uart16550_0 mbox_ctx mbox_m mbox_out mbox_pk mbox_rnd mbox_sig mbox_sk microblaze_riscv_0
              microblaze_riscv_0_axi_intc microblaze_riscv_0_axi_periph microblaze_riscv_0_local_memory rst_clk_wiz_0_100M}

proc leaf {filter} { return [get_cells -quiet -hierarchical -filter "PRIMITIVE_LEVEL == LEAF && ($filter)"] }

set socFilter [join [lmap n $socNames {format {NAME =~ "%s/%s/*"} $::top $n}] " || "]
set accel [leaf "NAME =~ \"$top/mldsa_accelerator_2_0/*\""]
set soc   [leaf $socFilter]
set clken [leaf "NAME =~ \"$top/clk_wiz_0/inst/seq_reg1_reg*\""]
set gate  [leaf "NAME =~ \"$top/skraft_clk_gate_0/*\" && REF_NAME != BSCANE2 && REF_NAME !~ BUFG* && REF_NAME != GND && REF_NAME != VCC"]
# OTHER: outside the block design; directly under <top> (constants, flattened inline HDL); the clocking wizard except its
# startup flip-flops; the inline-HDL cells; the gate's boundary-scan primitive and clock buffers (FI build)
set other [leaf [join [list \
    "NAME !~ \"$top/*\"" \
    "(NAME =~ \"$top/*\" && NAME !~ \"$top/*/*\")" \
    "(NAME =~ \"$top/clk_wiz_0/*\" && NAME !~ \"$top/clk_wiz_0/inst/seq_reg1_reg*\")" \
    "NAME =~ \"$top/ilconstant_*\"" \
    "NAME =~ \"$top/microblaze_riscv_0_xlconcat/*\"" \
    "(NAME =~ \"$top/skraft_clk_gate_0/*\" && (REF_NAME == BSCANE2 || REF_NAME =~ BUFG* || REF_NAME == GND || REF_NAME == VCC))" \
    ] " || "]]
set all   [leaf "NAME =~ *"]
set nAll [llength $all]
set nGrouped [expr {[llength $accel] + [llength $soc] + [llength $clken] + [llength $gate] + [llength $other]}]

# every SoC name must exist
set ok 1
foreach n $socNames {
    if {[llength [get_cells -quiet $top/$n]] == 0} { puts "AUDIT FAIL: no cell $top/$n (name changed?)"; set ok 0 }
}

puts "\n##### A. assignment to pb_soc (works on a synthesized or a routed checkpoint)"
if {[llength $accel] == 0} { puts "AUDIT FAIL: the accelerator has no leaf cells (a synth_1 checkpoint on its own keeps the IP as black boxes)"; finish 1 }
if {[llength [get_pblocks -quiet pb_soc]] == 0} {
    puts "AUDIT FAIL: no pblock pb_soc (floorplan file not in the constraint set, or not used in implementation?)"; finish 1
}
foreach pb [get_pblocks] { puts "$pb  EXCLUDE_PLACEMENT=[get_property EXCLUDE_PLACEMENT $pb]  GRID_RANGES=[get_property GRID_RANGES $pb]" }
proc assigned {cells} {
    if {[llength $cells] == 0} { return 0 }
    set k 0; foreach p [get_property PBLOCK $cells] { if {$p eq "pb_soc"} { incr k } }; return $k
}
foreach {name cells} [list ACCEL $accel SOC $soc CLKEN $clken GATE $gate OTHER $other] {
    puts [format "AUDIT %-6s leaf cells %8d   assigned to pb_soc %8d" $name [llength $cells] [assigned $cells]]
}
puts "AUDIT leaf cells in the design $nAll, in the five groups $nGrouped"
if {$nAll != $nGrouped} { puts "AUDIT FAIL: [expr {$nAll - $nGrouped}] leaf cell(s) belong to no group (a new block?)"; set ok 0 }
if {[assigned $accel] != 0} { puts "AUDIT FAIL: accelerator cells are assigned to pb_soc"; set ok 0 }
if {[assigned $soc] != [llength $soc]} { puts "AUDIT FAIL: [expr {[llength $soc] - [assigned $soc]}] SoC cell(s) not assigned to pb_soc"; set ok 0 }
if {[assigned $clken] != [llength $clken] || [llength $clken] != 8} { puts "AUDIT NOTE: [assigned $clken] of [llength $clken] clock-wizard startup flip-flops assigned (expected 8 of 8)" }
if {[llength $gate] > 0 && [assigned $gate] != [llength $gate]} { puts "AUDIT FAIL: gate logic not all assigned to pb_soc"; set ok 0 }

puts "\n##### B. what the region offers and what is assigned to it (report_utilization -pblocks)"
set u [report_utilization -pblocks pb_soc -return_string]
foreach line [split $u "\n"] { if {[regexp {CLB LUTs|CLB Registers|Block RAM Tile|DSPs} $line]} { puts "AUDIT pb_soc  $line" } }

proc group_counts {cells} {
    global socCR
    set n [llength $cells]
    if {$n == 0} { return [list 0 0 0 0] }
    set locs [get_property LOC $cells]
    array set seen {}
    foreach l $locs { if {$l ne ""} { set seen($l) 1 } }
    array set crOf {}
    if {[array size seen] > 0} {
        foreach s [get_sites -quiet [array names seen]] { set crOf([get_property NAME $s]) [get_property CLOCK_REGION $s] }
    }
    set nosite 0; set in 0; set out 0
    foreach l $locs {
        if {$l eq "" || ![info exists crOf($l)]} { incr nosite; continue }
        if {[lsearch -exact $socCR $crOf($l)] >= 0} { incr in } else { incr out }
    }
    return [list $n $in $out $nosite]
}
proc show {name counts} {
    lassign $counts n in out nosite
    puts [format "AUDIT %-6s leaf cells %8d   in SoC region %8d   outside %8d   no site %6d" $name $n $in $out $nosite]
}

set a [group_counts $accel]
if {[lindex $a 1] + [lindex $a 2] == 0} {
    puts "\n##### C. placement: the checkpoint is not placed (pre-flight only)"
} else {
    puts "\n##### C. placement of every leaf cell against clock regions $socCR"
    set s [group_counts $soc]; set k [group_counts $clken]; set g [group_counts $gate]; set o [group_counts $other]
    show ACCEL $a; show SOC $s; show CLKEN $k; show GATE $g; show OTHER $o
    if {[lindex $a 1] != 0} { puts "AUDIT FAIL: [lindex $a 1] accelerator cell(s) inside the SoC region"; set ok 0 }
    if {[lindex $s 2] != 0} { puts "AUDIT FAIL: [lindex $s 2] SoC cell(s) outside the SoC region"; set ok 0 }
    if {[lindex $k 1] != [lindex $k 0]} { puts "AUDIT NOTE: not all clock-wizard startup flip-flops are inside the SoC region" }
    if {[lindex $g 0] > 0 && [lindex $g 1] != [lindex $g 0]} { puts "AUDIT FAIL: only [lindex $g 1] of [lindex $g 0] gate logic cells inside"; set ok 0 }
    if {[lindex $g 0] == 0} { puts "AUDIT NOTE: no clock gate in this design (expected for hw_floor, not for the FI build)" }
}

puts [expr {$ok ? "AUDIT VERDICT: PASS" : "AUDIT VERDICT: FAIL"}]
finish [expr {$ok ? 0 : 1}]
