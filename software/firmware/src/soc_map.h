/* soc_map.h - address map and clock of the design v2 SoC (hw_fi; also hw_baseline, hw_wdt, hw_floor), Vivado 2025.2.
 *
 * Source of every address: the block design (hardware/scripts/bd/hw_fi_bd.tcl, assign_bd_address) and its resolved
 * hardware description (data/builds/fi/hw_fi.hwh). Peripherals are taken from the platform's xparameters.h where
 * it defines them; the static checks stop the build if that platform was generated from another design (for example the
 * 2024.2 XSA with UART Lite and 8 KB mailboxes).
 *
 * Mailboxes: one 4 KB true-dual-port block RAM per accelerator m_axi port. The CPU reaches port A at the address below
 * (AXI4-Lite controller through the SmartConnect), the accelerator reaches port B at the same address, and each accelerator
 * port reaches ONLY its own mailbox (no crossbar). Every pointer argument of the accelerator therefore points into the
 * mailbox of its bundle (k_dsa.cpp, INTERFACE pragmas).
 */
#ifndef SOC_MAP_H
#define SOC_MAP_H

#include "xparameters.h"

#define MBOX_CTX  0xC0000000u /* gmemctx:  ctx_in                                          */
#define MBOX_M    0xC2000000u /* gmemm:    sign_m_in (sign), mu_orig_in (verify)            */
#define MBOX_OUT  0xC4000000u /* gmemout:  ret_out (sign, 1 byte), ver_out (verify, int32)  */
#define MBOX_PK   0xC6000000u /* gmempk:   pk_in (resident for the session)                 */
#define MBOX_RND  0xC8000000u /* gmemrnd:  rnd_in (32 bytes); persistent scratch at +0xF00   */
#define MBOX_SIG  0xCA000000u /* gmemsign: sign_out (sign), sign_in (verify)                */
#define MBOX_SK   0xCC000000u /* gmemsk:   sk_in (resident for the session)                 */
#define MBOX_SIZE 0x1000u

/* ---- peripherals ------------------------------------------------------------------------------------------------- */
#if defined(XPAR_AXI_UARTLITE_0_BASEADDR) || defined(XPAR_XUARTLITE_0_BASEADDR)
#error "xparameters.h describes a UART Lite: the platform was generated from the old (2024.2) XSA, not from hw_fi"
#endif

#if defined(XPAR_XUARTNS550_0_BASEADDR)
#define UART_BASE XPAR_XUARTNS550_0_BASEADDR
#elif defined(XPAR_AXI_UART16550_0_BASEADDR)
#define UART_BASE XPAR_AXI_UART16550_0_BASEADDR
#else
#error "no AXI UART 16550 in xparameters.h (platform not generated from the design v2 XSA?)"
#endif

/* The accelerator: from xparameters.h when the BSP has its HLS driver, else the block design's address. The firmware does
 * not use the HLS driver (accel.h holds the registers), so a platform without it is fine. */
#if defined(XPAR_MLDSA_ACCELERATOR_2_0_BASEADDR)
#define ACCEL_BASE XPAR_MLDSA_ACCELERATOR_2_0_BASEADDR
#elif defined(XPAR_XMLDSA_ACCELERATOR_0_BASEADDR)
#define ACCEL_BASE XPAR_XMLDSA_ACCELERATOR_0_BASEADDR
#else
#define ACCEL_BASE 0x00010000u
#endif

#if defined(XPAR_XWDTTB_0_BASEADDR)
#define WDT_BASE XPAR_XWDTTB_0_BASEADDR
#elif defined(XPAR_AXI_TIMEBASE_WDT_0_BASEADDR)
#define WDT_BASE XPAR_AXI_TIMEBASE_WDT_0_BASEADDR
#else
#define WDT_BASE 0x41A00000u
#endif

#if defined(XPAR_CPU_CORE_CLOCK_FREQ_HZ)
#define CPU_HZ XPAR_CPU_CORE_CLOCK_FREQ_HZ
#elif defined(XPAR_MICROBLAZE_RISCV_0_CORE_CLOCK_FREQ_HZ)
#define CPU_HZ XPAR_MICROBLAZE_RISCV_0_CORE_CLOCK_FREQ_HZ
#else
#define CPU_HZ 100000000u
#endif

_Static_assert(UART_BASE == 0x44A00000u, "UART 16550 not at 0x44A0_0000: platform and block design differ");
_Static_assert(ACCEL_BASE == 0x00010000u, "accelerator control not at 0x0001_0000: platform and block design differ");
_Static_assert(WDT_BASE == 0x41A00000u, "watchdog not at 0x41A0_0000: platform and block design differ");
_Static_assert(CPU_HZ == 100000000u, "the fabric clock of design v2 is 100 MHz");

/* ---- UART rate ----------------------------------------------------------------------------------------------------
 * The 16550 is clocked by s_axi_aclk (C_HAS_EXTERNAL_XIN = 0, 100 MHz). Baud = clock / (16 x divisor): divisor 5 =
 * 1,250,000 exactly (the host's default). A slower link needs only another UART_BAUD here and the same --baud on the host:
 * 625000 (divisor 10) or 230400 (divisor 27, +0.5 %). */
#define UART_CLK_HZ  100000000u
#define UART_BAUD    1250000u
#define UART_DIVISOR ((UART_CLK_HZ + 8u * UART_BAUD) / (16u * UART_BAUD))
_Static_assert(UART_DIVISOR >= 1u && UART_DIVISOR <= 0xFFFFu, "UART divisor out of range");
_Static_assert((UART_CLK_HZ / (16u * UART_DIVISOR)) * 100u >= UART_BAUD * 98u &&
               (UART_CLK_HZ / (16u * UART_DIVISOR)) * 100u <= UART_BAUD * 102u, "UART_BAUD not reachable within 2 %");

#endif /* SOC_MAP_H */
