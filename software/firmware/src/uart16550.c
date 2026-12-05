/* uart16550.c - see uart16550.h. Register layout and init sequence as in fw_v2 proto.c (board-tested 2026-11-14). */
#include "uart16550.h"

#include "accel.h"
#include "soc_map.h"
#include "wdt.h"
#include "xil_io.h"

#define U_REG(o)   (UART_BASE + 0x1000u + (o))
#define U_RBR      U_REG(0x00u) /* read,  DLAB = 0 */
#define U_THR      U_REG(0x00u) /* write, DLAB = 0 */
#define U_DLL      U_REG(0x00u) /* DLAB = 1 */
#define U_IER      U_REG(0x04u) /* DLAB = 0 */
#define U_DLM      U_REG(0x04u) /* DLAB = 1 */
#define U_FCR      U_REG(0x08u) /* write */
#define U_LCR      U_REG(0x0Cu)
#define U_MCR      U_REG(0x10u)
#define U_LSR      U_REG(0x14u)

#define LSR_DR     0x01u /* data ready */
#define LSR_THRE   0x20u /* transmit FIFO empty */
#define LSR_TEMT   0x40u /* transmitter empty (FIFO and shift register) */
#define LCR_DLAB   0x80u
#define LCR_8N1    0x03u
#define FCR_ENABLE 0x01u
#define FCR_RXRST  0x02u
#define FCR_TXRST  0x04u
#define TX_FIFO    16u

/* Cross-check against the BSP's 16550 header when it is there (stdout = axi_uart16550_0). */
#if defined(__has_include)
#if __has_include("xuartns550_l.h")
#include "xuartns550_l.h"
_Static_assert(XUN_LSR_OFFSET == 0x1014u, "16550 LSR offset differs from the BSP header");
_Static_assert(XUN_LCR_OFFSET == 0x100Cu, "16550 LCR offset differs from the BSP header");
_Static_assert(XUN_LSR_TX_BUFFER_EMPTY == LSR_THRE && XUN_LSR_DATA_READY == LSR_DR, "16550 LSR bits differ");
#endif
#endif

void uart_init(void)
{
    /* After reset the divisor latch is 0 and LCR selects 5 data bits: nothing can be sent before this runs. */
    Xil_Out32(U_IER, 0u);                                      /* polled */
    Xil_Out32(U_LCR, LCR_DLAB);
    Xil_Out32(U_DLL, UART_DIVISOR & 0xFFu);
    Xil_Out32(U_DLM, (UART_DIVISOR >> 8) & 0xFFu);
    Xil_Out32(U_LCR, LCR_8N1);                                 /* DLAB off */
    Xil_Out32(U_FCR, FCR_ENABLE | FCR_RXRST | FCR_TXRST);      /* FIFOs on and emptied, RX trigger 1 byte */
    Xil_Out32(U_MCR, 0u);
    (void)Xil_In32(U_LSR);                                     /* clear stale line errors */
}

static inline uint32_t lsr(void) { return Xil_In32(U_LSR); }

int uart_rx_ready(void) { return (lsr() & LSR_DR) != 0u; }

uint8_t uart_getc(void)
{
    while ((lsr() & LSR_DR) == 0u)
        wdt_kick();
    return (uint8_t)(Xil_In32(U_RBR) & 0xFFu);
}

int uart_getc_timed(uint8_t *b, uint32_t timeout_cycles)
{
    uint32_t t0 = mcycle32();
    while ((lsr() & LSR_DR) == 0u) {
        wdt_kick();
        if ((uint32_t)(mcycle32() - t0) > timeout_cycles)
            return 0;
    }
    *b = (uint8_t)(Xil_In32(U_RBR) & 0xFFu);
    return 1;
}

void uart_write(const uint8_t *p, size_t n)
{
    while (n) {
        while ((lsr() & LSR_THRE) == 0u)
            wdt_kick();
        size_t k = n < TX_FIFO ? n : TX_FIFO;   /* THRE = FIFO empty: room for 16 bytes */
        for (size_t i = 0; i < k; i++)
            Xil_Out32(U_THR, p[i]);
        p += k;
        n -= k;
    }
}

void uart_drain(void)
{
    while ((lsr() & LSR_TEMT) == 0u)
        wdt_kick();
}

void uart_puts(const char *s)
{
    size_t n = 0;
    while (s[n])
        n++;
    uart_write((const uint8_t *)s, n);
}

void uart_put_u32(uint32_t v)
{
    char b[11];
    int i = 10;
    b[i] = 0;
    do {
        b[--i] = (char)('0' + v % 10u);
        v /= 10u;
    } while (v && i > 0);
    uart_puts(&b[i]);
}

void uart_put_hex32(uint32_t v)
{
    static const char hx[] = "0123456789abcdef";
    char b[11];
    b[0] = '0';
    b[1] = 'x';
    for (int i = 0; i < 8; i++)
        b[2 + i] = hx[(v >> (28 - 4 * i)) & 0xFu];
    b[10] = 0;
    uart_puts(b);
}
