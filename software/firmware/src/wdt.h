/* wdt.h - the AXI Timebase WDT (axi_timebase_wdt_0), raw registers (PG128; masks as xwdttb_hw.h).
 *
 * Hardware: C_WDT_INTERVAL = 21 at 100 MHz -> the first expiry after ~21 ms (WDS set, interrupt), the reset at the second,
 * ~42 ms after the last kick. C_WDT_ENABLE_ONCE = 1: once armed it stays armed until a reset. wdt_reset drives the reset
 * block's aux_reset_in: the CPU, the peripherals and the accelerator's ap_rst_n are reset; block-RAM contents (the
 * mailboxes and the local memory) and the FPGA configuration are not.
 *
 * The fabric clock gate also stops the watchdog, so a long freeze by the host never trips it.
 */
#ifndef WDT_H
#define WDT_H

#include <stdint.h>

/* Raw TWCSR0 as read at boot (bit 3 WRS = the last reset came from the watchdog, if the core kept it). */
uint32_t wdt_status(void);

/* Start the watchdog (idempotent) and kick it. Returns 1 when armed. */
int wdt_arm(void);

/* 1 once armed. */
int wdt_armed(void);

/* Restart the count. No-op before wdt_arm(). Must run at least every ~20 ms once armed. */
void wdt_kick(void);

/* Arm if needed and stop kicking: the SoC resets within ~42 ms. Does not return. */
void wdt_force_reset(void) __attribute__((noreturn));

#endif /* WDT_H */
