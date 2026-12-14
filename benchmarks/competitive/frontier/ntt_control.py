"""Run with CPython 3.12 and SymPy 1.14.0. Pass the path to control.so."""
import ctypes as c
import json
import os
import random
import sys
import time

from sympy.discrete.convolutions import convolution_int, convolution_ntt

product = c.CDLL(sys.argv[1]).product
product.argtypes = [c.c_char_p, c.c_char_p, c.c_uint, c.POINTER(c.c_uint32), c.c_int]
product.restype = c.c_int


def native(a, b, ntt):
    n = len(a)
    if len(b) != n:
        raise ValueError
    out = (c.c_uint32 * (2 * n))()
    if product(bytes(a), bytes(b), n, out, ntt):
        raise ValueError
    return out[:-1]


def main():
    os.sched_setaffinity(0, {int(os.environ.get('CPU', '1'))})
    rng = random.Random(2887)
    for n in [1, 2, 4, 16, 128, 1024, 32768]:
        a = [127] * n
        assert native(a, a, True) == [127**2 * min(i, 2*n-i) for i in range(1, 2*n)]
    for a in [[], [128], [1, 1, 1], [0] * 65536]:
        try:
            native(a, a, True)
        except ValueError:
            continue
        raise AssertionError('invalid coefficient or size accepted')
    for n in (64, 256, 1024, 2048, 4096, 8192, 16384, 32768):
        methods = {
            'direct': lambda: native(a, b, False),
            'ntt': lambda: native(a, b, True),
            'packed': lambda: convolution_int(a, b),
        }
        if n <= 4096:
            methods['sympy_ntt'] = lambda: convolution_ntt(a, b, 998244353)
        for block in range(5):
            a, b = ([rng.randrange(128) for _ in range(n)] for _ in range(2))
            names = list(methods)
            rng.shuffle(names)
            timings = {}
            expected = None
            for name in names:
                start = time.perf_counter_ns()
                actual = methods[name]()
                timings[name] = time.perf_counter_ns() - start
                if expected is None:
                    expected = actual
                assert actual == expected
            print(json.dumps(dict(n=n, block=block, ns=timings, total=sum(expected))), flush=True)


if __name__ == '__main__':
    main()
