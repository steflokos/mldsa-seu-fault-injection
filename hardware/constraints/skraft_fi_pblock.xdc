# SK-RAFT injection scope of the FI build (design v2, Vivado 2025.2, 2026-11-14).
# Read ONLY by SK-RAFT (the XDC uploaded with the design). Never add this file to the Vivado project.
#
# mldsa_accel_fi: the injection target, the exact complement of the SoC region of soc_floorplan.xdc (SoC = clock region X0Y4).
# It covers the other 19 clock regions as two rectangles:
#   column X0, rows Y0 to Y3       (4 clock regions)
#   columns X1 to X3, rows Y0 to Y4 (15 clock regions)
# pb_soc: the SoC region itself, so that a campaign can name it as the excluded region, as the vendor's NEORV32 example
# excludes its harness region.
# SK-RAFT reads only the rectangles below; it ignores cell assignments and placement properties, so the exclusion that keeps
# the SoC out of the target is enforced at implementation time by soc_floorplan.xdc.
# The target name must equal ACCEL_PBLOCK_NAME of the host software (sw/host/mldsa_fi/skraft.py).
# Keep these comments free of the Vivado command names for regions: the server finds them with an unanchored regular expression.

create_pblock mldsa_accel_fi
resize_pblock [get_pblocks mldsa_accel_fi] -add {CLOCKREGION_X0Y0:CLOCKREGION_X0Y3}
resize_pblock [get_pblocks mldsa_accel_fi] -add {CLOCKREGION_X1Y0:CLOCKREGION_X3Y4}

create_pblock pb_soc
resize_pblock [get_pblocks pb_soc] -add {CLOCKREGION_X0Y4:CLOCKREGION_X0Y4}
