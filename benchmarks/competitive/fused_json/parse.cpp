#include "simdjson.h"
#include <chrono>
#include <cstdio>
int main(int argc, char **argv) {
    if (argc!=2) return 1;
    simdjson::padded_string data;
    if (simdjson::padded_string::load(argv[1]).get(data)) return 2;
    simdjson::dom::parser parser;
    auto start=std::chrono::steady_clock::now();
    for (int i=0; i<20; ++i) {
        simdjson::dom::element root;
        if (parser.parse(data).get(root)) return 3;
    }
    printf("{\"ns\":%lld,\"isa\":\"%s\"}\n",
           (long long)std::chrono::duration_cast<std::chrono::nanoseconds>(
              std::chrono::steady_clock::now()-start).count()/20,
           simdjson::get_active_implementation()->name().c_str());
}
