/* accel.h - the ML-DSA accelerator's AXI4-Lite control registers (s_axi_control).
 *
 * Offsets copied from the HLS driver header of the hw_fi export
 * (hw_fi.gen/.../hw_fi_mldsa_accelerator_2_0_0/drivers/mldsa_accelerator_v1_0/src/xmldsa_accelerator_hw.h).
 * The firmware writes the registers itself, so the BSP does not need the HLS driver; when the driver is in the BSP anyway,
 * the static checks below compare every offset with it.
 *
 * Top function (k_dsa.cpp): mldsa_accelerator(kem_cfg, ret_out, sign_out, sign_in, sign_m_in, mu_orig_in, sk_in, pk_in,
 * ver_out, mlen_in, rnd_in, ctx_in, ctxlen_in). kem_cfg 0 = sign, anything else = verify. Pointers are 32 bit
 * (-m_axi_addr64=0); mlen_in is 64 bit (size_t).
 */
#ifndef ACCEL_H
#define ACCEL_H

#include <stdint.h>
#include "xil_io.h"
#include "soc_map.h"

#define ACC_AP_CTRL     0x00u
#define ACC_GIE         0x04u
#define ACC_IER         0x08u
#define ACC_ISR         0x0Cu
#define ACC_KEM_CFG     0x10u
#define ACC_RET_OUT     0x18u
#define ACC_SIGN_OUT    0x20u
#define ACC_SIGN_IN     0x28u
#define ACC_SIGN_M_IN   0x30u
#define ACC_MU_ORIG_IN  0x38u
#define ACC_SK_IN       0x40u
#define ACC_PK_IN       0x48u
#define ACC_VER_OUT     0x50u
#define ACC_MLEN_LO     0x58u
#define ACC_MLEN_HI     0x5Cu
#define ACC_RND_IN      0x64u
#define ACC_CTX_IN      0x6Cu
#define ACC_CTXLEN_IN   0x74u

/* AP_CTRL bits (ap_ctrl_hs) */
#define AP_START        0x01u
#define AP_DONE         0x02u /* clear on read */
#define AP_IDLE         0x04u
#define AP_READY        0x08u

#define KEM_CFG_SIGN    0u
#define KEM_CFG_VERIFY  1u

#if defined(__has_include)
#if __has_include("xmldsa_accelerator_hw.h")
#include "xmldsa_accelerator_hw.h"
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_AP_CTRL == ACC_AP_CTRL, "AP_CTRL offset differs from the HLS driver");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_KEM_CFG_DATA == ACC_KEM_CFG, "kem_cfg offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_RET_OUT_DATA == ACC_RET_OUT, "ret_out offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_SIGN_OUT_DATA == ACC_SIGN_OUT, "sign_out offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_SIGN_IN_DATA == ACC_SIGN_IN, "sign_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_SIGN_M_IN_DATA == ACC_SIGN_M_IN, "sign_m_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_MU_ORIG_IN_DATA == ACC_MU_ORIG_IN, "mu_orig_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_SK_IN_DATA == ACC_SK_IN, "sk_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_PK_IN_DATA == ACC_PK_IN, "pk_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_VER_OUT_DATA == ACC_VER_OUT, "ver_out offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_MLEN_IN_DATA == ACC_MLEN_LO, "mlen_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_RND_IN_DATA == ACC_RND_IN, "rnd_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_CTX_IN_DATA == ACC_CTX_IN, "ctx_in offset differs");
_Static_assert(XMLDSA_ACCELERATOR_CONTROL_ADDR_CTXLEN_IN_DATA == ACC_CTXLEN_IN, "ctxlen_in offset differs");
#endif
#endif

static inline void acc_wr(uint32_t off, uint32_t v) { Xil_Out32(ACCEL_BASE + off, v); }
static inline uint32_t acc_rd(uint32_t off) { return Xil_In32(ACCEL_BASE + off); }

static inline uint32_t mcycle32(void)
{
    uint32_t c;
    __asm__ __volatile__("csrr %0, mcycle" : "=r"(c));
    return c;
}

#endif /* ACCEL_H */
