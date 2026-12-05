/* main.c - firmware v3 of the ML-DSA fault-injection harness (design v2 SoC, hw_fi; Vivado / Vitis 2025.2).
 *
 * A UART command server (protocol v3, proto.h) that drives the HLS ML-DSA-44 accelerator through the seven mailboxes. Two
 * ways to use it:
 *   - single SIGN / VERIFY with arbitrary inputs and the full output (selftest, the NIST vector, edge cases);
 *   - self-checking BURSTS over test vectors loaded once (LOAD_VEC): the firmware compares every result with the expected
 *     one itself and answers with a compact REPORT, so a check costs a few dozen UART bytes instead of kilobytes.
 * During a burst the firmware sends nothing, so the host may stop the fabric clock at any moment inside it (the "during"
 * injection timing); in the "idle" timing the host stops the clock between commands, before the burst.
 *
 * The watchdog is armed by ARM_WDT and then kicked in every UART wait and every ~10 ms inside the done-poll. An op that
 * never finishes is reported as a timeout (the burst stops; the host sends RESET); a bus access that never returns stops
 * the kicks and the watchdog resets the SoC, and the next boot reports which burst and op were running (persist.h).
 *
 * Boot lines (text between frames):  "MLDSA-FW3 <build>", "BOOT,<n>,<cause>[,burst=<id>,op=<k>]", "READY".
 */
#include <string.h>

#include "accel.h"
#include "mldsa_params.h"
#include "persist.h"
#include "proto.h"
#include "soc_map.h"
#include "uart16550.h"
#include "wdt.h"
#include "workload.h"
#include "xil_exception.h"

#define FW_BUILD "fw3 " __DATE__ " " __TIME__

static uint32_t g_resp_words[PROTO_MAX_RESP / 4u];
#define g_resp ((uint8_t *)g_resp_words)

static uint32_t g_boots, g_wdt_csr_boot, g_int_burst;
static uint16_t g_int_op;
static uint8_t  g_boot_cause;

/* AXI error response (SLVERR / DECERR) to a load or store: load / store access fault. Count it and step past the
 * instruction (the BSP stub would loop forever); the load yields garbage and the burst's check catches the effect.
 * Nothing in the SoC is expected to raise one: a safety net, reported as RF_BUSFAULT / status bit 2. */
static void access_fault_handler(void *data)
{
    (void)data;
    wl_bus_faults++;
    uintptr_t epc;
    __asm__ volatile("csrr %0, mepc" : "=r"(epc));
    uint16_t lo = *(volatile uint16_t *)epc;
    epc += ((lo & 0x3u) == 0x3u) ? 4u : 2u;
    __asm__ volatile("csrw mepc, %0" ::"r"(epc));
}

static const char *cause_name(uint8_t c)
{
    switch (c) {
    case BOOT_COLD:      return "cold";
    case BOOT_FORCED:    return "forced";
    case BOOT_IN_BURST:  return "in_burst";
    case BOOT_IN_SINGLE: return "in_single";
    default:             return "warm";
    }
}

static void boot_accounting(void)
{
    g_wdt_csr_boot = wdt_status();
    if (p_rd(P_MAGIC) == PERSIST_MAGIC) {
        g_boots = p_rd(P_BOOTS) + 1u;
        uint32_t st = p_rd(P_STATE);
        if (st == ST_FORCED) {
            g_boot_cause = BOOT_FORCED;
        } else if (st == ST_BURST) {
            g_boot_cause = BOOT_IN_BURST;
            g_int_burst = p_rd(P_BURST_ID);
            g_int_op = (uint16_t)p_rd(P_OP);
        } else if (st == ST_SINGLE) {
            g_boot_cause = BOOT_IN_SINGLE;
        } else {
            g_boot_cause = BOOT_WARM;
        }
    } else {
        g_boots = 1u;
        g_boot_cause = BOOT_COLD;
        p_wr(P_MAGIC, PERSIST_MAGIC);
    }
    p_wr(P_BOOTS, g_boots);
    p_wr(P_STATE, ST_IDLE);
}

/* HELLO response, 100 bytes (software/firmware/README.md). */
static void handle_hello(void)
{
    uint8_t *p = g_resp;
    memset(p, 0, 100);
    wr32(p + 0, FW_MAGIC);
    wr16(p + 4, PROTO_VERSION);
    wr16(p + 6, CRYPTO_PUBLICKEYBYTES);
    wr16(p + 8, CRYPTO_SECRETKEYBYTES);
    wr16(p + 10, SIZESIGN);
    wr16(p + 12, MAX_MLEN);
    p[14] = (uint8_t)MAX_CTXLEN;
    p[15] = (uint8_t)RNDBYTES;
    wr32(p + 16, CPU_HZ);
    p[20] = (uint8_t)VEC_SLOTS;
    p[21] = (uint8_t)MAX_REC;
    wr16(p + 22, MAX_OPS);
    wr32(p + 24, g_boots);
    p[28] = g_boot_cause;
    p[29] = (uint8_t)wdt_armed();
    p[30] = (uint8_t)wl_accel_idle();
    wr32(p + 32, g_wdt_csr_boot);
    wr32(p + 36, g_int_burst);
    wr16(p + 40, g_int_op);
    p[42] = wl_keys();
    p[43] = wl_vec_mask();
    wr32(p + 44, wl_sk_crc());
    wr32(p + 48, wl_pk_crc());
    for (unsigned i = 0; i < VEC_SLOTS; i++)
        wr32(p + 52 + 4u * i, wl_vec_crc(i));
    const char *b = FW_BUILD;
    for (unsigned i = 0; i < 31u && b[i]; i++)
        p[68 + i] = (uint8_t)b[i];
    proto_send(RSP_HELLO, p, 100);
}

static void handle_status(void)
{
    uint32_t c[5];
    wl_counters(c);
    uint8_t *p = g_resp;
    wr32(p + 0, g_boots);
    for (unsigned i = 0; i < 5u; i++)
        wr32(p + 4 + 4u * i, c[i]);
    p[24] = (uint8_t)wdt_armed();
    p[25] = wl_keys();
    p[26] = wl_vec_mask();
    p[27] = (uint8_t)wl_accel_idle();
    proto_send(RSP_STATUS, p, 28);
}

static void handle_burst(const proto_cmd_t *c)
{
    uint32_t id;
    uint16_t n;
    uint8_t nak = wl_burst_prepare(c->payload, c->len, &id, &n);
    if (nak) {
        proto_nak(nak, c->cmd);
        return;
    }
    uint8_t a[8];
    wr32(a, id);
    wr16(a + 4, n);
    wr16(a + 6, 0);
    proto_send(RSP_BURST_ACK, a, 8);
    uart_drain();            /* nothing on the line from here to the report */
    wl_burst_run();
    uint16_t len;
    const uint8_t *r = wl_report(&len);
    proto_send(RSP_REPORT, r, len);
}

int main(void)
{
    uart_init(); /* first: the 16550 sends nothing before its divisor is set */
    boot_accounting();
    wl_init();

    Xil_ExceptionRegisterHandler(XIL_EXCEPTION_ID_LACCESS_FAULT, access_fault_handler, NULL);
    Xil_ExceptionRegisterHandler(XIL_EXCEPTION_ID_SACCESS_FAULT, access_fault_handler, NULL);

    uart_puts("\r\nMLDSA-FW3 " FW_BUILD "\r\nBOOT,");
    uart_put_u32(g_boots);
    uart_puts(",");
    uart_puts(cause_name(g_boot_cause));
    if (g_boot_cause == BOOT_IN_BURST) {
        uart_puts(",burst=");
        uart_put_u32(g_int_burst);
        uart_puts(",op=");
        uart_put_u32(g_int_op);
    }
    uart_puts(",wdt=");
    uart_put_hex32(g_wdt_csr_boot);
    uart_puts("\r\nREADY\r\n");

    for (;;) {
        proto_cmd_t c = proto_next_command();
        uint8_t nak = 0;
        uint16_t rlen = 0;
        uint32_t crc;
        switch (c.cmd) {
        case CMD_HELLO:
            handle_hello();
            break;
        case CMD_LOAD_SK:
        case CMD_LOAD_PK:
            nak = wl_load_key(c.cmd == CMD_LOAD_SK, c.payload, c.len, &crc);
            if (!nak) {
                wr32(g_resp, crc);
                proto_send(RSP_ACK, g_resp, 4);
            }
            break;
        case CMD_LOAD_VEC: {
            uint8_t slot;
            nak = wl_load_vec(c.payload, c.len, &slot, &crc);
            if (!nak) {
                g_resp[0] = slot;
                g_resp[1] = g_resp[2] = g_resp[3] = 0;
                wr32(g_resp + 4, crc);
                proto_send(RSP_ACK, g_resp, 8);
            }
            break;
        }
        case CMD_ARM_WDT:
            g_resp[0] = (uint8_t)wdt_arm();
            proto_send(RSP_ACK, g_resp, 1);
            break;
        case CMD_SIGN:
            nak = wl_single_sign(c.payload, c.len, g_resp, &rlen);
            if (!nak)
                proto_send(RSP_SIG, g_resp, rlen);
            break;
        case CMD_VERIFY:
            nak = wl_single_verify(c.payload, c.len, g_resp, &rlen);
            if (!nak)
                proto_send(RSP_VER, g_resp, rlen);
            break;
        case CMD_BURST:
            handle_burst(&c);
            break;
        case CMD_GET_REPORT: {
            const uint8_t *r = wl_report(&rlen);
            if (r)
                proto_send(RSP_REPORT, r, rlen);
            else
                nak = NAK_NOT_READY;
            break;
        }
        case CMD_GET_SIG: {
            const uint8_t *s = wl_capture(&rlen);
            if (s)
                proto_send(RSP_CAPTURE, s, rlen);
            else
                nak = NAK_NOT_READY;
            break;
        }
        case CMD_STATUS:
            handle_status();
            break;
        case CMD_PING:
            memset(g_resp, 0, 4);
            memcpy(g_resp, c.payload, c.len < 4u ? c.len : 4u);
            proto_send(RSP_PONG, g_resp, 4);
            break;
        case CMD_RESET:
            proto_send(RSP_ACK, NULL, 0);
            uart_drain();
            p_wr(P_STATE, ST_FORCED);
            wdt_force_reset();
        default:
            nak = NAK_UNKNOWN;
            break;
        }
        if (nak)
            proto_nak(nak, c.cmd);
    }
}
