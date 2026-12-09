// Category C. The ACL v1.5.1 return is interpreted only on the common exact
// signed-64-bit result domain. The checksum itself is modulo 2^64.
#include <atcoder/math>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <limits>
#include <string>

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    const auto size = std::stoull(argv[1]);
    const auto calls = std::stoull(argv[2]);
    if (size >= std::numeric_limits<std::uint32_t>::max() || calls == 0) return 2;

    std::uint64_t checksum = 0;
    const auto start = std::chrono::steady_clock::now();
    for (std::uint64_t i = 0; i < calls; ++i) {
        long long count = size + (i & 1);
        asm volatile("" : "+r"(count));
        checksum += atcoder::floor_sum(count, 1346269, 832040, -237) + 21;
    }
    const auto elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now() - start).count();
    std::cout << "{\"calls\":" << calls << ",\"elapsed_ns\":" << elapsed
              << ",\"checksum\":\"" << checksum << "\"}\n";
}
