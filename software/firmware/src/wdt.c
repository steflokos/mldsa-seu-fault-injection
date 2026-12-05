/* wdt.c - see wdt.h. */
#include "wdt.h"

#include "soc_map.h"
#include "xil_io.h"

#define WDT_TWCSR0 (WDT_BASE + 0x00u)
#define WDT_TWCSR1 (WDT_BASE + 0x04u)
#define CSR0_WRS   0x08u /* reset status (write 1 to clear) */
#define CSR0_WDS   0x04u /* timer state  (write 1 to clear = restart) */
#define CSR0_EWDT1 0x02u /* enable 1 */
#define CSR1_EWDT2 0x01u /* enable 2 */

static int g_armed;

uint32_t wdt_status(void) { return Xil_In32(WDT_TWCSR0); }

int wdt_arm(void)
{
    if (!g_armed) {
        uint32_t c = Xil_In32(WDT_TWCSR0);
        Xil_Out32(WDT_TWCSR0, c | CSR0_WDS | CSR0_EWDT1);   /* clears WDS (and WRS if set) */
        Xil_Out32(WDT_TWCSR1, CSR1_EWDT2);
        g_armed = 1;
    }
    wdt_kick();
    return (Xil_In32(WDT_TWCSR0) & CSR0_EWDT1) ? 1 : 0;
}

int wdt_armed(void) { return g_armed; }

void wdt_kick(void)
{
    if (g_armed)
        Xil_Out32(WDT_TWCSR0, CSR0_EWDT1 | CSR0_WDS);
}

void wdt_force_reset(void)
{
    if (!g_armed)
        (void)wdt_arm();
    for (;;)
        ; /* no kicks: first expiry ~21 ms, reset ~42 ms */
}
