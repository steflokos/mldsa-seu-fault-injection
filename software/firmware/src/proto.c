/* proto.c - frame receive / send and the CRCs. Framing as fw_v2 (board-tested), CRC32 with a nibble table. */
#include "proto.h"

#include "uart16550.h"

uint16_t crc16_ccitt(uint16_t crc, const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        crc ^= (uint16_t)((uint16_t)p[i] << 8);
        for (int b = 0; b < 8; b++)
            crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
    }
    return crc;
}

/* 16-entry table: two lookups per byte, 64 bytes of table (CRC-32, reflected poly 0xEDB88320). */
static const uint32_t k_crc_nib[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu, 0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu, 0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu,
};

uint32_t crc32_upd(uint32_t crc, const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        crc ^= p[i];
        crc = (crc >> 4) ^ k_crc_nib[crc & 0xFu];
        crc = (crc >> 4) ^ k_crc_nib[crc & 0xFu];
    }
    return crc;
}

uint32_t crc32_word_upd(uint32_t crc, uint32_t w)
{
    for (int i = 0; i < 4; i++) {
        crc ^= (w >> (8 * i)) & 0xFFu;
        crc = (crc >> 4) ^ k_crc_nib[crc & 0xFu];
        crc = (crc >> 4) ^ k_crc_nib[crc & 0xFu];
    }
    return crc;
}

uint32_t crc32(const uint8_t *p, size_t n) { return crc32_upd(0xFFFFFFFFu, p, n) ^ 0xFFFFFFFFu; }

/* Word-aligned receive buffer (fields inside are read byte-wise anyway). */
static uint32_t g_rx_words[PROTO_MAX_PAYLOAD / 4u];
#define g_rx ((uint8_t *)g_rx_words)

void proto_send(uint8_t rsp, const uint8_t *payload, uint16_t len)
{
    uint8_t hdr[4] = { PROTO_SOF, rsp, (uint8_t)len, (uint8_t)(len >> 8) };
    uint16_t crc = crc16_ccitt(0xFFFFu, &hdr[1], 3);
    if (len)
        crc = crc16_ccitt(crc, payload, len);
    uint8_t tail[2] = { (uint8_t)crc, (uint8_t)(crc >> 8) };
    uart_write(hdr, 4);
    if (len)
        uart_write(payload, len);
    uart_write(tail, 2);
}

void proto_nak(uint8_t reason, uint8_t offending_cmd)
{
    uint8_t p[2] = { reason, offending_cmd };
    proto_send(RSP_NAK, p, 2);
}

proto_cmd_t proto_next_command(void)
{
    for (;;) {
        while (uart_getc() != PROTO_SOF)
            ; /* resync padding, stray bytes */

        uint8_t hdr[3];
        if (!uart_getc_timed(&hdr[0], PROTO_MIDFRAME_TIMEOUT) || !uart_getc_timed(&hdr[1], PROTO_MIDFRAME_TIMEOUT) ||
            !uart_getc_timed(&hdr[2], PROTO_MIDFRAME_TIMEOUT))
            continue;
        uint16_t len = rd16(&hdr[1]);
        if (len > PROTO_MAX_PAYLOAD) {
            proto_nak(NAK_BAD_LEN, hdr[0]);
            continue;
        }
        int torn = 0;
        for (uint16_t i = 0; i < len && !torn; i++)
            torn = !uart_getc_timed(&g_rx[i], PROTO_MIDFRAME_TIMEOUT);
        uint8_t c[2];
        if (torn || !uart_getc_timed(&c[0], PROTO_MIDFRAME_TIMEOUT) || !uart_getc_timed(&c[1], PROTO_MIDFRAME_TIMEOUT))
            continue;
        uint16_t calc = crc16_ccitt(0xFFFFu, hdr, 3);
        if (len)
            calc = crc16_ccitt(calc, g_rx, len);
        if (calc != rd16(c)) {
            proto_nak(NAK_BAD_CRC, hdr[0]);
            continue;
        }
        proto_cmd_t out = { hdr[0], len, g_rx };
        return out;
    }
}
