/* persist.h - scratch words that survive a watchdog reset.
 *
 * A watchdog reset clears logic state, not block RAM, so these words, at the top of the rnd mailbox (the accelerator reads
 * only its first 32 bytes), tell the next boot what the previous life was doing. Written with single 32-bit stores.
 */
#ifndef PERSIST_H
#define PERSIST_H

#include <stdint.h>
#include "soc_map.h"
#include "xil_io.h"

#define PERSIST_BASE  (MBOX_RND + 0xF00u)
#define PERSIST_MAGIC 0x4D4C3350u /* 'ML3P' */

enum {
    P_MAGIC    = 0x00,
    P_BOOTS    = 0x04,  /* boots since the last cold start (configuration) */
    P_STATE    = 0x08,  /* ST_* below */
    P_BURST_ID = 0x0C,  /* burst running when the state is ST_BURST */
    P_OP       = 0x10,  /* op index started last within that burst */
};

enum {
    ST_IDLE   = 0x49444C45u, /* 'IDLE' */
    ST_BURST  = 0x42525354u, /* 'BRST': a burst was running */
    ST_SINGLE = 0x53494E47u, /* 'SING': a single SIGN / VERIFY was running */
    ST_FORCED = 0x52534554u, /* 'RSET': the host asked for the reset */
};

enum {                       /* boot cause, reported in HELLO */
    BOOT_COLD        = 0,    /* no scratch: first start after programming */
    BOOT_WARM        = 1,    /* scratch valid, nothing was running: an unexplained reset */
    BOOT_FORCED      = 2,    /* the host's RESET */
    BOOT_IN_BURST    = 3,    /* the watchdog fired during a burst: a hang the firmware could not report */
    BOOT_IN_SINGLE   = 4,    /* ... during a single SIGN / VERIFY */
};

static inline uint32_t p_rd(uint32_t off) { return Xil_In32(PERSIST_BASE + off); }
static inline void p_wr(uint32_t off, uint32_t v) { Xil_Out32(PERSIST_BASE + off, v); }

#endif /* PERSIST_H */
