/* workload.h - the accelerator workload: key loading, test-vector slots, self-checking bursts, single operations.
 *
 * A burst runs `rounds` x (selected vectors) x (selected op kinds) operations back to back, silently, and checks every
 * result against the expected values held in local memory:
 *   S  sign the vector's (msg, ctx, rnd) and compare the signature with the expected one, byte for byte, and ret_out;
 *   V  verify the expected (valid) signature: must accept (0);
 *   N  verify the expected signature with one word flipped (neg_off, neg_mask): must reject (-1, -2 or -3).
 * Order: for each round, for each selected vector, S then V then N. Staging is done in place where it is safe: after an S
 * that matched, the mailbox already holds the expected signature and the vector's message and context, so V needs only the
 * register writes and N one word flip and restore. Any failure forces a full restage before the next op (and the
 * `strict` flag forces it always).
 *
 * The report (REPORT_* layout below and in software/firmware/README.md) gives counts, a failure bitmap of every op, up to
 * MAX_REC records, cycle statistics and integrity flags; it stays available for GET_REPORT until the next burst.
 */
#ifndef WORKLOAD_H
#define WORKLOAD_H

#include <stdint.h>

#define VEC_SLOTS   4u
#define MAX_OPS     256u
#define MAX_REC     16u
#define REPORT_HDR  80u
#define REPORT_REC  24u
#define REPORT_MAX  (REPORT_HDR + MAX_REC * REPORT_REC)

#define DEFAULT_TIMEOUT_SIGN   5000000u /* 50 ms at 100 MHz; the longest signing seen was 494,658 cycles */
#define DEFAULT_TIMEOUT_VERIFY 1000000u /* 10 ms; verification takes about 9,600 cycles */

enum { K_SIGN = 0, K_VERIFY = 1, K_NEG = 2 };

enum {                           /* per-op result codes (report records) */
    C_OK                  = 0,
    C_SIG_WRONG           = 1,   /* signature differs from the expected one */
    C_SIG_NOWRITE         = 2,   /* the whole signature area still holds the fill: nothing written */
    C_RET_NOWRITE         = 3,   /* signature right, ret_out not written */
    C_RET_FLAG            = 4,   /* signature right, ret_out not the expected value */
    C_VER_FALSE_REJECT    = 5,   /* valid signature rejected */
    C_VER_FALSE_ACCEPT    = 6,   /* flipped signature accepted */
    C_VER_BADCODE         = 7,   /* ver_out none of 0, -1, -2, -3 */
    C_VER_NOWRITE         = 8,   /* ver_out still holds the fill */
    C_REJECT_CODE_CHANGED = 9,   /* note, not a failure: flipped signature rejected, with another code than expected */
    C_TIMEOUT             = 10,  /* ap_done never came: the burst stops (the accelerator is wedged until a reset) */
    C_NOT_IDLE            = 11,  /* the accelerator was not idle when the op wanted to start: the burst stops */
};

enum {                           /* report flags */
    RF_HANG       = 0x0001,
    RF_BUSFAULT   = 0x0002,      /* an AXI access fault was trapped during the burst */
    RF_SK_CORRUPT = 0x0004,      /* the sk mailbox no longer matches the CRC taken at LOAD_SK */
    RF_PK_CORRUPT = 0x0008,
    RF_ABORTED    = 0x0010,
};

enum {                           /* BURST flags */
    BF_CAPTURE    = 0x01,        /* keep the first wrong signature for GET_SIG */
    BF_STRICT     = 0x02,        /* restage every input before every op */
    BF_NO_KEYCHK  = 0x04,        /* skip the sk / pk CRC check after the burst */
};

extern volatile uint32_t wl_bus_faults;

void wl_init(void);
int wl_accel_idle(void);

/* Each returns 0 or a NAK reason (proto.h). */
uint8_t wl_load_key(int is_sk, const uint8_t *p, uint16_t len, uint32_t *crc);
uint8_t wl_load_vec(const uint8_t *p, uint16_t len, uint8_t *slot, uint32_t *crc);
uint8_t wl_burst_prepare(const uint8_t *p, uint16_t len, uint32_t *burst_id, uint16_t *n_ops);
uint8_t wl_single_sign(const uint8_t *p, uint16_t len, uint8_t *resp, uint16_t *rlen);
uint8_t wl_single_verify(const uint8_t *p, uint16_t len, uint8_t *resp, uint16_t *rlen);

/* Run the burst prepared last. Sends nothing; builds the report. */
void wl_burst_run(void);

const uint8_t *wl_report(uint16_t *len);   /* NULL before the first burst */
const uint8_t *wl_capture(uint16_t *len);  /* NULL if nothing was captured */

uint8_t  wl_keys(void);                    /* bit 0 sk loaded, bit 1 pk loaded */
uint8_t  wl_vec_mask(void);
uint32_t wl_sk_crc(void);
uint32_t wl_pk_crc(void);
uint32_t wl_vec_crc(unsigned slot);
void     wl_counters(uint32_t out[5]);     /* bursts, ops, failed ops, timeouts, bus faults */

#endif /* WORKLOAD_H */
