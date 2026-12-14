"""Render strict, paired tables. No exclusions based on timing or success."""
from statistics import geometric_mean, median
from pathlib import Path

from holdout import HOLDOUT, OBJECTS
from report import load, summarize, save, PYTHON, LIBRARIES, CONTROLS

HERE = Path(__file__).resolve().parent
INDEPENDENT = PYTHON + LIBRARIES
FROZEN = INDEPENDENT + CONTROLS


def aggregate(group, key):
    return geometric_mean(row[key + "_ratio"] for row in group)


def compare(name, cases, diag=None):
    rows = load(name)
    assert all("error" not in r for r in rows), name
    modes = sorted({r["mode"] for r in rows})
    blocks = len({r["block"] for r in rows})
    assert len(rows) == len(cases) * len(modes) * blocks
    diagnostic = load(diag) if diag else []
    for d in diagnostic:
        base = next(r for r in rows if r["case"] == d["case"] and r["mode"] == "stock")
        if d["case"] == "polars":
            assert d["semantic_parity"] and all(
                abs(a - b) <= 1e-11 for k in ("polars_first", "polars_last")
                for a, b in zip(base[k], d[k], strict=True))
        else:
            assert d["digest"] == d["first_digest"] == base["digest"], d["case"]
    pairs = list(summarize(rows, cases, modes, diagnostic))
    save(name + ".csv", pairs)
    print(f"\n{name}, {len(rows)} processes, {blocks} blocks")
    for mode in modes:
        results = [p for p in pairs if p["mode"] == mode]
        failures = [p["case"] for p in results if not p["parity"]]
        if failures:
            raise ValueError((name, mode, failures))
        groups = (INDEPENDENT, CONTROLS[:3], CONTROLS[3:]) if cases == FROZEN else (cases,)
        values = []
        for subset in groups:
            group = [p for p in results if p["case"] in subset]
            values += [f"{aggregate(group, k):.4f}" for k in ("warm_ns", "process_ns")]
        group = [p for p in results if p["case"] in groups[0] and "warm_hits" in p]
        missed = [p for p in group if not p["warm_hits"]]
        print(mode, *values, f"{len(group)-len(missed)}/{len(group)}",
              f"{aggregate(missed, 'warm_ns'):.4f}" if missed else "-")
    return rows, pairs


def ablate(rows):
    index = {(r["case"], r["mode"], r["block"]): r for r in rows}
    blocks = sorted({r["block"] for r in rows})
    values = []
    for mode in sorted({r["mode"] for r in rows} - {"on", "stock", "off"}):
        for case in FROZEN:
            row = dict(case=case, omitted=mode)
            for key in ("warm_ns", "process_ns"):
                row[key] = median(index[case, mode, b][key] / index[case, "on", b][key] for b in blocks)
            values.append(row)
        print("paired", mode, *(round(geometric_mean(v[k] for v in values if
              v["omitted"] == mode and v["case"] in INDEPENDENT), 4) for k in ("warm_ns", "process_ns")))
    save("ablation.csv", values)


def object_metrics(pairs, diag, filename="vm-metrics.csv"):
    by_key = {(p["case"], p["mode"]): p for p in pairs}
    values = []
    for d in load(diag):
        name, mode = d["case"], d["mode"]
        stock, p = by_key[name, "stock"], by_key[name, mode]
        w = d["warm"]
        values.append(dict(case=name, mode=mode, stock_ms=stock["warm_ns"]/1e6,
                           candidate_ms=p["warm_ns"]/1e6, warm_ratio=p["warm_ns_ratio"],
                           first_ms=p["first_ns"]/1e6, peak_kib=p["rss_kib"],
                           process_ms=p["process_ns"]/1e6, process_ratio=p["process_ns_ratio"],
                           calls=d["calls"], hits=w["hits"], guards=w["guard_fails"],
                           vm_pct=100*w["ovm_ns"]/(d["calls"]*d["warm_ns"]),
                           entries=w["ovm_entries"], calls_out=w["ovm_calls_out"],
                           compile_ms=d["total"]["total_compile_ms"],
                           **{k: w[k] for k in ("attr_misses", "store_misses", "method_misses",
                                                "call_slow", "binop_slow", "cmp_slow", "ovm_skipped")}))
    save(filename, values)


def startup():
    rows = load("startup")
    for mode in sorted({r["mode"] for r in rows}):
        group = [r for r in rows if r["mode"] == mode]
        print(mode, *(round(median(r[k]/1e6 for r in group if k in r), 5)
                      for k in ("import", "install", "before", "after", "first", "first_hit_call",
                                "explicit", "uninstall", "cycle", "long") if any(k in r for r in group)),
              *(round(median(r["process"]/1e6 for r in group if r["case"] == c), 3)
                for c in ("short", "long")))


if __name__ == "__main__":
    compare("checkpoints", FROZEN)
    rows, _ = compare("frozen-final", FROZEN)
    ablate(rows)
    _, objects = compare("objects-final", OBJECTS, "objects-diagnostic")
    object_metrics(objects, "objects-diagnostic")
    compare("holdout-final", HOLDOUT, "holdout-diagnostic")
    if (HERE / "qualified.jsonl.gz").exists():
        compare("qualified", FROZEN, "qualified-frozen-diag")
        _, objects = compare("qualified-objects", OBJECTS, "qualified-objects-diag")
        object_metrics(objects, "qualified-objects-diag", "qualified-vm-metrics.csv")
        compare("qualified-holdout", HOLDOUT, "qualified-holdout-diag")
    if (HERE / "frontier.jsonl.gz").exists():
        compare("frontier", FROZEN, "frontier-frozen-diag")
        _, objects = compare("frontier-objects", OBJECTS, "frontier-objects-diag")
        object_metrics(objects, "frontier-objects-diag", "frontier-vm-metrics.csv")
        compare("frontier-holdout", HOLDOUT, "frontier-holdout-diag")
    if (HERE / "steady.jsonl.gz").exists():
        compare("steady", INDEPENDENT)
    if (HERE / "startup.jsonl.gz").exists():
        startup()
