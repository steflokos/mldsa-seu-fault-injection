# =============================================================================
# skraft_bram_hold.xdc for the FI build (project hw_fi): requirement 4 of the SK-RAFT BRAM hold pass
# Source: hardware/constraints/hw_fi_skraft_bram_hold.xdc; in the project: hw_fi.srcs/constrs_1/new/skraft_bram_hold.xdc.
#
# USE  Implementation only (USED_IN_SYNTHESIS false).
#
# WHY  The hold pass (hook before opt_design, scripts/bram_hold/) puts a hold register behind every block-RAM output without its own
#      output register; it relies on each read enable staying as it is. The vendor's README (client 1.0.1,
#      auxiliary_components/bram_hold_pass/README.md, requirement 4) requires this line so that a power optimisation cannot gate a
#      read enable after the pass. In this flow opt_design (directive ExploreWithRemap) runs no power-optimisation phase and there is
#      no power_opt_design step (the WDT build's log, 2026-11-14), so the line changes nothing today; it keeps the requirement
#      if the flow ever changes. The vendor's example XDCs carry the same line.
# =============================================================================

set_power_opt -exclude_cells [get_cells -hierarchical -filter {REF_NAME =~ RAMB*}]
