/* workload.c - see workload.h. */
#include "workload.h"

#include <string.h>

#include "accel.h"
#include "mbox.h"
#include "mldsa_params.h"
#include "persist.h"
#include "proto.h"
#include "wdt.h"
#include "xil_io.h"

#define SIG_WORDS       (SIZESIGN / 4u)
#define WDT_KICK_CYCLES (1u << 20) /* ~10.5 ms: inside the watchdog's ~21 ms first expiry */

_Static_assert(SIZESIGN % 4u == 0u, "the signature is handled as whole words");
_Static_assert(CRYPTO_SECRETKEYBYTES % 4u == 0u && CRYPTO_PUBLICKEYBYTES % 4u == 0u, "keys are handled as whole words");
_Static_assert(CRYPTO_SECRETKEYBYTES <= MBOX_SIZE && SIZESIGN <= MBOX_SIZE && MAX_MLEN <= MBOX_SIZE, "mailbox too small");
_Static_assert(MAX_OPS % 8u == 0u && MAX_OPS / 8u == 32u, "the report bitmap is 32 bytes");

typedef struct {
    uint16_t mlen;
    uint8_t  ctxlen;
    uint8_t  exp_ret;          /* expected ret_out byte of a correct signing (normally 0) */
    uint16_t neg_off;          /* byte offset of the word flipped for N (multiple of 4) */
    uint16_t rsv;
    uint32_t neg_mask;
    int32_t  exp_neg;          /* expected reject code of N (0: any of -1, -2, -3) */
    uint32_t crc;              /* CRC-32 of the LOAD_VEC payload */
    uint32_t rnd[RNDBYTES / 4u];
    uint32_t ctx[64];
    uint32_t msg[MAX_MLEN / 4u];
    uint32_t sig[SIG_WORDS];
} vec_t;

typedef struct {
    uint32_t burst_id;
    uint16_t rounds;
    uint8_t  vec_mask;
    uint8_t  op_mask;
    uint8_t  flags;
    uint16_t n_ops;
    uint32_t to_sign;
    uint32_t to_ver;
} burst_cfg_t;

typedef struct {
    uint8_t     code;
    int32_t     value;
    uint32_t    cycles;
    mbox_diff_t d;
    uint32_t    sig_crc;
} op_res_t;

volatile uint32_t wl_bus_faults;

static vec_t       g_vec[VEC_SLOTS];
static uint8_t     g_vec_mask;
static uint8_t     g_keys;
static uint32_t    g_sk_crc, g_pk_crc;
static int         g_staged = -1;     /* vector whose msg / ctx / rnd are in the mailboxes */
static int         g_sig_golden = -1; /* vector whose expected signature MBOX_SIG holds */
static burst_cfg_t g_cfg;
static uint32_t    g_report_words[(REPORT_MAX + 3u) / 4u];
#define g_report ((uint8_t *)g_report_words)
static uint16_t    g_report_len;
static uint32_t    g_capture_words[1u + SIG_WORDS]; /* op u16 | vec u8 | 0, then the signature */
static int         g_have_capture;
static uint32_t    g_n_bursts, g_n_ops, g_n_fail, g_n_timeouts;

void wl_init(void)
{
    memset(g_vec, 0, sizeof g_vec);
    g_vec_mask = 0;
    g_keys = 0;
    g_staged = g_sig_golden = -1;
    g_report_len = 0;
    g_have_capture = 0;
}

int wl_accel_idle(void) { return (acc_rd(ACC_AP_CTRL) & AP_IDLE) != 0u; }

static void invalidate_staging(void) { g_staged = g_sig_golden = -1; }

/* ---- the accelerator ------------------------------------------------------------------------------------------------ */

/* Every argument register, every op, as a driver call would write them. Pointers not used by the mode still point into
 * their own mailbox. */
static void set_args(uint32_t kem, uint32_t mlen, uint32_t ctxlen)
{
    acc_wr(ACC_KEM_CFG, kem);
    acc_wr(ACC_RET_OUT, MBOX_OUT);
    acc_wr(ACC_SIGN_OUT, MBOX_SIG);
    acc_wr(ACC_SIGN_IN, MBOX_SIG);
    acc_wr(ACC_SIGN_M_IN, MBOX_M);
    acc_wr(ACC_MU_ORIG_IN, MBOX_M);
    acc_wr(ACC_SK_IN, MBOX_SK);
    acc_wr(ACC_PK_IN, MBOX_PK);
    acc_wr(ACC_VER_OUT, MBOX_OUT);
    acc_wr(ACC_MLEN_LO, mlen);
    acc_wr(ACC_MLEN_HI, 0u);
    acc_wr(ACC_RND_IN, MBOX_RND);
    acc_wr(ACC_CTX_IN, MBOX_CTX);
    acc_wr(ACC_CTXLEN_IN, ctxlen);
}

/* Start and poll ap_done with an mcycle timeout. The watchdog is kicked every ~10 ms inside the poll, so a slow but
 * finishing op never trips it; a bus read that never returns (a wedged control slave) stops the kicks and the watchdog
 * resets the SoC. The host's clock stop freezes mcycle too, so a freeze never counts against the timeout. */
static uint8_t accel_run(uint32_t timeout, uint32_t *cycles)
{
    if ((acc_rd(ACC_AP_CTRL) & AP_IDLE) == 0u) {
        *cycles = 0;
        return C_NOT_IDLE;
    }
    uint32_t t0 = mcycle32(), kick = t0;
    acc_wr(ACC_AP_CTRL, AP_START);
    for (;;) {
        uint32_t c = acc_rd(ACC_AP_CTRL);
        uint32_t now = mcycle32();
        if (c & AP_DONE) {
            *cycles = now - t0;
            return C_OK;
        }
        if ((uint32_t)(now - t0) > timeout) {
            *cycles = now - t0;
            return C_TIMEOUT;
        }
        if ((uint32_t)(now - kick) > WDT_KICK_CYCLES) {
            wdt_kick();
            kick = now;
        }
    }
}

/* ---- loading ----------------------------------------------------------------------------------------------------- */

uint8_t wl_load_key(int is_sk, const uint8_t *p, uint16_t len, uint32_t *crc)
{
    uint32_t want = is_sk ? CRYPTO_SECRETKEYBYTES : CRYPTO_PUBLICKEYBYTES;
    uint32_t base = is_sk ? MBOX_SK : MBOX_PK;
    if (len != want)
        return NAK_BAD_LEN;
    mbox_put_bytes(base, p, len);
    /* The CRC of what the mailbox holds now (read back), not of the received bytes: a write that did not land shows here. */
    uint32_t c = mbox_crc32(base, want);
    if (is_sk) {
        g_sk_crc = c;
        g_keys |= 0x1u;
    } else {
        g_pk_crc = c;
        g_keys |= 0x2u;
    }
    *crc = c;
    return 0;
}

/* LOAD_VEC payload:
 *   0 slot u8 | 1 rsv u8 | 2 mlen u16 | 4 ctxlen u8 | 5 exp_ret u8 | 6 neg_off u16 | 8 neg_mask u32 | 12 exp_neg i32 |
 *   16 rnd[32] | 48 ctx[ctxlen] | msg[mlen] | sig[2420]                                                                */
uint8_t wl_load_vec(const uint8_t *p, uint16_t len, uint8_t *slot, uint32_t *crc)
{
    if (len < 48u)
        return NAK_BAD_LEN;
    uint8_t s = p[0];
    uint16_t mlen = rd16(p + 2);
    uint8_t ctxlen = p[4];
    uint16_t neg_off = rd16(p + 6);
    uint32_t neg_mask = rd32(p + 8);
    if (s >= VEC_SLOTS || mlen == 0u || mlen > MAX_MLEN || (neg_off & 3u) || neg_off >= SIZESIGN || neg_mask == 0u ||
        (uint32_t)len != 48u + ctxlen + mlen + SIZESIGN)
        return NAK_BAD_ARG;
    vec_t *v = &g_vec[s];
    memset(v, 0, sizeof *v);
    v->mlen = mlen;
    v->ctxlen = ctxlen;
    v->exp_ret = p[5];
    v->neg_off = neg_off;
    v->neg_mask = neg_mask;
    v->exp_neg = (int32_t)rd32(p + 12);
    memcpy(v->rnd, p + 16, RNDBYTES);
    memcpy(v->ctx, p + 48, ctxlen);
    memcpy(v->msg, p + 48 + ctxlen, mlen);
    memcpy(v->sig, p + 48 + ctxlen + mlen, SIZESIGN);
    v->crc = crc32(p, len);
    g_vec_mask |= (uint8_t)(1u << s);
    invalidate_staging();
    *slot = s;
    *crc = v->crc;
    return 0;
}

/* ---- the ops ------------------------------------------------------------------------------------------------------ */

static void stage_inputs(int vi)
{
    const vec_t *v = &g_vec[vi];
    mbox_put_words(MBOX_M, v->msg, (v->mlen + 3u) / 4u);
    if (v->ctxlen)
        mbox_put_words(MBOX_CTX, v->ctx, (v->ctxlen + 3u) / 4u);
    mbox_put_words(MBOX_RND, v->rnd, RNDBYTES / 4u);
    g_staged = vi;
}

static void stage_sig(int vi)
{
    mbox_put_words(MBOX_SIG, g_vec[vi].sig, SIG_WORDS);
    g_sig_golden = vi;
}

static void op_sign(int vi, int strict, uint32_t timeout, op_res_t *r)
{
    const vec_t *v = &g_vec[vi];
    if (strict || g_staged != vi)
        stage_inputs(vi);
    g_sig_golden = -1;
    mbox_fill(MBOX_SIG, OUT_FILL_WORD, SIG_WORDS);
    Xil_Out32(MBOX_OUT, OUT_FILL_WORD);
    set_args(KEM_CFG_SIGN, v->mlen, v->ctxlen);
    r->code = accel_run(timeout, &r->cycles);
    if (r->code != C_OK)
        return;
    uint32_t ret = Xil_In32(MBOX_OUT) & 0xFFu; /* k_sign writes only ret_out[0] */
    r->value = (int32_t)ret;
    if (mbox_compare(MBOX_SIG, v->sig, SIG_WORDS, &r->d)) {
        r->code = r->d.all_fill ? C_SIG_NOWRITE : C_SIG_WRONG;
        r->sig_crc = mbox_crc32(MBOX_SIG, SIZESIGN);
        return;
    }
    g_sig_golden = vi;
    if (ret == (OUT_FILL_WORD & 0xFFu))
        r->code = C_RET_NOWRITE;
    else if (ret != v->exp_ret)
        r->code = C_RET_FLAG;
}

static int is_reject(int32_t ver) { return ver == -1 || ver == -2 || ver == -3; }

static void op_verify(int vi, int neg, int strict, uint32_t timeout, op_res_t *r)
{
    const vec_t *v = &g_vec[vi];
    if (strict || g_staged != vi)
        stage_inputs(vi);
    if (strict || g_sig_golden != vi)
        stage_sig(vi);
    uint32_t woff = v->neg_off;
    if (neg)
        Xil_Out32(MBOX_SIG + woff, v->sig[woff / 4u] ^ v->neg_mask);
    Xil_Out32(MBOX_OUT, OUT_FILL_WORD);
    set_args(KEM_CFG_VERIFY, v->mlen, v->ctxlen);
    r->code = accel_run(timeout, &r->cycles);
    if (neg)
        Xil_Out32(MBOX_SIG + woff, v->sig[woff / 4u]); /* restore from local memory */
    if (r->code != C_OK) {
        g_sig_golden = -1;
        return;
    }
    int32_t ver = (int32_t)Xil_In32(MBOX_OUT);
    r->value = ver;
    if (!neg) {
        if (ver == 0)
            r->code = C_OK;
        else if (is_reject(ver))
            r->code = C_VER_FALSE_REJECT;
        else
            r->code = ((uint32_t)ver == OUT_FILL_WORD) ? C_VER_NOWRITE : C_VER_BADCODE;
    } else {
        if (ver == 0)
            r->code = C_VER_FALSE_ACCEPT;
        else if (is_reject(ver))
            r->code = (v->exp_neg != 0 && ver != v->exp_neg) ? C_REJECT_CODE_CHANGED : C_OK;
        else
            r->code = ((uint32_t)ver == OUT_FILL_WORD) ? C_VER_NOWRITE : C_VER_BADCODE;
    }
    if (r->code != C_OK && r->code != C_REJECT_CODE_CHANGED)
        g_sig_golden = -1;
}

/* ---- bursts -------------------------------------------------------------------------------------------------------- */

static unsigned popcount8(uint8_t x)
{
    unsigned n = 0;
    for (; x; x &= (uint8_t)(x - 1u))
        n++;
    return n;
}

/* BURST payload: 0 burst_id u32 | 4 rounds u16 | 6 vec_mask u8 | 7 op_mask u8 (1 S, 2 V, 4 N) | 8 flags u8 | 9 rsv u8 |
 *                10 rsv u16 | 12 timeout_sign u32 (0: default) | 16 timeout_verify u32 (0: default)                      */
uint8_t wl_burst_prepare(const uint8_t *p, uint16_t len, uint32_t *burst_id, uint16_t *n_ops)
{
    if (len != 20u)
        return NAK_BAD_LEN;
    burst_cfg_t c;
    c.burst_id = rd32(p);
    c.rounds = rd16(p + 4);
    c.vec_mask = p[6];
    c.op_mask = p[7] & 0x7u;
    c.flags = p[8];
    c.to_sign = rd32(p + 12) ? rd32(p + 12) : DEFAULT_TIMEOUT_SIGN;
    c.to_ver = rd32(p + 16) ? rd32(p + 16) : DEFAULT_TIMEOUT_VERIFY;
    if (c.vec_mask == 0u || (c.vec_mask & (uint8_t)~g_vec_mask) || c.op_mask == 0u)
        return NAK_NOT_READY;
    if ((c.op_mask & 0x1u) && !(g_keys & 0x1u))
        return NAK_NOT_READY;
    if ((c.op_mask & 0x6u) && !(g_keys & 0x2u))
        return NAK_NOT_READY;
    uint32_t n = (uint32_t)c.rounds * popcount8(c.vec_mask) * popcount8(c.op_mask);
    if (n == 0u || n > MAX_OPS)
        return NAK_BAD_ARG;
    if (!wl_accel_idle())
        return NAK_BUSY;
    c.n_ops = (uint16_t)n;
    g_cfg = c;
    *burst_id = c.burst_id;
    *n_ops = c.n_ops;
    return 0;
}

void wl_burst_run(void)
{
    const burst_cfg_t *c = &g_cfg;
    uint8_t *R = g_report;
    memset(R, 0, REPORT_HDR);
    uint8_t *bitmap = R + 48;
    uint16_t n_done = 0, n_ok = 0, n_note = 0, flags = 0, ffirst = 0xFFFFu, flast = 0xFFFFu, cap_op = 0xFFFFu;
    uint32_t busy = 0, smin = 0xFFFFFFFFu, smax = 0, vmin = 0xFFFFFFFFu, vmax = 0;
    uint8_t nrec = 0;
    uint32_t bus0 = wl_bus_faults;
    int strict = (c->flags & BF_STRICT) != 0;
    if (c->flags & BF_CAPTURE)
        g_have_capture = 0;

    p_wr(P_BURST_ID, c->burst_id);
    p_wr(P_OP, 0u);
    p_wr(P_STATE, ST_BURST);
    uint32_t t0 = mcycle32();
    uint16_t op = 0;

    for (uint16_t rnd = 0; rnd < c->rounds; rnd++) {
        for (int vi = 0; vi < (int)VEC_SLOTS; vi++) {
            if (!(c->vec_mask & (1u << vi)))
                continue;
            for (int k = K_SIGN; k <= K_NEG; k++) {
                if (!(c->op_mask & (1u << k)))
                    continue;
                p_wr(P_OP, op);
                op_res_t r;
                memset(&r, 0, sizeof r);
                r.d.first = 0xFFFFu;
                if (k == K_SIGN)
                    op_sign(vi, strict, c->to_sign, &r);
                else
                    op_verify(vi, k == K_NEG, strict, c->to_ver, &r);
                n_done++;
                if (r.code != C_TIMEOUT && r.code != C_NOT_IDLE) {
                    busy += r.cycles;
                    if (k == K_SIGN) {
                        smin = r.cycles < smin ? r.cycles : smin;
                        smax = r.cycles > smax ? r.cycles : smax;
                    } else {
                        vmin = r.cycles < vmin ? r.cycles : vmin;
                        vmax = r.cycles > vmax ? r.cycles : vmax;
                    }
                }
                if (r.code == C_OK) {
                    n_ok++;
                } else {
                    if (r.code == C_REJECT_CODE_CHANGED) {
                        n_ok++;
                        n_note++;
                    } else {
                        bitmap[op >> 3] |= (uint8_t)(1u << (op & 7u));
                        if (ffirst == 0xFFFFu)
                            ffirst = op;
                        flast = op;
                        if (r.code == C_SIG_WRONG && (c->flags & BF_CAPTURE) && !g_have_capture) {
                            uint8_t *cb = (uint8_t *)g_capture_words;
                            wr16(cb, op);
                            cb[2] = (uint8_t)vi;
                            cb[3] = 0;
                            for (uint32_t i = 0; i < SIG_WORDS; i++)
                                g_capture_words[1u + i] = Xil_In32(MBOX_SIG + 4u * i);
                            g_have_capture = 1;
                            cap_op = op;
                        }
                    }
                    if (nrec < MAX_REC) {
                        uint8_t *q = R + REPORT_HDR + (uint32_t)nrec * REPORT_REC;
                        wr16(q + 0, op);
                        q[2] = (uint8_t)vi;
                        q[3] = (uint8_t)k;
                        q[4] = r.code;
                        q[5] = 0;
                        wr16(q + 6, r.d.ndiff);
                        wr32(q + 8, (uint32_t)r.value);
                        wr32(q + 12, r.cycles);
                        wr16(q + 16, r.d.first);
                        wr16(q + 18, r.d.last);
                        wr32(q + 20, r.sig_crc);
                        nrec++;
                    }
                    if (r.code == C_TIMEOUT || r.code == C_NOT_IDLE) {
                        flags |= RF_HANG | RF_ABORTED;
                        g_n_timeouts++;
                        goto done;
                    }
                }
                op++;
            }
        }
    }
done:;
    uint32_t total = mcycle32() - t0;
    if (!(c->flags & BF_NO_KEYCHK)) {
        if ((g_keys & 0x1u) && mbox_crc32(MBOX_SK, CRYPTO_SECRETKEYBYTES) != g_sk_crc)
            flags |= RF_SK_CORRUPT;
        if ((g_keys & 0x2u) && mbox_crc32(MBOX_PK, CRYPTO_PUBLICKEYBYTES) != g_pk_crc)
            flags |= RF_PK_CORRUPT;
    }
    if (wl_bus_faults != bus0)
        flags |= RF_BUSFAULT;
    p_wr(P_STATE, ST_IDLE);

    uint16_t n_fail = (uint16_t)(n_done - n_ok);
    wr32(R + 0, c->burst_id);
    wr16(R + 4, c->n_ops);
    wr16(R + 6, n_done);
    wr16(R + 8, n_ok);
    wr16(R + 10, n_fail);
    wr16(R + 12, n_note);
    wr16(R + 14, flags);
    wr32(R + 16, total);
    wr32(R + 20, busy);
    wr32(R + 24, smin == 0xFFFFFFFFu ? 0u : smin);
    wr32(R + 28, smax);
    wr32(R + 32, vmin == 0xFFFFFFFFu ? 0u : vmin);
    wr32(R + 36, vmax);
    wr16(R + 40, ffirst);
    wr16(R + 42, flast);
    wr16(R + 44, cap_op);
    R[46] = nrec;
    R[47] = 0;
    g_report_len = (uint16_t)(REPORT_HDR + (uint32_t)nrec * REPORT_REC);

    g_n_bursts++;
    g_n_ops += n_done;
    g_n_fail += n_fail;
}

const uint8_t *wl_report(uint16_t *len)
{
    *len = g_report_len;
    return g_report_len ? g_report : 0;
}

const uint8_t *wl_capture(uint16_t *len)
{
    *len = (uint16_t)(4u + SIZESIGN);
    return g_have_capture ? (const uint8_t *)g_capture_words : 0;
}

/* ---- single operations (arbitrary inputs, full output) ------------------------------------------------------------- */

/* SIGN payload: 0 mlen u16 | 2 ctxlen u8 | 3 rsv u8 | 4 rnd[32] | 36 ctx[ctxlen] | msg[mlen]
 * RSP_SIG:      0 ret u32 | 4 cycles u32 | 8 status u8 (1 timeout / not idle, 4 bus fault) | 9 rsv | 10 siglen u16 | sig */
uint8_t wl_single_sign(const uint8_t *p, uint16_t len, uint8_t *resp, uint16_t *rlen)
{
    if (!(g_keys & 0x1u))
        return NAK_NOT_READY;
    if (len < 36u)
        return NAK_BAD_LEN;
    uint16_t mlen = rd16(p);
    uint8_t ctxlen = p[2];
    if (mlen == 0u || mlen > MAX_MLEN || (uint32_t)len != 36u + ctxlen + mlen)
        return NAK_BAD_ARG;
    if (!wl_accel_idle())
        return NAK_BUSY;
    invalidate_staging();
    mbox_put_bytes(MBOX_M, p + 36 + ctxlen, mlen);
    if (ctxlen)
        mbox_put_bytes(MBOX_CTX, p + 36, ctxlen);
    mbox_put_bytes(MBOX_RND, p + 4, RNDBYTES);
    mbox_fill(MBOX_SIG, OUT_FILL_WORD, SIG_WORDS);
    Xil_Out32(MBOX_OUT, OUT_FILL_WORD);
    set_args(KEM_CFG_SIGN, mlen, ctxlen);
    uint32_t bus0 = wl_bus_faults, cyc;
    p_wr(P_STATE, ST_SINGLE);
    uint8_t code = accel_run(DEFAULT_TIMEOUT_SIGN, &cyc);
    p_wr(P_STATE, ST_IDLE);
    if (code != C_OK)
        g_n_timeouts++;
    wr32(resp + 0, Xil_In32(MBOX_OUT) & 0xFFu);
    wr32(resp + 4, cyc);
    resp[8] = (uint8_t)((code != C_OK ? 0x1u : 0u) | (wl_bus_faults != bus0 ? 0x4u : 0u));
    resp[9] = 0;
    wr16(resp + 10, SIZESIGN);
    mbox_get_bytes(MBOX_SIG, resp + 12, SIZESIGN);
    *rlen = (uint16_t)(12u + SIZESIGN);
    g_n_ops++;
    return 0;
}

/* VERIFY payload: 0 mlen u16 | 2 ctxlen u8 | 3 rsv u8 | 4 siglen u16 | 6 rsv u16 | 8 ctx | sig | msg
 * RSP_VER:        0 ver i32 | 4 cycles u32 | 8 status u8 | 9 rsv[3]                                    */
uint8_t wl_single_verify(const uint8_t *p, uint16_t len, uint8_t *resp, uint16_t *rlen)
{
    if (!(g_keys & 0x2u))
        return NAK_NOT_READY;
    if (len < 8u)
        return NAK_BAD_LEN;
    uint16_t mlen = rd16(p);
    uint8_t ctxlen = p[2];
    uint16_t siglen = rd16(p + 4);
    if (mlen == 0u || mlen > MAX_MLEN || siglen != SIZESIGN || (uint32_t)len != 8u + ctxlen + siglen + mlen)
        return NAK_BAD_ARG;
    if (!wl_accel_idle())
        return NAK_BUSY;
    invalidate_staging();
    const uint8_t *ctx = p + 8, *sig = ctx + ctxlen, *msg = sig + siglen;
    mbox_put_bytes(MBOX_SIG, sig, siglen);
    mbox_put_bytes(MBOX_M, msg, mlen);
    if (ctxlen)
        mbox_put_bytes(MBOX_CTX, ctx, ctxlen);
    Xil_Out32(MBOX_OUT, OUT_FILL_WORD);
    set_args(KEM_CFG_VERIFY, mlen, ctxlen);
    uint32_t bus0 = wl_bus_faults, cyc;
    p_wr(P_STATE, ST_SINGLE);
    uint8_t code = accel_run(DEFAULT_TIMEOUT_VERIFY, &cyc);
    p_wr(P_STATE, ST_IDLE);
    if (code != C_OK)
        g_n_timeouts++;
    wr32(resp + 0, Xil_In32(MBOX_OUT));
    wr32(resp + 4, cyc);
    resp[8] = (uint8_t)((code != C_OK ? 0x1u : 0u) | (wl_bus_faults != bus0 ? 0x4u : 0u));
    resp[9] = resp[10] = resp[11] = 0;
    *rlen = 12u;
    g_n_ops++;
    return 0;
}

/* ---- accessors ----------------------------------------------------------------------------------------------------- */

uint8_t wl_keys(void) { return g_keys; }
uint8_t wl_vec_mask(void) { return g_vec_mask; }
uint32_t wl_sk_crc(void) { return g_sk_crc; }
uint32_t wl_pk_crc(void) { return g_pk_crc; }
uint32_t wl_vec_crc(unsigned slot) { return slot < VEC_SLOTS && (g_vec_mask & (1u << slot)) ? g_vec[slot].crc : 0u; }

void wl_counters(uint32_t out[5])
{
    out[0] = g_n_bursts;
    out[1] = g_n_ops;
    out[2] = g_n_fail;
    out[3] = g_n_timeouts;
    out[4] = wl_bus_faults;
}
