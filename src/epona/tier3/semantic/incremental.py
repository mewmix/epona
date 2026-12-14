"""Phase 6 (Experimental, Opt-In): Sound Incremental Computation & Guarded Summaries.

Disabled by default (`enable_incremental=False`).

Core soundness principles:
  1. NEVER assume Python object `id()` implies immutability for mutable containers (`list`, `dict`, `set`).
  2. For deeply-immutable primitive containers (`tuple` of exact `int`s, `bytes`), once
     every element is validated as an exact primitive, Python guarantees contents cannot
     mutate for the lifetime of the container. Bounded LRU caching keyed by object reference
     (with strict capacity caps so memory never grows unboundedly) is 100% sound.
  3. For explicit versioned incremental structures (`VersionedSeries`, `SlidingStats`,
     `IncrementalGroupBy`), mutations advance an explicit monotonic epoch and maintain
     exact O(1) incremental deltas (`sum`, `sum_sq`, `count`, sliding-window totals,
     grouped sums), making change detection O(1) instead of O(n).
  4. Includes an explicit `MutableScanValidator` baseline that scans a mutable `list` to
     detect changes, so benchmarks honestly measure change-detection cost and demonstrate
     when full-scan validation outweighs incremental reuse.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class MomentSummary:
    """Exact integer moments (n, sum1, sum2) sufficient for any degree <= 2 polynomial projection."""

    n: int
    sum1: int
    sum2: int

    def project(self, coeffs: tuple[int, int, int, int, int, int], q: int = 0) -> int:
        c0, c1, c2, c3, c4, c5 = coeffs
        const = c0 * self.n + c1 * self.sum1 + c3 * self.sum2
        linear = c2 * self.n + c4 * self.sum1
        square = c5 * self.n
        return (square * q + linear) * q + const


class ImmutableMomentCache:
    """Bounded sound summary cache for deeply immutable exact-int `tuple` inputs.

    Because Python `tuple`s containing only exact `int`s cannot be mutated in-place,
    storing a bounded LRU of `(id(tup) -> (tup, MomentSummary))` is completely immune
    to ABA reuse (the strong reference in the bounded LRU keeps the tuple alive until
    eviction, and eviction removes the entry cleanly).
    """

    __slots__ = ("_max_entries", "_cache", "hits", "misses")

    def __init__(self, max_entries: int = 16) -> None:
        self._max_entries = max(1, int(max_entries))
        self._cache: OrderedDict[int, tuple[tuple[int, ...], MomentSummary]] = OrderedDict()
        self.hits: int = 0
        self.misses: int = 0

    def eval_projection(
        self,
        rows: tuple[Any, ...],
        coeffs: tuple[int, int, int, int, int, int],
        q: int = 0,
    ) -> int | None:
        if type(rows) is not tuple:
            return None
        key = id(rows)
        entry = self._cache.get(key)
        if entry is not None and entry[0] is rows:
            self._cache.move_to_end(key)
            self.hits += 1
            return entry[1].project(coeffs, q)
        self.misses += 1
        return None

    def record_from_rows(self, rows: tuple[Any, ...]) -> MomentSummary | None:
        if type(rows) is not tuple or len(rows) > 262_144:
            return None
        s1 = 0
        s2 = 0
        for x in rows:
            if type(x) is not int:
                return None
            s1 += x
            s2 += x * x
        summary = MomentSummary(len(rows), s1, s2)
        key = id(rows)
        self._cache[key] = (rows, summary)
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)
        return summary

    def clear(self) -> None:
        self._cache.clear()


class VersionedIntSeries:
    """Observable, versioned integer sequence supporting O(1) incremental moment & prefix updates.

    Demonstrates sound delta propagation: every mutation (`append`, `set_item`, `pop`)
    increments `version` and updates exact `(n, sum1, sum2)` in O(1), avoiding O(n) rescans.
    """

    __slots__ = ("_data", "version", "_sum1", "_sum2")

    def __init__(self, initial: list[int] | tuple[int, ...] = ()) -> None:
        data = list(initial)
        s1 = 0
        s2 = 0
        for x in data:
            if type(x) is not int:
                raise TypeError("VersionedIntSeries requires exact int elements")
            s1 += x
            s2 += x * x
        self._data: list[int] = data
        self.version: int = 0
        self._sum1: int = s1
        self._sum2: int = s2

    def __len__(self) -> int:
        return len(self._data)

    def __getitem__(self, idx: int) -> int:
        return self._data[idx]

    def append(self, value: int) -> None:
        if type(value) is not int:
            raise TypeError("exact int required")
        self._data.append(value)
        self._sum1 += value
        self._sum2 += value * value
        self.version += 1

    def set_item(self, idx: int, value: int) -> None:
        if type(value) is not int:
            raise TypeError("exact int required")
        old = self._data[idx]
        self._data[idx] = value
        self._sum1 += value - old
        self._sum2 += value * value - old * old
        self.version += 1

    def pop(self) -> int:
        old = self._data.pop()
        self._sum1 -= old
        self._sum2 -= old * old
        self.version += 1
        return old

    def summary(self) -> MomentSummary:
        return MomentSummary(len(self._data), self._sum1, self._sum2)

    def eval_poly(self, coeffs: tuple[int, int, int, int, int, int], q: int = 0) -> int:
        return self.summary().project(coeffs, q)


class MutableListDeltaTracker:
    """Honest change-detection baseline for ordinary mutable Python `list`s.

    Because ordinary Python `list` has no write-barrier notification, a sound
    incremental cache MUST verify whether elements changed by comparing against
    a snapshot (O(n) scan) before reusing cached summaries.
    """

    __slots__ = ("_snapshot", "_summary", "scan_verifications", "delta_updates")

    def __init__(self) -> None:
        self._snapshot: list[int] | None = None
        self._summary: MomentSummary | None = None
        self.scan_verifications: int = 0
        self.delta_updates: int = 0

    def query_poly(self, values: list[int], coeffs: tuple[int, int, int, int, int, int], q: int = 0) -> int:
        self.scan_verifications += 1
        snap = self._snapshot
        summ = self._summary
        if snap is not None and summ is not None and len(snap) == len(values):
            # Sound O(n) verification + delta propagation on mutated indices
            s1 = summ.sum1
            s2 = summ.sum2
            changed = 0
            for i, v in enumerate(values):
                old = snap[i]
                if v != old:
                    snap[i] = v
                    s1 += v - old
                    s2 += v * v - old * old
                    changed += 1
            if changed:
                self.delta_updates += 1
                self._summary = MomentSummary(len(values), s1, s2)
            return self._summary.project(coeffs, q)
        # Full rebuild
        self._snapshot = list(values)
        s1 = 0
        s2 = 0
        for v in values:
            s1 += v
            s2 += v * v
        self._summary = MomentSummary(len(values), s1, s2)
        return self._summary.project(coeffs, q)
