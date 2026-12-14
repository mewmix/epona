"""Fixed workloads. No accelerator imports or benchmark-specific annotations."""
from dataclasses import asdict, dataclass
from pathlib import Path
import random
import runpy
import sys

HERE = Path(__file__).resolve().parent
ORIGINAL = HERE.parents[1] / "independent" / "original"
sys.path.insert(0, str(HERE.parent))
from ethereum_workloads import ETHEREUM_WORKLOADS

PYTHON = ("invoice", "payroll", "stocktake", "shipping", "transform", "stream",
          "dispersion", "centroid", "statistics", "regex", "csv", "packets",
          "babel", "packaging", "networkx", "sympy", "serialize",
          "pyperf_richards", "pyperf_deltablue", "pyperf_float")
LIBRARIES = ("json", "msgpack", "pandas", "polars", "fft", "pydantic", "jinja", "django_template")
CONTROLS = ("pyperf_spectral_norm", "pyperf_fannkuch", "graph_overlap_control", *ETHEREUM_WORKLOADS)
PORTABLE = PYTHON[:9] + ("regex", "csv", "packets", "serialize", *PYTHON[-3:], *CONTROLS[:2])


@dataclass
class Line:
    sku: str
    units: int
    price: float
    taxable: bool

    def cost(self):
        return self.units * self.price


@dataclass(slots=True)
class Parcel:
    weight: float
    zone: int
    returned: bool


def invoice(lines):
    total = 0.0
    for line in lines:
        net = line.cost()
        if line.taxable:
            net *= 1.075
        total += net
    return total


def payroll(entries):
    due = 0.0
    for entry in entries:
        if entry["approved"]:
            due += entry["hours"] * entry["rate"]
    return due


def stocktake(lines):
    value = 0.0
    for line in lines:
        value += line.units * line.price
    return value


def shipping(parcels):
    total = 0.0
    for parcel in parcels:
        if parcel.returned:
            continue
        total += parcel.weight * (1 + parcel.zone)
    return total


def transform(entries):
    return {r["name"].upper(): round(r["rate"] * r["hours"], 2)
            for r in entries if r["approved"] and r["manager"] is not None}


def stream(entries):
    approved = (r for r in entries if r["approved"])
    return sum(r["hours"] for r in approved if r["manager"] is None)


def dispersion(values):
    mean = sum(values) / len(values)
    total = 0.0
    for x in values:
        delta = x - mean
        total += delta * delta
    return total / len(values)


def centroid(points):
    moment = mass = 0.0
    for x, weight in points:
        moment += x * weight
        mass += weight
    return moment / mass


def setup(name):
    if name.startswith(("ethereum-", "pyperf_")) or name == "django_template":
        from app_census import build_workload
        fn, args, _ = build_workload(name)
        return fn, args
    if name in ("regex", "csv", "packets", "json", "msgpack", "jinja", "fft"):
        return runpy.run_path(str(ORIGINAL / "epona-diverse-profile.py"))["prepare"](name), ()
    if name in ("babel", "packaging", "networkx", "sympy", "pydantic", "graph_overlap_control"):
        return runpy.run_path(str(ORIGINAL / "epona-random-libraries.py"))["fixture"](name), ()
    rng = random.Random(3024)
    n = 12000
    if name in ("invoice", "stocktake", "serialize"):
        lines = [Line(f"SKU{i}", rng.randrange(1, 20), rng.random()*100, i % 4 != 0)
                 for i in range(n)]
        if name == "serialize":
            return lambda: [asdict(row) for row in lines], ()
        return globals()[name], (lines,)
    if name == "shipping":
        return shipping, ([Parcel(rng.random()*20, i % 6, i % 17 == 0) for i in range(n)],)
    if name in ("statistics", "dispersion", "centroid"):
        import statistics
        values = [rng.gauss(7, 3) for _ in range(n)]
        if name == "statistics":
            return statistics.stdev, (values,)
        if name == "centroid":
            return centroid, ([(x, rng.random()) for x in values],)
        return dispersion, (values,)
    rows = [dict(name=f"Employee {i}", hours=rng.randrange(40), rate=rng.random()*80,
                 manager=None if i % 7 == 0 else "Lee", approved=i % 3 != 0) for i in range(n)]
    if name == "pandas":
        import pandas as pd
        frame = pd.DataFrame(rows)
        return lambda: frame.groupby("hours").rate.mean().to_dict(), ()
    if name == "polars":
        import polars as pl
        frame = pl.DataFrame(rows)
        return lambda: frame.group_by("hours").agg(pl.col("rate").mean()).sort("hours").to_dicts(), ()
    return globals()[name], (rows,)
