"""Equivalent integer operations with and without library conversion costs."""

import argparse
import functools
import json
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

import flint
import gmpy2

from baseline import median_ratio


WIDTHS = (8, 16, 64, 128, 256, 1024, 4096, 16384)
OPERATIONS = ("divmod", "gcd", "isqrt", "powmod", "inverse")
ENGINES = ("cpython", "gmpy2-resident", "flint-resident", "gmpy2-converted", "flint-converted")


def integer_inputs(bits, distribution):
    rng = random.Random(105013 + bits)
    left = (1 << (bits - 1)) | rng.getrandbits(bits - 1) | 1
    right = int(left + 2) if distribution == "nearby" else ((1 << (bits - 1)) | rng.getrandbits(bits - 1) | 1)
    return left, right


def canonical(value):
    if isinstance(value, tuple):
        return tuple(map(int, value))
    return int(value)


def bind(operation, bits, distribution, engine):
    left, right = integer_inputs(bits, distribution)
    if operation == "divmod":
        if distribution == "nearby":
            right = -right
        else:
            left *= -1
        operands = (left, right)
        functions = (divmod, divmod, divmod)
    elif operation == "gcd":
        operands = (left, right)
        functions = (math.gcd, gmpy2.gcd, flint.fmpz.gcd)
    elif operation == "isqrt":
        operands = (left,)
        functions = (math.isqrt, gmpy2.isqrt, flint.fmpz.isqrt)
    else:
        # A fixed public exponent keeps operand width as the varied parameter.
        # The inverse inputs are coprime for every implementation.
        while math.gcd(left, right) != 1:
            left += 1
        operands = (left, right)
        if operation == "powmod":
            functions = (
                lambda a, m: pow(a, 65537, m),
                lambda a, m: gmpy2.powmod(a, 65537, m),
                lambda a, m: pow(a, 65537, m),
            )
        else:
            functions = (lambda a, m: pow(a, -1, m), gmpy2.invert, lambda a, m: pow(a, -1, m))

    expected = canonical(functions[0](*operands))
    if engine == "cpython":
        fn = functools.partial(functions[0], *operands)
    else:
        index = 1 if engine.startswith("gmpy2") else 2
        constructor = gmpy2.mpz if index == 1 else flint.fmpz
        native = functions[index]
        if engine.endswith("-resident"):
            fn = functools.partial(native, *map(constructor, operands))
        elif operation == "divmod":
            def fn():
                quotient, remainder = native(constructor(left), constructor(right))
                return int(quotient), int(remainder)
        elif operation == "isqrt":
            def fn():
                return int(native(constructor(left)))
        else:
            def fn():
                return int(native(constructor(left), constructor(right)))
    if canonical(fn()) != expected:
        raise AssertionError((operation, bits, distribution, engine))
    return fn


def worker(block):
    cases = [(op, width, distribution, engine) for op in OPERATIONS
             for width in WIDTHS for distribution in ("random", "nearby") for engine in ENGINES]
    random.Random(270599 + block).shuffle(cases)
    records = []
    for position, (operation, width, distribution, engine) in enumerate(cases):
        fn = bind(operation, width, distribution, engine)
        calls = 1
        while True:
            start = time.perf_counter_ns()
            for _ in range(calls):
                fn()
            elapsed = time.perf_counter_ns() - start
            if elapsed >= 1_500_000 or calls >= 16_384:
                break
            calls *= 2
        start = time.perf_counter_ns()
        for _ in range(calls):
            fn()
        elapsed = time.perf_counter_ns() - start
        records.append({"op": operation, "bits": width, "inputs": distribution,
                        "engine": engine, "block": block, "position": position,
                        "calls": calls, "wall_ns_per_call": elapsed / calls})
    print(json.dumps(records))


def contract_worker(engine, name):
    def inverse(a, m):
        return pow(a, -1, m)

    engines = {
        "cpython": (int, math.isqrt, pow, inverse),
        "gmpy2": (gmpy2.mpz, gmpy2.isqrt, gmpy2.powmod, gmpy2.invert),
        "python-flint": (flint.fmpz, flint.fmpz.isqrt, pow, inverse),
    }
    convert, isqrt, powmod, mod_inverse = engines[engine]
    probes = {
        "division_by_zero": lambda: divmod(convert(4), convert(0)),
        "noninvertible_residue": lambda: mod_inverse(convert(2), convert(4)),
        "negative_modulus": lambda: powmod(convert(2), 17, convert(-5)),
        "square_root_negative": lambda: isqrt(convert(-1)),
    }
    try:
        payload = {"result": canonical(probes[name]())}
    except Exception as error:
        payload = {"exception": type(error).__name__, "args": error.args}
    print(json.dumps(payload))


def contract_probes():
    records = {}
    for name in ("division_by_zero", "noninvertible_residue", "negative_modulus", "square_root_negative"):
        records[name] = {}
        for engine in ("cpython", "gmpy2", "python-flint"):
            result = subprocess.run(
                [sys.executable, __file__, "--contract-worker", engine, name],
                capture_output=True, text=True,
            )
            records[name][engine] = (
                {"returncode": result.returncode, "stderr": result.stderr.strip(), "stdout": result.stdout.strip()}
                if result.returncode else json.loads(result.stdout)
            )
    return records


def main():
    if sys.argv[1:2] == ["--worker"]:
        worker(int(sys.argv[2]))
        return
    if sys.argv[1:2] == ["--contract-worker"]:
        contract_worker(*sys.argv[2:])
        return
    if sys.argv[1:] == ["--contracts"]:
        print(json.dumps(contract_probes(), indent=2))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    os.sched_setaffinity(0, {args.cpu})
    raw = []
    for i in range(args.samples):
        raw += json.loads(subprocess.check_output([sys.executable, __file__, "--worker", str(i)]))
    grouped = {}
    for row in raw:
        key = f"{row['op']}/{row['bits']}/{row['inputs']}"
        grouped.setdefault(key, {}).setdefault(row["engine"], []).append(row["wall_ns_per_call"])
    summary = {
        key: {engine: {"median_ns": statistics.median(values), **median_ratio(values, rows["cpython"])}
              for engine, values in rows.items()}
        for key, rows in grouped.items()
    }
    args.output.write_text(json.dumps({
        "category": "B", "cpu": args.cpu, "python": sys.version,
        "gmpy2": gmpy2.version(), "gmp": gmpy2.mp_version(),
        "python_flint": flint.__version__, "flint": flint.__FLINT_VERSION__,
        "summary": summary, "raw": raw,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
