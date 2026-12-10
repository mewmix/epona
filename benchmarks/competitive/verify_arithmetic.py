"""Optional SMT checks of the arithmetic bounds and sign corrections."""

import json

import z3


def verify(name, premises, violation):
    solver = z3.Solver()
    solver.set(timeout=10_000)
    solver.add(*premises, violation)
    result = solver.check()
    if result != z3.unsat:
        raise AssertionError(f"{name}: {result}")
    return name, str(result)


def main():
    q, d, r = z3.Ints("quotient divisor remainder")
    n = q + 1
    distance = q * d + r + 1
    division_domain = (q >= 0, d > 0, r >= 0, r < d)
    records = dict([verify(
        "range_cardinality",
        division_domain,
        z3.Or((n - 1) * d >= distance, n * d < distance, n > distance),
    )])

    q_neg = z3.If(r == 0, -q, -q - 1)
    r_neg = z3.If(r == 0, 0, d - r)
    records.update([verify(
        "negative_floor_normalization",
        division_domain,
        z3.Or(q_neg * d + r_neg != -(q * d + r), r_neg < 0, r_neg >= d),
    )])

    bit = z3.Int("next_bit")
    shifted = 2 * r + bit
    next_remainder = z3.If(shifted >= d, shifted - d, shifted)
    records.update([verify(
        "wide_division_remainder",
        (d > 0, d <= 2**63, r >= 0, r < d, bit >= 0, bit <= 1),
        z3.Or(shifted >= 2**64, next_remainder < 0, next_remainder >= d),
    )])

    count, step, start = z3.BitVecs("count step start", 128)
    endpoints = 2 * start + (count - 1) * step
    records.update([verify(
        "odd_count_endpoint_parity",
        ((count & 1) == 1,),
        (endpoints & 1) != 0,
    )])

    a, b, m, q_count = z3.Ints("slope intercept modulus count")
    height = a * q_count + b
    records.update([verify(
        "normalized_height_bound",
        (a >= 0, b >= 0, a < m, b < m, m <= 2**63, q_count >= 1, q_count < 2**64),
        z3.Or(height >= 2**127, height >= m * (q_count + 1)),
    )])
    print(json.dumps({"z3": z3.get_version_string(), "counterexample_search": records}, indent=2))


if __name__ == "__main__":
    main()
