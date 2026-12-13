"""Exact complete-region moment IR, independent of the typed SSA/CFG frontend."""

from __future__ import annotations


class MomentIR:
    """Exact aggregate over one snapshot. Each projection uses 1,v,q,v²,vq,q².

    Cuts separate successive inclusive prefixes. Without cuts, projections
    refer to independent coordinates. A group selects a bucket before projection.
    This is a complete-region reduction, never a VM instruction on Python objects.
    """

    __slots__ = ("cuts", "projections", "weighted", "grouped")

    def __init__(self, projections: tuple[tuple[int, ...], ...], cuts: tuple[int, ...],
                 weighted: bool, grouped: bool):
        self.projections = projections
        self.cuts = cuts
        self.weighted = weighted
        self.grouped = grouped

    @property
    def required_orders(self) -> tuple[int, ...]:
        # Coefficients in each column multiply the same moment of the row.
        columns = ((0, 2, 5), (1, 4), (3,))
        return tuple(i for i, indices in enumerate(columns)
                     if any(p[j] for p in self.projections for j in indices))

    def lower(self) -> tuple[int, ...]:
        return self.cuts + tuple(c for p in self.projections for c in p)
