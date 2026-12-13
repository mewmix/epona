/* Benchmark-only bounded, nonnegative polynomial multiplication. */
#include <stdint.h>
#include <stdlib.h>

#define P 998244353u

static uint32_t mul(uint32_t a, uint32_t b) {
    return (uint32_t)((uint64_t)a * b % P);
}

static uint32_t power(uint32_t base, uint32_t exp) {
    uint32_t value = 1;
    for (; exp; exp >>= 1) {
        if (exp & 1) value = mul(value, base);
        base = mul(base, base);
    }
    return value;
}

static void transform(uint32_t *a, unsigned n, int inverse) {
    for (unsigned i = 1, j = 0; i < n; ++i) {
        unsigned bit = n >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) {
            uint32_t tmp = a[i];
            a[i] = a[j];
            a[j] = tmp;
        }
    }
    for (unsigned len = 2; len <= n; len <<= 1) {
        uint32_t root = power(3, (P - 1) / len);
        if (inverse) root = power(root, P - 2);
        unsigned half = len / 2;
        for (unsigned i = 0; i < n; i += len) {
            uint32_t w = 1;
            for (unsigned j = i; j < i + half; ++j) {
                uint32_t x = a[j], y = mul(a[j + half], w);
                a[j] = x + y >= P ? x + y - P : x + y;
                a[j + half] = x >= y ? x - y : x + P - y;
                w = mul(w, root);
            }
        }
    }
    if (inverse) {
        uint32_t scale = power(n, P - 2);
        for (unsigned i = 0; i < n; ++i) a[i] = mul(a[i], scale);
    }
}

/* Caller supplies two n-byte arrays and a zeroed 2n-element output.
 * For n <= 32768 and entries <= 127, n * 127^2 < P. */
int product(const uint8_t *a, const uint8_t *b, unsigned n,
            uint32_t *restrict out, int ntt) {
    if (!n || n > 32768 || (n & (n - 1))) return -1;
    for (unsigned i = 0; i < n; ++i)
        if (a[i] > 127 || b[i] > 127) return -1;
    if (!ntt) {
        for (unsigned i = 0; i < n; ++i)
            for (unsigned j = 0; j < n; ++j)
                out[i + j] += a[i] * b[j];
        return 0;
    }
    uint32_t *tmp = calloc(2 * n, sizeof(*tmp));
    if (!tmp) return -1;
    for (unsigned i = 0; i < n; ++i) {
        out[i] = a[i];
        tmp[i] = b[i];
    }
    transform(out, 2 * n, 0);
    transform(tmp, 2 * n, 0);
    for (unsigned i = 0; i < 2 * n; ++i) out[i] = mul(out[i], tmp[i]);
    free(tmp);
    transform(out, 2 * n, 1);
    return 0;
}
