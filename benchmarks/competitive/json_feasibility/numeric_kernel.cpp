// Research kernels. The extension's C code owns Python objects and fallback.
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <cfenv>
#include "fast_float/fast_float.h"
#include "dragonbox/dragonbox.h"

#if defined(__x86_64__) && defined(__GNUC__)
#include <immintrin.h>
#endif

extern "C" int epona_el(const char *text, size_t length, double *out) {
    if (!length || std::fegetround() != FE_TONEAREST) return 0;
    const char first = text[0] == '-' && length > 1 ? text[1] : text[0];
    if (!(first == '.' || (first >= '0' && first <= '9'))) return 0;
    const auto end = text + length;
    const auto result = fast_float::from_chars(text, end, *out);
    return result.ec == std::errc{} && result.ptr == end && std::isfinite(*out);
}

static char *append_small(char *end, uint32_t value) {
    do {
        const uint32_t quotient = (uint64_t(value) * 3435973837u) >> 35;
        *--end = char('0' + value - quotient * 10);
        value = quotient;
    } while (value);
    return end;
}

extern "C" size_t epona_reciprocal(uint64_t value, char *out) {
    char digits[20];
    char *end = digits + sizeof(digits);
    while (value >= 1000000000u) {
        // The compiler lowers constant division. The explicit reciprocal is
        // applied to each nine-digit chunk, including zero padding.
        const uint64_t quotient = value / 1000000000u;
        uint32_t chunk = uint32_t(value - quotient * 1000000000u);
        for (int i = 0; i < 9; ++i) {
            const uint32_t next = (uint64_t(chunk) * 3435973837u) >> 35;
            *--end = char('0' + chunk - next * 10);
            chunk = next;
        }
        value = quotient;
    }
    end = append_small(end, uint32_t(value));
    const size_t length = digits + sizeof(digits) - end;
    std::memcpy(out, end, length);
    return length;
}

extern "C" int epona_ifma_available() {
#if defined(__x86_64__) && defined(__GNUC__)
    return __builtin_cpu_supports("avx512ifma") && __builtin_cpu_supports("avx512f");
#else
    return 0;
#endif
}

#if defined(__x86_64__) && defined(__GNUC__)
__attribute__((target("avx512f,avx512ifma")))
static void fixed_eight(uint32_t value, char *out) {
    constexpr uint64_t scale = uint64_t(1) << 52;
    const __m512i inverse = _mm512_setr_epi64(
        scale / 100000000, scale / 10000000, scale / 1000000, scale / 100000,
        scale / 10000, scale / 1000, scale / 100, scale / 10);
    const auto zero = _mm512_setzero_si512();
    // The second IFMA reads only the low 52 bits of each product.
    const auto fraction = _mm512_madd52lo_epu64(zero, inverse, _mm512_set1_epi64(value + 1));
    const auto ascii = _mm512_madd52hi_epu64(_mm512_set1_epi64('0'), fraction, _mm512_set1_epi64(10));
    _mm_storel_epi64(reinterpret_cast<__m128i *>(out), _mm512_cvtepi64_epi8(ascii));
}

__attribute__((target("avx512f,avx512ifma")))
static size_t format_ifma(uint64_t value, char *out) {
    char digits[24];
    char *start = digits + sizeof(digits);
    do {
        const uint64_t quotient = value / 100000000u;
        start -= 8;
        fixed_eight(uint32_t(value - quotient * 100000000u), start);
        value = quotient;
    } while (value);
    while (start < digits + sizeof(digits) - 1 && *start == '0') ++start;
    const size_t length = digits + sizeof(digits) - start;
    std::memcpy(out, start, length);
    return length;
}
#endif

extern "C" size_t epona_simd(uint64_t value, char *out) {
#if defined(__x86_64__) && defined(__GNUC__)
    if (epona_ifma_available()) return format_ifma(value, out);
#endif
    return epona_reciprocal(value, out);
}

extern "C" size_t epona_dragon(double value, char *out) {
    if (!std::isfinite(value)) return 0;
    char *cursor = out;
    if (std::signbit(value)) *cursor++ = '-';
    if (value == 0.0) {
        std::memcpy(cursor, "0.0", 3);
        return cursor + 3 - out;
    }
    const auto decimal = jkj::dragonbox::to_decimal(std::fabs(value));
    char digits[20];
    const int length = int(epona_reciprocal(decimal.significand, digits));
    const int exponent = decimal.exponent + length - 1;
    const int point = exponent + 1;
    if (exponent < -4 || exponent >= 16) {
        *cursor++ = digits[0];
        if (length > 1) {
            *cursor++ = '.';
            std::memcpy(cursor, digits + 1, length - 1);
            cursor += length - 1;
        }
        *cursor++ = 'e';
        *cursor++ = exponent < 0 ? '-' : '+';
        char buffer[3];
        const char *end = buffer + sizeof(buffer);
        const char *start = append_small(buffer + sizeof(buffer), uint32_t(std::abs(exponent)));
        if (end - start == 1) *cursor++ = '0';
        while (start != end) *cursor++ = *start++;
    } else if (point <= 0) {
        *cursor++ = '0';
        *cursor++ = '.';
        for (int i = point; i < 0; ++i) *cursor++ = '0';
        std::memcpy(cursor, digits, length);
        cursor += length;
    } else {
        for (int i = 0; i < point; ++i) *cursor++ = i < length ? digits[i] : '0';
        *cursor++ = '.';
        if (point < length) {
            std::memcpy(cursor, digits + point, length - point);
            cursor += length - point;
        } else {
            *cursor++ = '0';
        }
    }
    return cursor - out;
}
