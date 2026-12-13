// Standalone reference for the exact 4096-row fixture, no Python integration.
#include "simdjson.h"
#include <chrono>
#include <cstdio>
int main(int argc, char **argv) {
    simdjson::padded_string data;
    if (argc!=2 || simdjson::padded_string::load(argv[1]).get(data)) return 1;
    simdjson::dom::parser parser;
    long long result[128];
    using clock = std::chrono::steady_clock;
    auto start = clock::now();
    long long first = 0;
    for (int k=0;k<5;++k) {
        simdjson::dom::array rows;
        if (parser.parse(data).get_array().get(rows) || rows.size()!=4096) return 2;
        long long sum = 0, square = 0;
        for (auto row : rows) {
            int64_t x;
            if (row["value"].get_int64().get(x) || x < -4096 || x > 4096) return 3;
            sum += x;
            square += x*x;
        }
        for (int q=-64;q<64;++q) result[q+64] = square-2*q*sum+4096*q*q;
        if (!k) first = std::chrono::duration_cast<std::chrono::nanoseconds>(clock::now()-start).count();
    }
    auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(clock::now()-start).count();
    printf("{\"first_ns\":%lld,\"warm_ns\":%lld,\"output\":[",first,(long long)(ns-first)/4);
    for (int i=0;i<128;++i) printf("%s%lld", i?",":"",result[i]);
    puts("]}");
}
