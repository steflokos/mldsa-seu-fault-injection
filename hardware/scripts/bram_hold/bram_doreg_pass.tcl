# bram_doreg_pass.tcl -- turn block-RAM ports with the output register on (DO_REG = 1) into DO_REG = 0 plus one fabric
# register per used output pin, so that the BRAM hold pass (bram_hold_pass.tcl, run right after this) holds them too.
#
# Written 2026-12-01 for the ML-DSA thesis project. Not a vendor file: SolidKosmos's pass skips these ports.
#
# Why. The hold pass protects a port without the output register: a flip-flop on the opposite clock edge copies the
# output latch in the half cycle after each read, and the loads read that copy, so a configuration access to the
# block-RAM frame (SK-RAFT readback, inject, revert) can overwrite the latch while the clock is stopped without changing
# what the design reads. A port with the output register is skipped, on the vendor's rule that the register keeps its
# word (SK-RAFT manual 1.3, 5.3). The FI build showed two gaps:
#   - a read in flight at the freeze: the word is in the latch and reaches the register on the next edge, after the
#     access has overwritten the latch (mid-burst reads broke ~4 % of bursts in the columns of such ports);
#   - server 1.0.3's flip-flop inject_at resets the output register itself (2026-11-27, sr1024_det_top / brams_ring_top).
# Without the output register both are gone: the port is an ordinary DO_REG = 0 port with a hold.
#
# What changes, per converted port (the latency and the data stay the same):
#   before:  latch -> output register (CE = REGCE)                                            -> loads
#   after:   latch -> hold FF (opposite edge, CE = registered enable; added by bram_hold::run)
#                  -> bram_doreg_reg_<id> (BRAM edge, CE = REGCE, R = 0, INIT = 0)            -> loads
#   and the block RAM's own REGCE pin tied on, as synthesis ties it on every port without the output register (DRC
#   REQP-1765 / REQP-1766 otherwise).
# The output register's behaviour is that of the AMD unisim model (Vivado 2025.2, data/verilog/src/unisims/RAMB18E2.v
# and RAMB36E2.v, "output register"): GSR -> INIT; else RSTREG -> SRVAL; else REGCE -> the word DOUT shows with
# DO_REG = 0 (the latch, or the write-first data). An FDRE with CE = REGCE, R inactive and INIT = INIT is the same
# register for RSTREG inactive and INIT = SRVAL = 0. The hold copies DOUT after every edge on which DOUT can change
# (they all have the port enable high: reads, latch resets and write-first all need it), so the fabric register loads
# the same word the output register would.
#
# Supported, and checked per port (a port outside this with loads is an error, the run stops):
#   RAMB18E2 / RAMB36E2; no cascade; no SDP mode (READ_WIDTH_A and WRITE_WIDTH_B below the full width 36 / 72);
#   no ECC read; SLEEP tied off; RSTREG inactive (tied off after IS_RSTREG*_INVERTED); SRVAL and INIT 0;
#   REGCE a signal or tied on. The FI build of 2026-11-14 has 94 such ports in 59 block RAMs, all inside it
#   (an internal port list).
# Naming: cells bram_doreg_reg_<id>, nets bram_doreg_raw_<id> (BRAM pin -> fabric FF D; after the hold pass: hold FF Q ->
# fabric FF D), constants bram_doreg_GND_<id> / bram_doreg_VCC_<id>. The fabric FFs keep the original output net on Q, so
# the loads and their nets are untouched. DONT_TOUCH on every fabric FF: phys_opt_design must not move it back into the
# block RAM's output register.
#
# Usage, on the synthesized netlist before opt_design (bram_hold_hook.tcl does this):
#   source bram_doreg_pass.tcl
#   bram_doreg::run                    ;# convert, audit the edits, write bram_doreg_pass.rpt
#   bram_doreg::run -dry_run           ;# report only
#   bram_doreg::run -report file.rpt
#   source bram_hold_pass.tcl; bram_hold::run
#   bram_doreg::check_held             ;# every converted pin is now BRAM -> hold FF -> fabric FF; no DO_REG = 1 port left
# Each step raises an error on any mismatch, so the hook fails and the implementation run stops.

namespace eval bram_doreg {
    variable uid 0
    variable consts
    variable done {}
    variable counts
}

# ---------------------------------------------------------------- helpers

proc bram_doreg::next_id {} {
    variable uid
    return [incr uid]
}

proc bram_doreg::name_in {parent base} {
    if {$parent eq ""} { return $base }
    return "$parent/$base"
}

proc bram_doreg::prop {obj name {default ""}} {
    if {[catch {get_property -quiet $name $obj} value] || $value eq ""} {
        return $default
    }
    return $value
}

proc bram_doreg::is_one {value} {
    return [expr {[string match "*1" $value] || [string equal -nocase $value TRUE]}]
}

proc bram_doreg::pin {cell name} {
    return [get_pins -quiet "[get_property NAME $cell]/$name"]
}

proc bram_doreg::pin_net {pin} {
    if {$pin eq ""} { return "" }
    return [get_nets -quiet -of_objects $pin]
}

proc bram_doreg::loads {net} {
    if {$net eq ""} { return {} }
    return [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == IN}]
}

# What drives a net, as names (the same for every hierarchical segment of the net): the leaf driver pin(s), or the
# top-level port when the net comes straight from one (out-of-context netlists have no input buffers)
proc bram_doreg::driver {net} {
    if {$net eq ""} { return {} }
    set d [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == OUT}]
    if {[llength $d]} { return [lsort [get_property NAME $d]] }
    set p [get_ports -quiet -of_objects [get_nets -quiet -segments $net] -filter {DIRECTION == IN}]
    if {[llength $p]} { return [lsort [lmap x [get_property NAME $p] {set x "port:$x"}]] }
    return {}
}

# 0 / 1 for a constant net (no net = 0), "" for a signal
proc bram_doreg::const_value {net} {
    if {$net eq ""} { return 0 }
    set type [prop $net TYPE]
    if {$type in {GND GROUND}} { return 0 }
    if {$type in {VCC POWER}} { return 1 }
    set drv [get_pins -quiet -leaf -of_objects $net -filter {DIRECTION == OUT}]
    if {[llength $drv] == 1} {
        set ref [get_property REF_NAME [get_cells -of_objects $drv]]
        if {$ref eq "GND"} { return 0 }
        if {$ref eq "VCC"} { return 1 }
    }
    return ""
}

# What an input pin sees after its IS_<pin>_INVERTED: 0 / 1 when constant, "" for a signal
proc bram_doreg::input_level {cell name} {
    set c [const_value [pin_net [pin $cell $name]]]
    if {$c eq ""} { return "" }
    return [expr {$c ^ [is_one [prop $cell IS_${name}_INVERTED 0]]}]
}

# 1 when a Verilog constant (18'h00000, 36'h000000000, 0) is zero
proc bram_doreg::is_zero {value} {
    if {[regexp {^\s*\d*'[sS]?[hHbBdDoO]\s*([0-9a-fA-F_]+)\s*$} $value -> digits]} {
        return [expr {[string trim $digits "0_"] eq ""}]
    }
    if {[string is integer -strict $value]} { return [expr {$value == 0}] }
    return 0
}

# The output pins of a bus of a cell
proc bram_doreg::bus_pins {cell bus} {
    set p [get_pins -quiet -of_objects $cell -filter "BUS_NAME == $bus"]
    if {![llength $p]} { set p [get_pins -quiet "[get_property NAME $cell]/${bus}\[*\]"] }
    return $p
}

# A GND or VCC net in the hierarchy level parent (one per level)
proc bram_doreg::const_net {parent value} {
    variable consts
    set key "$parent|$value"
    if {[info exists consts($key)]} { return $consts($key) }
    set id [next_id]
    if {$value} { set ref VCC; set out P } else { set ref GND; set out G }
    set cname [name_in $parent "bram_doreg_${ref}_$id"]
    set nname [name_in $parent "bram_doreg_${ref}_net_$id"]
    create_cell -reference $ref $cname
    create_net $nname
    set net [get_nets $nname]
    connect_net -net $net -objects [get_pins "$cname/$out"]
    set consts($key) $net
    return $net
}

# ---------------------------------------------------------------- one port

proc bram_doreg::port_pins {port} {
    if {$port eq "A"} {
        return [dict create outs {DOUTADOUT DOUTPADOUTP} clk CLKARDCLK regce REGCEAREGCE rstreg RSTREGARSTREG]
    }
    return [dict create outs {DOUTBDOUT DOUTPBDOUTP} clk CLKBWRCLK regce REGCEB rstreg RSTREGB]
}

# The output pins of a port that drive a load
proc bram_doreg::used_pins {cell port} {
    set used {}
    foreach bus [dict get [port_pins $port] outs] {
        foreach p [bus_pins $cell $bus] {
            if {[llength [loads [pin_net $p]]]} { lappend used $p }
        }
    }
    return $used
}

# The used output pins of a port with DO_REG = 1 and its settings, or an error naming what is not supported
proc bram_doreg::inspect {cell port} {
    set ref [get_property REF_NAME $cell]
    set full [expr {$ref eq "RAMB36E2" ? 72 : 36}]
    set pp [port_pins $port]
    set used [used_pins $cell $port]
    set info [dict create used $used]
    if {![llength $used]} { return $info }
    set why {}
    foreach o {A B} {
        set v [prop $cell CASCADE_ORDER_$o NONE]
        if {$v ne "NONE"} { lappend why "CASCADE_ORDER_$o = $v" }
    }
    if {[prop $cell READ_WIDTH_A 0] == $full} { lappend why "SDP read (READ_WIDTH_A = $full)" }
    if {[prop $cell WRITE_WIDTH_B 0] == $full} { lappend why "SDP write (WRITE_WIDTH_B = $full)" }
    if {[is_one [prop $cell EN_ECC_READ FALSE]]} { lappend why "EN_ECC_READ = TRUE" }
    if {[llength [pin $cell SLEEP]] && [input_level $cell SLEEP] ne "0"} { lappend why "SLEEP is not tied off" }
    if {[input_level $cell [dict get $pp rstreg]] ne "0"} {
        lappend why "[dict get $pp rstreg] is not tied off (a register reset is not supported)"
    }
    foreach a [list SRVAL_$port INIT_$port] {
        if {![is_zero [prop $cell $a 0]]} { lappend why "$a = [prop $cell $a] (only 0 is supported)" }
    }
    set regce_pin [pin $cell [dict get $pp regce]]
    set regce_net [pin_net $regce_pin]
    set rl [input_level $cell [dict get $pp regce]]
    if {$rl eq "0"} { lappend why "[dict get $pp regce] is tied off (the register never loads)" }
    set clk_net [pin_net [pin $cell [dict get $pp clk]]]
    if {$clk_net eq "" || [const_value $clk_net] ne ""} { lappend why "[dict get $pp clk] has no clock" }
    if {[llength $why]} { error [join $why "; "] }
    dict set info clk_net $clk_net
    dict set info clk_inv [is_one [prop $cell IS_[dict get $pp clk]_INVERTED 0]]
    dict set info regce_net [expr {$rl eq "1" ? "" : $regce_net}]
    return $info
}

# Convert one port: DO_REG = 0, and a fabric register per used pin between the pin and its loads. Batched as the vendor
# pass batches its holds (each Vivado edit command costs about the same, whatever it does).
proc bram_doreg::convert {cell port info} {
    variable done
    variable counts
    set parent [prop $cell PARENT]
    set gnd [const_net $parent 0]
    set ce [dict get $info regce_net]
    if {$ce eq ""} { set ce [const_net $parent 1] }
    set clk [dict get $info clk_net]
    set fnames {}; set rnames {}; set pins {}; set nets {}; set recs {}
    foreach p [dict get $info used] {
        set id [next_id]
        set net [pin_net $p]
        lappend fnames [name_in $parent "bram_doreg_reg_$id"]
        lappend rnames [name_in $parent "bram_doreg_raw_$id"]
        lappend pins $p
        lappend nets $net
        lappend recs [dict create cell [get_property NAME $cell] port $port pin [get_property NAME $p] \
                          ff [name_in $parent "bram_doreg_reg_$id"] raw [name_in $parent "bram_doreg_raw_$id"] \
                          net [get_property NAME $net] loads [lsort [get_property NAME [loads $net]]] \
                          clk_drv [driver $clk] clk_inv [dict get $info clk_inv] ce_drv [driver $ce]]
    }
    create_cell -reference FDRE $fnames
    set ffs {}
    foreach f $fnames { lappend ffs [get_cells $f] }
    set_property INIT "1'b0" $ffs
    set_property IS_C_INVERTED [expr {[dict get $info clk_inv] ? "1'b1" : "1'b0"}] $ffs
    create_net $rnames
    foreach p $pins net $nets { disconnect_net -net $net -objects $p }
    set nol {}; set cpins {}; set cepins {}; set rpins {}
    foreach f $fnames p $pins net $nets r $rnames {
        lappend nol [get_nets $r] [list $p [get_pins "$f/D"]] $net [list [get_pins "$f/Q"]]
        lappend cpins [get_pins "$f/C"]
        lappend cepins [get_pins "$f/CE"]
        lappend rpins [get_pins "$f/R"]
    }
    lappend nol $clk $cpins $ce $cepins $gnd $rpins
    connect_net -net_object_list $nol
    set_property DONT_TOUCH true $ffs
    set_property DO${port}_REG 0 $cell
    # The block RAM's own REGCE is unused now. Tie it on, as synthesis does for every port without the output register
    # (DRC REQP-1765 / REQP-1766 otherwise: "DOx_REG 0 ... REGCE and RSTREG should not be connected to an active
    # signal"). RSTREG is tied off already (inspect). The fabric registers keep the REGCE signal on their CE.
    if {[dict get $info regce_net] ne ""} {
        set rp [pin $cell [dict get [port_pins $port] regce]]
        disconnect_net -net [dict get $info regce_net] -objects $rp
        connect_net -net [const_net $parent 1] -objects $rp
    }
    dict incr counts ports
    dict incr counts ffs [llength $fnames]
    set done [concat $done $recs]
}

# ---------------------------------------------------------------- audits

# After the edits: every converted pin is BRAM pin -> raw net -> fabric FF D, fabric FF Q -> the original net with the
# original loads, with the recorded clock, enable, reset and attributes. Returns the list of problems.
proc bram_doreg::audit {} {
    variable done
    set bad {}
    foreach r $done {
        set c [get_cells [dict get $r cell]]
        set port [dict get $r port]
        set ff [get_cells -quiet [dict get $r ff]]
        set tag "[dict get $r pin]"
        if {[prop $c DO${port}_REG 1] != 0} { lappend bad "$tag: DO${port}_REG is not 0" }
        if {[input_level $c [dict get [port_pins $port] regce]] ne "1"} { lappend bad "$tag: the block RAM's REGCE is not tied on" }
        if {[input_level $c [dict get [port_pins $port] rstreg]] ne "0"} { lappend bad "$tag: the block RAM's RSTREG is not tied off" }
        if {![llength $ff]} { lappend bad "$tag: [dict get $r ff] missing"; continue }
        set pn [pin_net [get_pins [dict get $r pin]]]
        if {[get_property NAME $pn] ne [dict get $r raw]} { lappend bad "$tag: pin net [get_property NAME $pn]" }
        if {[get_property NAME [loads $pn]] ne [get_property NAME [get_pins "[dict get $r ff]/D"]]} {
            lappend bad "$tag: raw net loads [get_property NAME [loads $pn]]"
        }
        set qn [pin_net [get_pins "[dict get $r ff]/Q"]]
        if {[get_property NAME $qn] ne [dict get $r net]} { lappend bad "$tag: Q drives [get_property NAME $qn]" }
        if {[lsort [get_property NAME [loads $qn]]] ne [dict get $r loads]} { lappend bad "$tag: loads changed" }
        if {[driver [pin_net [get_pins "[dict get $r ff]/C"]]] ne [dict get $r clk_drv]} { lappend bad "$tag: clock" }
        if {[driver [pin_net [get_pins "[dict get $r ff]/CE"]]] ne [dict get $r ce_drv]} { lappend bad "$tag: CE" }
        if {[const_value [pin_net [get_pins "[dict get $r ff]/R"]]] ne "0"} { lappend bad "$tag: R not tied off" }
        if {![is_zero [prop $ff INIT x]]} { lappend bad "$tag: INIT [prop $ff INIT]" }
        if {[is_one [prop $ff IS_C_INVERTED 0]] != [dict get $r clk_inv]} { lappend bad "$tag: clock edge" }
        if {![is_one [prop $ff DONT_TOUCH 0]]} { lappend bad "$tag: DONT_TOUCH" }
    }
    return $bad
}

# After bram_hold::run: every converted pin goes BRAM pin -> hold FF (opposite edge, bram_hold_reg_*) -> fabric FF, and no
# block-RAM port with DO_REG = 1 drives a load any more. Raises an error on any problem.
proc bram_doreg::check_held {} {
    variable done
    set bad {}
    foreach r $done {
        set tag [dict get $r pin]
        set dn [pin_net [get_pins "[dict get $r ff]/D"]]
        set drv [get_pins -quiet -leaf -of_objects $dn -filter {DIRECTION == OUT}]
        if {[llength $drv] != 1} { lappend bad "$tag: fabric FF D has [llength $drv] drivers"; continue }
        set h [get_cells -of_objects $drv]
        if {[get_property REF_NAME $h] ne "FDRE" || ![string match "*bram_hold_reg_*" [get_property NAME $h]]} {
            lappend bad "$tag: fabric FF D is driven by [get_property NAME $h], not a hold register"; continue
        }
        if {[is_one [prop $h IS_C_INVERTED 0]] == [dict get $r clk_inv]} { lappend bad "$tag: hold on the BRAM edge" }
        set hd [get_pins -quiet -leaf -of_objects [pin_net [get_pins "[get_property NAME $h]/D"]] -filter {DIRECTION == OUT}]
        if {[get_property NAME $hd] ne $tag} { lappend bad "$tag: hold FF D comes from [get_property NAME $hd]" }
        if {[driver [pin_net [get_pins "[get_property NAME $h]/C"]]] ne [dict get $r clk_drv]} { lappend bad "$tag: hold clock" }
    }
    foreach c [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE && (REF_NAME == RAMB18E2 || REF_NAME == RAMB36E2)}] {
        foreach port {A B} {
            if {[prop $c DO${port}_REG 0] != 1} { continue }
            if {[llength [used_pins $c $port]]} { lappend bad "[get_property NAME $c] port $port: DO_REG = 1 with loads" }
        }
    }
    if {[llength $bad]} {
        foreach b [lrange $bad 0 49] { puts "BRAM-DOREG CHECK: $b" }
        error "bram_doreg: [llength $bad] problems after the hold pass (first 50 above); the netlist is not as intended"
    }
    puts "BRAM-DOREG CHECK: [llength $done] converted pins held (BRAM -> hold FF -> fabric FF); no DO_REG = 1 port with loads"
    return [llength $done]
}

# ---------------------------------------------------------------- pass

proc bram_doreg::run {args} {
    variable uid 0
    variable consts
    variable done {}
    variable counts [dict create cells 0 ports 0 ffs 0 unused 0 refused 0]
    array unset consts
    set dry_run 0
    set report_file bram_doreg_pass.rpt
    for {set i 0} {$i < [llength $args]} {incr i} {
        switch -- [lindex $args $i] {
            -dry_run { set dry_run 1 }
            -report  { set report_file [lindex $args [incr i]] }
            default  { error "bram_doreg::run: unknown option [lindex $args $i]" }
        }
    }
    set lines {}
    set refused {}
    set cells [get_cells -quiet -hierarchical -filter {IS_PRIMITIVE && (REF_NAME == RAMB18E2 || REF_NAME == RAMB36E2)}]
    foreach cell $cells {
        set out {}
        foreach port {A B} {
            if {[prop $cell DO${port}_REG 0] != 1} { continue }
            if {[catch { set info [inspect $cell $port] } msg]} {
                dict incr counts refused
                lappend refused "[get_property NAME $cell] port $port: $msg"
                lappend out "port $port: NOT CONVERTED: $msg"
                continue
            }
            set n [llength [dict get $info used]]
            if {!$n} {
                dict incr counts unused
                lappend out "port $port: DO_REG = 1, no loads (left as is)"
                continue
            }
            set ce [expr {[dict get $info regce_net] eq "" ? "tied on" : [driver [dict get $info regce_net]]}]
            if {$dry_run} {
                dict incr counts ports
                dict incr counts ffs $n
                lappend out "port $port: would convert $n pins (REGCE $ce)"
            } else {
                convert $cell $port $info
                lappend out "port $port: converted $n pins (REGCE $ce)"
            }
        }
        if {[llength $out]} {
            dict incr counts cells
            lappend lines "[get_property NAME $cell] ([get_property REF_NAME $cell]): [join $out {; }]"
        }
    }
    set bad {}
    if {!$dry_run} { set bad [audit] }
    set mode [expr {$dry_run ? " (dry run)" : ""}]
    set head [list "BRAM DO_REG conversion$mode" \
        "  block RAMs with DO_REG = 1: [dict get $counts cells]" \
        "  ports converted:           [dict get $counts ports]" \
        "  fabric registers:          [dict get $counts ffs]" \
        "  ports without loads:       [dict get $counts unused]" \
        "  ports refused:             [dict get $counts refused]" \
        "  audit problems:            [llength $bad]" ""]
    set text [join [concat $head $lines] "\n"]
    set f [open $report_file w]
    puts $f $text
    close $f
    puts [join $head "\n"]
    foreach b [lrange $bad 0 49] { puts "BRAM-DOREG AUDIT: $b" }
    foreach r $refused { puts "BRAM-DOREG REFUSED: $r" }
    if {[llength $refused] && !$dry_run} {
        error "bram_doreg: [llength $refused] ports with loads are outside what this pass supports"
    }
    if {[llength $bad]} { error "bram_doreg: [llength $bad] audit problems after the edits" }
    return $counts
}
