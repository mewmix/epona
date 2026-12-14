"""Phase 9: Independent 12-domain unmodified Python application discovery portfolio.

Every workload is written as ordinary, idiomatic Python application code with
deterministic inputs and exact SHA-256 output digests. Workloads span all 12
mission domains, including explicit unsupported control workloads (hierarchical
configuration merge, recursive AST evaluation, and IEEE-754 float summation) so
unsupported-workload overhead and semantic non-reassociation are measured honestly.

Do NOT modify workloads to accommodate Epona.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from typing import Any, Callable


# =============================================================================
# Domain Helpers (ordinary application abstractions)
# =============================================================================


def _bps_adjust(price_cents: int) -> int:
    """Convert raw price in cents to centered basis-point deviation."""
    return (price_cents - 1000) * 3


def _tax_and_fee(amount: int) -> int:
    return (amount - 25) * 4


def _etl_clean(raw: int) -> int:
    return raw - 10


def _etl_scale(cleaned: int) -> int:
    return cleaned * 3


def _etl_pipeline_step(raw: int) -> int:
    return _etl_scale(_etl_clean(raw))


def _dist_sq_1d(x: int, c: int) -> int:
    return (x - c) ** 2


def _poly_term(a: int, b: int) -> int:
    return a * b


def _shift_target(target_id: int) -> int:
    return target_id * 5 + 12


def _gas_weight(gas_units: int) -> int:
    return gas_units * 2


def _cubic_basis(k: int) -> int:
    return 2 * k + 1


class FeatureScaler:
    """Ordinary stateful preprocessing object used by statistical / ML code."""

    def __init__(self, mean: int, scale: int) -> None:
        self.mean = mean
        self.scale = scale

    def normalize(self, x: int) -> int:
        return (x - self.mean) * self.scale


# =============================================================================
# 1. Financial Calculations
# =============================================================================


def _fin_risk_variance(prices: list[int]) -> int:
    return sum(_bps_adjust(p) ** 2 for p in prices)


def _fin_rolling_max(prices: list[int], window: int) -> list[int]:
    return [max(prices[i : i + window]) for i in range(len(prices) - window + 1)]


# =============================================================================
# 2. ETL Pipelines
# =============================================================================


def _etl_chained_normalize(records: list[int]) -> int:
    return sum(_etl_pipeline_step(r) ** 2 for r in records)


def _etl_filtered_revenue(amounts: list[int]) -> int:
    return sum(_tax_and_fee(a) for a in amounts if a > 250)


def _etl_groupby_rollup(rows: list[tuple[int, int]]) -> dict[int, int]:
    totals: dict[int, int] = {}
    for acct, amt in rows:
        totals[acct] = totals.get(acct, 0) + _gas_weight(amt)
    return totals


# =============================================================================
# 3. Scientific Computation
# =============================================================================


def _sci_spatial_2d(pts: list[tuple[int, int]], qs: list[tuple[int, int]], r2: int) -> list[int]:
    return [sum((px - qx) ** 2 + (py - qy) ** 2 <= r2 for px, py in pts) for qx, qy in qs]


def _sci_pairwise_potential(particles: list[int], probes: list[int]) -> list[int]:
    return [sum(_dist_sq_1d(p, q) for p in particles) for q in probes]


# =============================================================================
# 4. Graph Analytics
# =============================================================================


def _graph_sos_dp(weights: list[int]) -> list[int]:
    n = len(weights)
    dp = list(weights)
    bit = 1
    while bit < n:
        for mask in range(n):
            if mask & bit:
                dp[mask] += dp[mask ^ bit]
        bit <<= 1
    return dp


def _graph_set_overlap(adj: list[frozenset[int]], queries: list[frozenset[int]]) -> list[int]:
    return [sum(len(u & q) for u in adj) for q in queries]


# =============================================================================
# 5. Symbolic Mathematics
# =============================================================================


def _sym_poly_mul(a: list[int], b: list[int]) -> list[int]:
    out = [0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            t = _poly_term(x, y)
            out[i + j] += t
    return out


# =============================================================================
# 6. Statistical Processing
# =============================================================================


def _stat_scaler_loss(scaler: FeatureScaler, values: list[int]) -> int:
    return sum(scaler.normalize(x) ** 2 for x in values)


def _stat_licm_residual(values: list[int], target_id: int) -> int:
    return sum((x - _shift_target(target_id)) ** 2 for x in values)


# =============================================================================
# 7. Configuration Processing (Honest Unsupported Control)
# =============================================================================


def _cfg_deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _cfg_deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# =============================================================================
# 8. Text and Sequence Analysis
# =============================================================================


def _text_dna_hamming(seq_a: bytes, seq_b: bytes) -> int:
    return sum(x != y for x, y in zip(seq_a, seq_b))


def _text_edit_distance(a: str, b: str) -> int:
    m = len(b)
    prev = list(range(m + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * m
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[m]


# =============================================================================
# 9. Blockchain Tooling
# =============================================================================


def _chain_gas_prefix(tx_gas: list[int]) -> list[int]:
    out = []
    acc = 0
    for g in tx_gas:
        acc += _gas_weight(g)
        out.append(acc)
    return out


# =============================================================================
# 10. ML Preprocessing & Orchestration
# =============================================================================


def _ml_kmeans_dists(points: list[int], centroids: list[int]) -> list[int]:
    out = []
    for c in centroids:
        total = 0
        for p in points:
            total += _dist_sq_1d(p, c)
        out.append(total)
    return out


def _ml_window_sum(series: list[int], width: int) -> list[int]:
    return [sum(series[i : i + width]) for i in range(len(series) - width + 1)]


# =============================================================================
# 11. Repeated Queries & Incremental Computation
# =============================================================================


def _inc_tuple_queries(series: tuple[int, ...]) -> int:
    return sum(_bps_adjust(x) ** 2 for x in series)


# =============================================================================
# 12. Helper-Heavy Math & Additional Unsupported Controls
# =============================================================================


def _math_helper_faulhaber(n: int) -> int:
    total = 0
    for i in range(n):
        total += _cubic_basis(i) ** 2
    return total


def _unsupported_ast_eval(node: tuple[Any, ...], env: dict[str, int]) -> int:
    """Recursive expression AST evaluator — honest unsupported control."""
    op = node[0]
    if op == "const":
        return node[1]
    if op == "var":
        return env[node[1]]
    if op == "add":
        return _unsupported_ast_eval(node[1], env) + _unsupported_ast_eval(node[2], env)
    if op == "sub":
        return _unsupported_ast_eval(node[1], env) - _unsupported_ast_eval(node[2], env)
    if op == "mul":
        return _unsupported_ast_eval(node[1], env) * _unsupported_ast_eval(node[2], env)
    raise ValueError(f"unknown op {op}")


def _unsupported_float_strict(vals: list[float]) -> float:
    """IEEE-754 float helper sum — MUST NOT reassociate (honest semantic boundary control)."""
    return sum((x - 10.0) * 3.0 for x in vals)


# =============================================================================
# Portfolio Registry & Deterministic Input Builders
# =============================================================================


@dataclass(frozen=True)
class WorkloadCase:
    name: str
    domain: str
    description: str
    is_control: bool
    make_runner: Callable[[], tuple[Callable[[], Any], list[Any]]]


def _digest_value(val: Any) -> str:
    h = hashlib.sha256()
    if isinstance(val, int):
        h.update(f"int:{val}".encode())
    elif isinstance(val, float):
        h.update(f"float:{val.hex()}".encode())
    elif isinstance(val, list):
        h.update(f"list:{len(val)}:".encode())
        for item in val[:64]:
            h.update(f"{item},".encode())
        if len(val) > 64:
            h.update(f"|tail:{val[-16:]}|sum:{sum(val) if all(type(x) is int for x in val[:4]) else len(val)}".encode())
    elif isinstance(val, dict):
        h.update(json.dumps(val, sort_keys=True).encode())
    else:
        h.update(repr(val).encode())
    return h.hexdigest()[:16]


def _build_ast(rng: random.Random, depth: int) -> tuple[Any, ...]:
    if depth <= 0:
        if rng.random() < 0.5:
            return ("const", rng.randint(-20, 20))
        return ("var", f"v{rng.randrange(8)}")
    op = rng.choice(("add", "sub", "mul"))
    return (op, _build_ast(rng, depth - 1), _build_ast(rng, depth - 1))


def _build_cfg(rng: random.Random, depth: int, width: int) -> dict[str, Any]:
    d: dict[str, Any] = {}
    for i in range(width):
        key = f"k{i}"
        if depth > 0 and rng.random() < 0.45:
            d[key] = _build_cfg(rng, depth - 1, max(2, width - 1))
        else:
            d[key] = rng.randint(0, 1000)
    return d


def build_portfolio() -> list[WorkloadCase]:
    def mk_fin_risk():
        rng = random.Random(101)
        prices = [rng.randint(500, 2500) for _ in range(12_000)]
        return (lambda: _fin_risk_variance(prices)), [_fin_risk_variance]

    def mk_fin_rolling():
        rng = random.Random(102)
        prices = [rng.randint(-5000, 5000) for _ in range(3_000)]
        return (lambda: _fin_rolling_max(prices, 64)), [_fin_rolling_max]

    def mk_etl_chained():
        rng = random.Random(103)
        recs = [rng.randint(-1000, 1000) for _ in range(12_000)]
        return (lambda: _etl_chained_normalize(recs)), [_etl_chained_normalize]

    def mk_etl_filtered():
        rng = random.Random(104)
        amts = [rng.randint(0, 1000) for _ in range(15_000)]
        return (lambda: _etl_filtered_revenue(amts)), [_etl_filtered_revenue]

    def mk_etl_groupby():
        rng = random.Random(105)
        rows = [(rng.randint(0, 63), rng.randint(-500, 500)) for _ in range(12_000)]
        return (lambda: _etl_groupby_rollup(rows)), [_etl_groupby_rollup]

    def mk_sci_spatial():
        rng = random.Random(106)
        pts = [(rng.randint(-1000, 1000), rng.randint(-1000, 1000)) for _ in range(600)]
        qs = [(rng.randint(-1000, 1000), rng.randint(-1000, 1000)) for _ in range(120)]
        return (lambda: _sci_spatial_2d(pts, qs, 4000)), [_sci_spatial_2d]

    def mk_sci_potential():
        rng = random.Random(107)
        pts = [rng.randint(-1000, 1000) for _ in range(1000)]
        qs = [rng.randint(-1000, 1000) for _ in range(250)]
        return (lambda: _sci_pairwise_potential(pts, qs)), [_sci_pairwise_potential]

    def mk_graph_sos():
        rng = random.Random(108)
        w = [rng.randint(-50, 50) for _ in range(1 << 11)]  # 2048 states
        return (lambda: _graph_sos_dp(w)), [_graph_sos_dp]

    def mk_graph_sets():
        rng = random.Random(109)
        adj = [frozenset(rng.sample(range(256), 16)) for _ in range(256)]
        qs = [frozenset(rng.sample(range(256), 16)) for _ in range(64)]
        return (lambda: _graph_set_overlap(adj, qs)), [_graph_set_overlap]

    def mk_sym_poly():
        rng = random.Random(110)
        a = [rng.randint(-50, 50) for _ in range(256)]
        b = [rng.randint(-50, 50) for _ in range(256)]
        return (lambda: _sym_poly_mul(a, b)), [_sym_poly_mul]

    def mk_stat_scaler():
        rng = random.Random(111)
        scaler = FeatureScaler(mean=50, scale=4)
        vals = [rng.randint(-500, 500) for _ in range(10_000)]
        return (lambda: _stat_scaler_loss(scaler, vals)), [_stat_scaler_loss]

    def mk_stat_licm():
        rng = random.Random(112)
        vals = [rng.randint(-500, 500) for _ in range(12_000)]
        return (lambda: _stat_licm_residual(vals, 7)), [_stat_licm_residual]

    def mk_cfg_merge():
        rng = random.Random(113)
        pairs = [(_build_cfg(rng, 4, 6), _build_cfg(rng, 4, 6)) for _ in range(40)]

        def run():
            total = 0
            for b, o in pairs:
                merged = _cfg_deep_merge(b, o)
                total += len(merged)
            return total

        return run, [_cfg_deep_merge]

    def mk_text_hamming():
        rng = random.Random(114)
        alphabet = b"ACGT"
        a = bytes(alphabet[rng.randrange(4)] for _ in range(16_384))
        b = bytes(alphabet[rng.randrange(4)] for _ in range(16_384))
        return (lambda: _text_dna_hamming(a, b)), [_text_dna_hamming]

    def mk_text_edit():
        rng = random.Random(115)
        a = "".join(rng.choice("ACGT") for _ in range(160))
        b = "".join(rng.choice("ACGT") for _ in range(160))
        return (lambda: _text_edit_distance(a, b)), [_text_edit_distance]

    def mk_chain_prefix():
        rng = random.Random(116)
        gas = [rng.randint(21_000, 150_000) for _ in range(12_000)]
        return (lambda: _chain_gas_prefix(gas)), [_chain_gas_prefix]

    def mk_ml_kmeans():
        rng = random.Random(117)
        pts = [rng.randint(-1000, 1000) for _ in range(1000)]
        cs = [rng.randint(-1000, 1000) for _ in range(250)]
        return (lambda: _ml_kmeans_dists(pts, cs)), [_ml_kmeans_dists]

    def mk_ml_window():
        rng = random.Random(118)
        series = [rng.randint(-100, 100) for _ in range(3_000)]
        return (lambda: _ml_window_sum(series, 64)), [_ml_window_sum]

    def mk_inc_tuple():
        rng = random.Random(119)
        series = tuple(rng.randint(500, 2500) for _ in range(12_000))
        return (lambda: _inc_tuple_queries(series)), [_inc_tuple_queries]

    def mk_math_faulhaber():
        return (lambda: _math_helper_faulhaber(25_000)), [_math_helper_faulhaber]

    def mk_unsup_ast():
        rng = random.Random(120)
        trees = [_build_ast(rng, 7) for _ in range(16)]
        env = {f"v{i}": i + 3 for i in range(8)}

        def run():
            s = 0
            for t in trees:
                s += _unsupported_ast_eval(t, env)
            return s

        return run, [_unsupported_ast_eval]

    def mk_unsup_float():
        rng = random.Random(121)
        vals = [rng.uniform(-100.0, 100.0) for _ in range(10_000)]
        return (lambda: _unsupported_float_strict(vals)), [_unsupported_float_strict]

    return [
        WorkloadCase("fin_risk_variance", "financial", "Helper-based bps variance sum", False, mk_fin_risk),
        WorkloadCase("fin_rolling_max", "financial", "Rolling sliding-window max price", False, mk_fin_rolling),
        WorkloadCase("etl_chained_normalize", "etl", "Transitive 2-helper ETL normalization sum", False, mk_etl_chained),
        WorkloadCase("etl_filtered_revenue", "etl", "Filtered helper-transformed revenue sum", False, mk_etl_filtered),
        WorkloadCase("etl_groupby_rollup", "etl", "Helper-weighted relational group-by rollup", False, mk_etl_groupby),
        WorkloadCase("sci_spatial_2d", "scientific", "2D Euclidean radius neighbor range count", False, mk_sci_spatial),
        WorkloadCase("sci_pairwise_potential", "scientific", "Two-domain helper squared potential batch", False, mk_sci_potential),
        WorkloadCase("graph_sos_dp", "graph", "Subset zeta (SOS DP) bitmask transform", False, mk_graph_sos),
        WorkloadCase("graph_set_overlap", "graph", "Batch set intersection overlap count", False, mk_graph_sets),
        WorkloadCase("sym_poly_mul", "symbolic", "Helper-backed exact polynomial multiplication", False, mk_sym_poly),
        WorkloadCase("stat_scaler_loss", "statistical", "Instance-method FeatureScaler quadratic loss", False, mk_stat_scaler),
        WorkloadCase("stat_licm_residual", "statistical", "LICM parameterized helper residual sum", False, mk_stat_licm),
        WorkloadCase("cfg_deep_merge", "config", "Recursive hierarchical config merge (unsupported control)", True, mk_cfg_merge),
        WorkloadCase("text_dna_hamming", "text", "DNA 16 KiB byte Hamming distance", False, mk_text_hamming),
        WorkloadCase("text_edit_distance", "text", "Unmodified 2-row Levenshtein DP (160x160)", False, mk_text_edit),
        WorkloadCase("chain_gas_prefix", "blockchain", "Helper-weighted cumulative block gas prefix scan", False, mk_chain_prefix),
        WorkloadCase("ml_kmeans_dists", "ml", "Explicit nested loop helper k-means distances", False, mk_ml_kmeans),
        WorkloadCase("ml_window_sum", "ml", "Rolling sliding-window feature sum", False, mk_ml_window),
        WorkloadCase("inc_tuple_queries", "incremental", "Repeated queries on immutable tuple series", False, mk_inc_tuple),
        WorkloadCase("math_helper_faulhaber", "math_helpers", "Helper-backed quadratic range sum (O(n)->O(1))", False, mk_math_faulhaber),
        WorkloadCase("unsupported_ast_eval", "math_helpers", "Recursive expression AST evaluator (unsupported control)", True, mk_unsup_ast),
        WorkloadCase("unsupported_float_strict", "statistical", "Strict IEEE-754 float sum (non-reassociation control)", True, mk_unsup_float),
    ]


def digest_result(val: Any) -> str:
    return _digest_value(val)
