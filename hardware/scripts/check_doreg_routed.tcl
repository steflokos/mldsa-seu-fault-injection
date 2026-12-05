# check_doreg_routed.tcl -- after an FI build with the DO_REG conversion (scripts/bram_hold/bram_doreg_pass.tcl): checks
# on the routed checkpoint that the conversion survived opt_design, placement, routing and phys_opt, and writes the list of
# the flip-flops the hold pass and the conversion added (instrumentation, not part of a deployed design) for the host.
#   vivado -mode batch -nolog -nojournal -source scripts/check_doreg_routed.tcl -tclargs <routed or postroute_physopt.dcp> <out_dir>
# Read-only on the checkpoint. Writes <out_dir>/instrumentation_ffs.tsv and ends with DOREG-CHECK VERDICT: PASS or FAIL.
# Checks:
#   1. no block-RAM port with DO_REG = 1 drives a load;
#   2. every bram_doreg_reg_* (fabric register) is an FDRE with DONT_TOUCH whose D comes from a bram_hold_reg_* (hold
#      register) on the opposite clock edge, whose D comes straight from a block-RAM output pin of a port with DO_REG = 0;
#   3. the number of fabric registers equals "fabric registers" in bram_doreg_pass.rpt next to the checkpoint.
# instrumentation_ffs.tsv: kind (hold, hold_enable, doreg), cell, site, BEL, the .ll latch name (BEL AFF -> AQ, AFF2 -> AQ2),
# and the Q net. The host matches the .ll flip-flop bits by (site, Q net), as its .ll index keeps them. Checked 2026-12-01
# on the routed checkpoint of the 2026-11-14 FI build: all 4,215 accelerator entries (4,058 hold, 157 enable) match. The 32
# that do not are hold registers of the SoC's mbox_out whose output was swept (no Q net); they are outside the region.
# On that build the verdict is FAIL by design (94 ports with DO_REG = 1, no bram_doreg_pass.rpt).
lassign $argv dcp out
if {$dcp eq "" || $out eq ""} { error "usage: -tclargs <checkpoint.dcp> <out_dir>" }
file mkdir $out
open_checkpoint $dcp
set bad {}

proc used {cell port} {
    set n 0
    foreach bus [expr {$port eq "A" ? {DOUTADOUT DOUTPADOUTP} : {DOUTBDOUT DOUTPBDOUTP}}] {
        foreach p [get_pins -quiet -of_objects $cell -filter "BUS_NAME == $bus"] {
            set net [get_nets -quiet -of_objects $p]
            if {[llength $net] && [llength [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == IN}]]} { incr n }
        }
    }
    return $n
}
proc onedrv {pin} {
    set net [get_nets -quiet -of_objects [get_pins $pin]]
    return [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == OUT}]
}

# 1
set rams [get_cells -hierarchical -filter {IS_PRIMITIVE && (REF_NAME == RAMB18E2 || REF_NAME == RAMB36E2)}]
foreach c $rams {
    foreach port {A B} {
        if {[get_property DO${port}_REG $c] == 1 && [used $c $port]} { lappend bad "$c port $port: DO_REG = 1 with loads" }
    }
}
# 2
set fabric [get_cells -quiet -hierarchical -filter {NAME =~ *bram_doreg_reg_*}]
foreach f $fabric {
    if {[get_property REF_NAME $f] ne "FDRE"} { lappend bad "$f: [get_property REF_NAME $f]"; continue }
    if {![get_property DONT_TOUCH $f]} { lappend bad "$f: no DONT_TOUCH" }
    set d [onedrv $f/D]
    if {[llength $d] != 1} { lappend bad "$f: D has [llength $d] drivers"; continue }
    set h [get_cells -of_objects $d]
    if {![string match *bram_hold_reg_* $h] || [get_property REF_NAME $h] ne "FDRE"} { lappend bad "$f: D from $h"; continue }
    if {[get_property IS_C_INVERTED $h] == [get_property IS_C_INVERTED $f]} { lappend bad "$f: hold $h on the same edge" }
    set b [onedrv $h/D]
    if {[llength $b] != 1} { lappend bad "$h: D has [llength $b] drivers"; continue }
    set bc [get_cells -of_objects $b]
    if {![string match RAMB* [get_property REF_NAME $bc]]} { lappend bad "$h: D from [get_property REF_NAME $bc] $bc"; continue }
    set port [expr {[string match DOUTB* [get_property REF_PIN_NAME $b]] ? "B" : "A"}]
    if {[get_property DO${port}_REG $bc] != 0} { lappend bad "$bc port $port: DO_REG is not 0" }
}
# 3
set rpt [file join [file dirname [file normalize $dcp]] bram_doreg_pass.rpt]
set want ""
if {[file exists $rpt]} {
    set fh [open $rpt]; set txt [read $fh]; close $fh
    regexp {fabric registers:\s+(\d+)} $txt -> want
}
if {$want eq ""} { lappend bad "no fabric register count in $rpt" } elseif {$want != [llength $fabric]} {
    lappend bad "fabric registers: [llength $fabric] in the checkpoint, $want in bram_doreg_pass.rpt"
}
# the instrumentation list
set fh [open [file join $out instrumentation_ffs.tsv] w]
puts $fh [join {kind cell site bel latch q_net} "\t"]
set n 0
foreach {kind pat} {hold *bram_hold_reg_* hold_enable *bram_hold_en_reg_* doreg *bram_doreg_reg_*} {
    foreach c [get_cells -quiet -hierarchical -filter "IS_PRIMITIVE && NAME =~ $pat"] {
        set site [get_property LOC $c]
        set bel [lindex [split [get_property BEL $c] .] end]
        set latch [regsub {^([A-H])FF(2?)$} $bel {\1Q\2}]
        set q [get_nets -quiet -of_objects [get_pins $c/Q]]
        puts $fh [join [list $kind $c $site $bel $latch $q] "\t"]
        incr n
    }
}
close $fh
puts "DOREG-CHECK: block RAMs [llength $rams], fabric registers [llength $fabric] (report: $want), instrumentation FFs $n"
foreach x [lrange $bad 0 49] { puts "DOREG-CHECK PROBLEM: $x" }
puts "DOREG-CHECK VERDICT: [expr {[llength $bad] ? "FAIL ([llength $bad] problems)" : "PASS"}]"
