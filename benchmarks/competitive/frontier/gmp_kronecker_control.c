/* Native C GMP Kronecker substitution control for Campaign A comparison.
 * Packs signed 64-bit integer polynomials into mpz_t integers at power-of-2
 * bit-width W (byte-aligned), multiplies via mpz_mul (GMP Karatsuba/Toom/FFT),
 * and unpacks exact signed i64/i128/i256 coefficients.
 */
#include <gmp.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static int pack_mpz(const int64_t *a, size_t n, size_t w_bytes, mpz_t out) {
    int lead = 0;
    for (size_t i = n; i > 0; i--) {
        if (a[i - 1] != 0) {
            lead = (a[i - 1] < 0) ? -1 : 1;
            break;
        }
    }
    if (lead == 0) {
        mpz_set_ui(out, 0);
        return 0;
    }
    uint8_t *buf = (uint8_t *)calloc(n, w_bytes);
    if (!buf) return 0;

    __int128 base = ((__int128)1) << (w_bytes * 8);
    __int128 borrow = 0;
    for (size_t i = 0; i < n; i++) {
        __int128 val = (__int128)a[i] * lead - borrow;
        if (val < 0) {
            val += base;
            borrow = 1;
        } else {
            borrow = 0;
        }
        unsigned __int128 u = (unsigned __int128)val;
        uint8_t *dst = buf + i * w_bytes;
        for (size_t b = 0; b < w_bytes; b++) {
            dst[b] = (uint8_t)(u & 0xffu);
            u >>= 8;
        }
    }
    mpz_import(out, n * w_bytes, -1, 1, 0, 0, buf);
    free(buf);
    return lead;
}

int gmp_kronecker_convolve_i64(
    const int64_t *a, size_t na,
    const int64_t *b, size_t nb,
    int64_t *out, size_t out_len
) {
    if (na == 0 || nb == 0 || out_len == 0) return -1;
    uint64_t max_a = 0, max_b = 0;
    int has_neg = 0;
    for (size_t i = 0; i < na; i++) {
        if (a[i] < 0) has_neg = 1;
        uint64_t m = (a[i] < 0) ? (uint64_t)(-(__int128)a[i]) : (uint64_t)a[i];
        if (m > max_a) max_a = m;
    }
    for (size_t i = 0; i < nb; i++) {
        if (b[i] < 0) has_neg = 1;
        uint64_t m = (b[i] < 0) ? (uint64_t)(-(__int128)b[i]) : (uint64_t)b[i];
        if (m > max_b) max_b = m;
    }
    if (max_a == 0 || max_b == 0) {
        memset(out, 0, out_len * sizeof(int64_t));
        return 0;
    }
    size_t k = (na < nb) ? na : nb;
    unsigned __int128 bound = (unsigned __int128)k * max_a * max_b;
    unsigned __int128 thresh = has_neg ? (bound * 2 + 1) : (bound + 1);
    size_t bits = 0;
    while (thresh > 0) { thresh >>= 1; bits++; }
    size_t w_bytes = (bits + 7) / 8;
    if (w_bytes == 0) w_bytes = 1;
    if (w_bytes > 15) return -2;

    mpz_t pa, pb, prod;
    mpz_init(pa); mpz_init(pb); mpz_init(prod);
    int sa = pack_mpz(a, na, w_bytes, pa);
    int sb = pack_mpz(b, nb, w_bytes, pb);
    mpz_mul(prod, pa, pb);

    size_t full_len = na + nb - 1;
    size_t buf_bytes = (full_len + 2) * w_bytes;
    uint8_t *raw = (uint8_t *)calloc(buf_bytes, 1);
    if (!raw) { mpz_clear(pa); mpz_clear(pb); mpz_clear(prod); return -3; }
    size_t count = 0;
    mpz_export(raw, &count, -1, 1, 0, 0, prod);

    int mul = sa * sb;
    unsigned __int128 base = ((unsigned __int128)1) << (w_bytes * 8);
    unsigned __int128 half = ((unsigned __int128)1) << (w_bytes * 8 - 1);
    unsigned __int128 borrow = 0;

    memset(out, 0, out_len * sizeof(int64_t));
    size_t limit = (full_len < out_len) ? full_len : out_len;
    for (size_t i = 0; i < limit; i++) {
        const uint8_t *src = raw + i * w_bytes;
        unsigned __int128 c = 0;
        for (size_t j = w_bytes; j > 0; j--) {
            c = (c << 8) | src[j - 1];
        }
        c += borrow;
        __int128 signed_val;
        if (has_neg && c >= half) {
            borrow = 1;
            signed_val = -((__int128)(base - c));
        } else if (c >= base) {
            borrow = 1;
            signed_val = (__int128)(c - base);
        } else {
            borrow = 0;
            signed_val = (__int128)c;
        }
        out[i] = (int64_t)(signed_val * mul);
    }

    free(raw);
    mpz_clear(pa); mpz_clear(pb); mpz_clear(prod);
    return 0;
}
