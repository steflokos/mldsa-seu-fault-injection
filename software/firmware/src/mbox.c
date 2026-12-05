/* mbox.c - see mbox.h. */
#include "mbox.h"

#include "proto.h"
#include "xil_io.h"

void mbox_put_bytes(uint32_t base, const uint8_t *src, uint32_t len)
{
    uint32_t i = 0;
    for (; i + 4u <= len; i += 4u)
        Xil_Out32(base + i, (uint32_t)src[i] | ((uint32_t)src[i + 1] << 8) | ((uint32_t)src[i + 2] << 16) |
                                ((uint32_t)src[i + 3] << 24));
    if (i < len) {
        uint32_t w = 0;
        for (uint32_t k = 0; i + k < len; k++)
            w |= (uint32_t)src[i + k] << (8u * k);
        Xil_Out32(base + i, w);
    }
}

void mbox_put_words(uint32_t base, const uint32_t *src, uint32_t nwords)
{
    for (uint32_t i = 0; i < nwords; i++)
        Xil_Out32(base + 4u * i, src[i]);
}

void mbox_get_bytes(uint32_t base, uint8_t *dst, uint32_t len)
{
    for (uint32_t i = 0; i < len; i += 4u) {
        uint32_t w = Xil_In32(base + i);
        for (uint32_t k = 0; k < 4u && i + k < len; k++)
            dst[i + k] = (uint8_t)(w >> (8u * k));
    }
}

void mbox_fill(uint32_t base, uint32_t word, uint32_t nwords)
{
    for (uint32_t i = 0; i < nwords; i++)
        Xil_Out32(base + 4u * i, word);
}

uint32_t mbox_crc32(uint32_t base, uint32_t nbytes)
{
    uint32_t c = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < nbytes; i += 4u)
        c = crc32_word_upd(c, Xil_In32(base + i));
    return c ^ 0xFFFFFFFFu;
}

uint32_t mbox_compare(uint32_t base, const uint32_t *expected, uint32_t nwords, mbox_diff_t *d)
{
    uint32_t ndiff = 0, first = 0xFFFFu, last = 0;
    uint8_t all_fill = 1;
    for (uint32_t i = 0; i < nwords; i++) {
        uint32_t w = Xil_In32(base + 4u * i);
        if (w != OUT_FILL_WORD)
            all_fill = 0;
        uint32_t x = w ^ expected[i];
        if (x) {
            for (uint32_t k = 0; k < 4u; k++) {
                if ((x >> (8u * k)) & 0xFFu) {
                    uint32_t off = 4u * i + k;
                    ndiff++;
                    if (first == 0xFFFFu)
                        first = off;
                    last = off;
                }
            }
        }
    }
    d->ndiff = (uint16_t)ndiff;
    d->first = (uint16_t)first;
    d->last = (uint16_t)last;
    d->all_fill = all_fill;
    return ndiff;
}
