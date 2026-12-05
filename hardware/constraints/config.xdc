# Configuration and bitstream settings, shared by all four builds (Baseline, Protected, Region, FI).
# Flash boot (TE0841: SPI x4, 1.8 V bank 0) as before.
set_property CFGBVS GND [current_design]
set_property CONFIG_VOLTAGE 1.8 [current_design]
set_property CONFIG_MODE SPIx4 [current_design]
set_property BITSTREAM.CONFIG.CONFIGRATE 69 [current_design]
set_property BITSTREAM.CONFIG.SPI_32BIT_ADDR YES [current_design]
set_property BITSTREAM.CONFIG.SPI_BUSWIDTH 4 [current_design]
set_property BITSTREAM.CONFIG.M0PIN PULLNONE [current_design]
set_property BITSTREAM.CONFIG.M1PIN PULLNONE [current_design]
set_property BITSTREAM.CONFIG.M2PIN PULLNONE [current_design]
set_property BITSTREAM.CONFIG.UNUSEDPIN PULLUP [current_design]
# SK-RAFT practice (every vendor example XDC): uncompressed, a CRC per frame, readback allowed, essential-bits file written.
set_property BITSTREAM.GENERAL.COMPRESS FALSE [current_design]
set_property BITSTREAM.GENERAL.PERFRAMECRC YES [current_design]
set_property BITSTREAM.READBACK.SECURITY NONE [current_design]
set_property BITSTREAM.SEU.ESSENTIALBITS YES [current_design]
