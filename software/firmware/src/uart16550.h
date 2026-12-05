/* uart16550.h - polled driver for the AXI UART 16550 (axi_uart16550_0), 8N1 at UART_BAUD (soc_map.h).
 *
 * The 16550's registers start at +0x1000 of its AXI window, 4 bytes apart (PG143). Nothing is sent before uart_init() has
 * set the divisor: call it first in main(). Every wait loop kicks the watchdog (a no-op until it is armed).
 *
 * During a burst the firmware sends NOTHING: the host stops the fabric clock at a random moment, and a 16550 frozen in the
 * middle of a character holds TX at that bit's level for the whole stop, which the host sees as a break. So a burst starts
 * only after uart_drain() has seen the transmitter empty.
 */
#ifndef UART16550_H
#define UART16550_H

#include <stddef.h>
#include <stdint.h>

void uart_init(void);

/* 1 if a received byte is waiting. */
int uart_rx_ready(void);

/* Wait (unbounded, watchdog fed) for one byte. */
uint8_t uart_getc(void);

/* Wait at most `timeout_cycles` mcycle counts for one byte; 1 = got it, 0 = timeout. */
int uart_getc_timed(uint8_t *b, uint32_t timeout_cycles);

/* Send bytes; refills the 16-byte FIFO whenever it is empty, so the line runs gapless. */
void uart_write(const uint8_t *p, size_t n);

/* Wait until the transmitter (FIFO and shift register) is empty. */
void uart_drain(void);

/* Text helpers for the boot lines (no xil_printf, so no dependency on the BSP's stdout). */
void uart_puts(const char *s);
void uart_put_u32(uint32_t v);
void uart_put_hex32(uint32_t v);

#endif /* UART16550_H */
