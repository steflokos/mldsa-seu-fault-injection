# Start the fabric clock of the hw_fi design from Vivado's Hardware Manager (UART-only bring-up without SK-RAFT).
#
#   Hardware Manager: Open Target, Program Device (hw_fi_wrapper_fw.bit), then in the Tcl console:
#   source <repository>/software/firmware/tools/gate_start.tcl
#
# The SolidKosmos clock gate (BSCAN USER1, hardware/README.md) is STOPPED after programming: nothing runs, the UART is
# silent, until 1 is written. This writes 1 over raw JTAG (IR 0x02 = USER1 on the xcku040, 6-bit IR), as the SK-RAFT
# session does after programFPGA(). A 1-bit DR scan returns the enable as captured before the write, so the write is
# repeated until a capture reads 1. Writes go through Update-DR; a scan with 0 would STOP the clock.
#
# KEEP THIS SESSION OPEN: when the hardware manager disconnects, the TAP is reset and the gate falls back to 0
# (measured 2026-11-11). Close it only before an SK-RAFT session (one client on the cable).

proc gate_scan {b} {
    run_state_hw_jtag IDLE
    set v [scan_dr_hw_jtag 1 -tdi $b]
    run_state_hw_jtag IDLE
    return [expr {"0x[string trim $v]" & 1}]
}

if {[catch {current_hw_target} t] || $t eq ""} {
    open_hw_manager
    connect_hw_server
    open_hw_target
}
catch {close_hw_target}
open_hw_target -jtag_mode on
scan_ir_hw_jtag 6 -tdi 02

set gate_ok 0
for {set k 0} {$k < 20 && !$gate_ok} {incr k} {
    gate_scan 1
    after 5
    if {[gate_scan 1] == 1} { set gate_ok 1 }
}
puts [expr {$gate_ok ? "GATE: running" : "GATE: NOT running (no USER1 clock gate in this bitstream?)"}]
