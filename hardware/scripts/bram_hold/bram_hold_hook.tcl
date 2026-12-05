# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 SOLIDKOSMOS S.A.
#
# MODIFIED FILE (Apache-2.0 sec. 4b): the vendor's bram_hold_hook.tcl (SK-RAFT client 1.0.1), changed for the ML-DSA thesis
# project:
#   2026-11-14: it sources this folder's bram_hold_pass.tcl (our faster copy of the vendor pass, see its header), and before
#     the pass it saves the netlist the pass starts from as <top>_prehold.dcp in the run folder, so that the vendor's original
#     pass can be run later on exactly this netlist and the two results compared (an internal equivalence check).
#   2026-12-01: before the hold pass it runs bram_doreg_pass.tcl (ours), which turns the block-RAM ports with the output
#     register on into DO_REG = 0 plus a fabric register, so that the hold pass holds them too; after the hold pass it checks
#     that every converted pin is held. The previous hook is in ../bram_hold_backup_2026-12-01/.
#
# STEPS.OPT_DESIGN.TCL.PRE hook: runs the BRAM DO_REG conversion and the BRAM hold pass on the linked netlist before
# opt_design. Reports: bram_doreg_pass.rpt and bram_hold_pass.rpt in the implementation run directory.
set bram_hold_here [file dirname [file normalize [info script]]]
write_checkpoint -force [get_property TOP [current_design]]_prehold.dcp
source [file join $bram_hold_here bram_doreg_pass.tcl]
bram_doreg::run
source [file join $bram_hold_here bram_hold_pass.tcl]
bram_hold::run
bram_doreg::check_held
