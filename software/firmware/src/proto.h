/* proto.h - framed UART protocol v3 between the host (sw/host, mldsafi/link.py) and this firmware.
 *
 * Frame, both directions:   SOF(0x7E) | cmd:u8 | len:u16 LE | payload[len] | crc16:u16 LE
 *   crc16 = CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final xor) over cmd | len_lo | len_hi | payload.
 *   All integers little-endian. Strict request/response: one response per command. Plain text (the boot lines) appears only
 *   between frames and only at boot; the host separates the two.
 *
 * Payload layouts: software/firmware/README.md (the reference), mirrored by the host's mldsafi/board.py.
 */
#ifndef PROTO_H
#define PROTO_H

#include <stddef.h>
#include <stdint.h>

#define PROTO_SOF         0x7Eu
#define PROTO_VERSION     3u
#define FW_MAGIC          0x4D4C4453u /* 'MLDS' */

/* Largest command: LOAD_VEC = 44 + ctx(255) + msg(1024) + sig(2420) = 3743; VERIFY = 8 + 255 + 2420 + 1024 = 3707. */
#define PROTO_MAX_PAYLOAD 3840u
/* Largest response: GET_SIG = 4 + 2420; SIG = 12 + 2420. */
#define PROTO_MAX_RESP    2560u

/* ~2 s at 100 MHz: a torn frame unwedges itself and the receiver hunts for the next SOF. */
#define PROTO_MIDFRAME_TIMEOUT 200000000u

enum {                       /* host -> firmware */
    CMD_HELLO      = 0x01,
    CMD_LOAD_SK    = 0x02,
    CMD_LOAD_PK    = 0x03,
    CMD_ARM_WDT    = 0x04,
    CMD_SIGN       = 0x05,
    CMD_VERIFY     = 0x06,
    CMD_LOAD_VEC   = 0x07,
    CMD_STATUS     = 0x08,
    CMD_PING       = 0x09,
    CMD_RESET      = 0x0C,
    CMD_BURST      = 0x10,
    CMD_GET_REPORT = 0x11,
    CMD_GET_SIG    = 0x12,
};

enum {                       /* firmware -> host */
    RSP_HELLO      = 0x81,
    RSP_ACK        = 0x82,
    RSP_SIG        = 0x85,
    RSP_VER        = 0x86,
    RSP_STATUS     = 0x88,
    RSP_PONG       = 0x89,
    RSP_BURST_ACK  = 0x90,
    RSP_REPORT     = 0x91,
    RSP_CAPTURE    = 0x92,
    RSP_NAK        = 0xEE,
};

enum {                       /* RSP_NAK payload: {reason, offending cmd} */
    NAK_BAD_CRC    = 1,
    NAK_BAD_LEN    = 2,
    NAK_UNKNOWN    = 3,
    NAK_NOT_READY  = 4,      /* keys or vectors not loaded, no report yet, ... */
    NAK_BAD_ARG    = 5,
    NAK_BUSY       = 6,      /* the accelerator is not idle (wedged): send RESET */
};

typedef struct {
    uint8_t        cmd;
    uint16_t       len;
    const uint8_t *payload;  /* valid until the next proto_next_command() */
} proto_cmd_t;

/* Block until one CRC-valid frame arrived. Bad frames are answered with NAK internally. */
proto_cmd_t proto_next_command(void);

void proto_send(uint8_t rsp, const uint8_t *payload, uint16_t len);
void proto_nak(uint8_t reason, uint8_t offending_cmd);

uint16_t crc16_ccitt(uint16_t crc, const uint8_t *p, size_t n);
/* CRC-32/ISO-HDLC (zlib.crc32). Start with 0xFFFFFFFF, xor the result with 0xFFFFFFFF; crc32() does both. */
uint32_t crc32_upd(uint32_t crc, const uint8_t *p, size_t n);
uint32_t crc32_word_upd(uint32_t crc, uint32_t w);  /* the 4 bytes of w, little-endian */
uint32_t crc32(const uint8_t *p, size_t n);

static inline uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | ((uint16_t)p[1] << 8)); }
static inline uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static inline void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static inline void wr32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

#endif /* PROTO_H */
