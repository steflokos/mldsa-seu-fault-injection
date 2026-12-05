/* mldsa_params.h - ML-DSA-44 sizes (FIPS 204) and the accelerator's input bounds. */
#ifndef MLDSA_PARAMS_H
#define MLDSA_PARAMS_H

#define CRYPTO_PUBLICKEYBYTES 1312u
#define CRYPTO_SECRETKEYBYTES 2560u
#define SIZESIGN              2420u
#define RNDBYTES              32u

/* Bounds of the accelerator's m_axi depths (k_dsa.cpp): sign_m_in / mu_orig_in 1024, ctx_in 255. */
#define MAX_MLEN              1024u
#define MAX_CTXLEN            255u

#endif /* MLDSA_PARAMS_H */
