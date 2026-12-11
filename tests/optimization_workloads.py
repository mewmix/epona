"""Reproducible workloads from the independent Windows qualification."""


def squares(n):
    total = 0
    for i in range(n):
        total += i * i
    return total


def bitwise(n):
    total = 0
    for i in range(n):
        total += (i * 3) ^ (i >> 2)
    return total


def count_bytes(data):
    total = 0
    for b in data:
        if b == 65:
            total += 1
    return total


def reduction(values):
    total = 0
    for value in values:
        total += value
    return total


def byte_input():
    return (bytes(range(256)) * 256,)


def reduction_input():
    return (list(range(-32_768, 32_768)),)


def qualify(cache_dir):
    import epona
    import json

    flags = ("enable_scalar_evolution", "enable_prepared_sequences", "enable_decimal_json")
    cases = ((squares, (1024,)), (bitwise, (1024,)),
             (count_bytes, (byte_input()[0][:4096],)), (reduction, (list(range(1024)),)))
    expected = [fn(*args) for fn, args in cases]
    for features in ((), *((flag,) for flag in flags), flags):
        with epona.install(cache_dir=cache_dir, enable_zig_jit=False, hot_threshold=4,
                           **dict.fromkeys(features, True)) as runtime:
            for _ in range(8):
                assert [fn(*args) for fn, args in cases] == expected, features
            for fn, _ in cases:
                assert epona.hook.code_stats(fn.__code__)["hits"] > 0, (fn.__name__, features)
            tier3 = runtime.stats()["tier3"]
            assert tier3["zig_compiled"] == 0
            for fn, kernel in ((squares, "poly_range_sum"), (count_bytes, "count_byte_literal")):
                assert any(r["qualname"] == f"{__name__}.{fn.__name__}"
                           and f"kernel:core.direct.{kernel}" in r["optimizations"]
                           for r in tier3["functions"]), (fn.__name__, features, tier3["functions"])
            if "enable_decimal_json" in features:
                assert json.loads(json.dumps([-0.0, 1.25])) == [-0.0, 1.25]
                decimal = runtime.stats()["tier2"]["json_decimal"]
                assert decimal["encode_hits"] >= 1 and decimal["decode_hits"] >= 2
