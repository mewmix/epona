"""Offline width experiment. Reconstruct a square sum using existing i64 snapshots."""
import json
import random
import sys
from time import perf_counter_ns as clock

import epona
from epona.native_loader import core, hook
from eth_abi import encode, decode


def squares(xs):
    return sum(x*x for x in xs)


def columns(xs, bits):
    mask = (1 << 62)-1
    return [[(-1 if x < 0 else 1)*((abs(x) >> shift) & mask) for x in xs]
            for shift in range(0, bits, 62)]


def reconstruct(cols):
    run = core._aggregate_region
    provider = hook._aggregate_provider()
    result = 0
    for i, a in enumerate(cols):
        for j, b in enumerate(cols[:i+1]):
            if i == j:
                term = run(provider, a, (), 8, 20, (0,0,0,1,0,0))
            else:
                term = 2*run(provider, a, (), 8, 28, (0,1,0,0,0,0), b)
            result += term << (62*(i+j))
    return result


def cases():
    rng = random.Random(542)
    types = ["address","uint256"]
    for cap in (10**18, 10**20, 1 << 190):
        # Deterministic transfer data, no RPC. Decode before measuring the reduction.
        raw = [encode(types, ["0x"+"11"*20, cap+i]) for i in range(1024)]
        yield "abi-"+str(cap), [decode(types,b)[1] for b in raw]
    for name in ("u128","i128","u256","i256","u512","i769"):
        signed = name[0] == "i"
        limit = 1 << (int(name[1:])-int(signed))
        low = -limit if signed else 0
        yield name, [low,limit-1,0]+[rng.randrange(low,limit) for _ in range(1021)]


def run():
    for name,xs in cases():
        bits = max(abs(x).bit_length() for x in xs)
        samples = []
        for _ in range(7):
            start = clock()
            expected = squares(xs)
            split = clock()
            cols = columns(xs,bits)
            ready = clock()
            got = reconstruct(cols)
            end = clock()
            assert type(got) is int and got == expected
            samples.append(dict(stock=split-start, prepare=ready-split, native= end-ready,
                                combined=end-split))
        with epona.install(enable_zig_jit=False):
            assert squares(xs) == expected
            hits = (hook.code_stats(squares.__code__) or {}).get("hits",0)
            assert hits == int(bits <= 63)
        yield dict(name=name, bits=bits, n=len(xs), output_bits=got.bit_length(),
                   signed_bound=2*bits+(len(xs)-1).bit_length()+1, hits=hits, samples_ns=samples)


if __name__ == "__main__":
    print(json.dumps(dict(version=sys.version, rows=list(run()))))
