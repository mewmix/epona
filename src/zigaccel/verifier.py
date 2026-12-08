"""Generalized differential parity verifier comparing stock CPython vs zigaccel."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Callable, Sequence


@dataclass(frozen=True)
class ParityMismatch:
    case_index: int
    args_repr: str
    reason: str
    stock_outcome: str
    accel_outcome: str


def _values_equal_strict(a: Any, b: Any) -> bool:
    """Strict semantic equality: checks concrete type, value, NaN/signed-zero, and container types."""
    if type(a) is not type(b):
        return False
    if type(a) is float:
        if math.isnan(a) and math.isnan(b):
            return True
        if a == 0.0 and b == 0.0:
            return math.copysign(1.0, a) == math.copysign(1.0, b)
        return a == b
    if type(a) is list or type(a) is tuple:
        if len(a) != len(b):
            return False
        return all(_values_equal_strict(x, y) for x, y in zip(a, b))
    if type(a) is dict:
        if list(a.keys()) != list(b.keys()):
            return False
        return all(_values_equal_strict(a[k], b[k]) for k in a)
    return a == b


def _run_capture(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[bool, Any]:
    try:
        return True, fn(*args, **kwargs)
    except Exception as exc:
        return False, type(exc)


def verify_callable_parity(
    fn: Callable[..., Any],
    cases: Sequence[tuple[Any, ...]],
    *,
    accel_context: Any,
    kwargs_list: Sequence[dict[str, Any]] | None = None,
) -> list[ParityMismatch]:
    """Run every test case under stock CPython AND under `accel_context`, asserting strict parity."""
    stock_results: list[tuple[bool, Any]] = []
    for idx, args in enumerate(cases):
        kw = kwargs_list[idx] if kwargs_list else {}
        stock_results.append(_run_capture(fn, copy.deepcopy(args), copy.deepcopy(kw)))

    mismatches: list[ParityMismatch] = []
    with accel_context:
        for idx, args in enumerate(cases):
            kw = kwargs_list[idx] if kwargs_list else {}
            accel_res = _run_capture(fn, copy.deepcopy(args), copy.deepcopy(kw))
            ok_s, val_s = stock_results[idx]
            ok_a, val_a = accel_res
            if ok_s != ok_a:
                mismatches.append(
                    ParityMismatch(
                        case_index=idx,
                        args_repr=repr(args)[:120],
                        reason="outcome_mismatch",
                        stock_outcome=repr(stock_results[idx])[:120],
                        accel_outcome=repr(accel_res)[:120],
                    )
                )
            elif not ok_s:
                if val_s is not val_a:
                    mismatches.append(
                        ParityMismatch(
                            case_index=idx,
                            args_repr=repr(args)[:120],
                            reason="exception_type_mismatch",
                            stock_outcome=str(val_s),
                            accel_outcome=str(val_a),
                        )
                    )
            elif not _values_equal_strict(val_s, val_a):
                mismatches.append(
                    ParityMismatch(
                        case_index=idx,
                        args_repr=repr(args)[:120],
                        reason="value_or_type_mismatch",
                        stock_outcome=f"{type(val_s).__name__}({val_s!r})"[:120],
                        accel_outcome=f"{type(val_a).__name__}({val_a!r})"[:120],
                    )
                )
    return mismatches
