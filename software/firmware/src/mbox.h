/* mbox.h - word-wide access to the mailboxes (CPU port: AXI4-Lite BRAM controller, 32-bit).
 *
 * Every access is a whole 32-bit word: one bus transaction per 4 bytes instead of four (fw_v2 moved bytes), and no byte-lane
 * writes. Byte strings are padded with zeros to a whole word; the accelerator reads only the length it is given.
 */
#ifndef MBOX_H
#define MBOX_H

#include <stdint.h>

#define OUT_FILL_WORD 0xA5A5A5A5u /* written where the accelerator will put its result; none of k_sign/k_verify's values */

typedef struct {
    uint16_t ndiff;    /* differing bytes */
    uint16_t first;    /* offset of the first differing byte (0xFFFF: none) */
    uint16_t last;     /* offset of the last differing byte */
    uint8_t  all_fill; /* every word still holds OUT_FILL_WORD: nothing was written */
} mbox_diff_t;

/* Bytes (any alignment) into a mailbox, zero-padded to a whole word. */
void mbox_put_bytes(uint32_t base, const uint8_t *src, uint32_t len);
/* Words from local memory into a mailbox. */
void mbox_put_words(uint32_t base, const uint32_t *src, uint32_t nwords);
/* A mailbox into bytes (len rounded up to whole words is read; only len bytes are stored). */
void mbox_get_bytes(uint32_t base, uint8_t *dst, uint32_t len);
void mbox_fill(uint32_t base, uint32_t word, uint32_t nwords);
/* CRC-32 (zlib) of the first nbytes (a multiple of 4) of a mailbox. */
uint32_t mbox_crc32(uint32_t base, uint32_t nbytes);
/* Compare nwords of a mailbox with the expected words; returns the number of differing bytes. */
uint32_t mbox_compare(uint32_t base, const uint32_t *expected, uint32_t nwords, mbox_diff_t *d);

#endif /* MBOX_H */
