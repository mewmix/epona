"""Summarize paired rows without discarding regressions or timing outliers."""
import csv
import gzip
import json
from pathlib import Path
from statistics import median, geometric_mean

from portfolio import PYTHON, LIBRARIES, CONTROLS, PORTABLE

HERE = Path(__file__).resolve().parent


def load(name):
    with gzip.open(HERE / (name + ".jsonl.gz")) as f:
        return [json.loads(line) for line in f]


def summarize(rows, cases, engines, diagnostics=()):
    samples = {(row["case"], row["mode"], row["block"]): row for row in rows}
    assert len(samples) == len(rows)
    blocks = sorted({row["block"] for row in rows})
    diagnostics = {(r["case"], r["mode"]): r for r in diagnostics}
    for case in cases:
        for mode in engines:
            base = "stock314" if mode == "cinder" else "stock"
            a = [samples[case, base, i] for i in blocks]
            b = [samples[case, mode, i] for i in blocks]
            if case == "polars" and all("semantic_parity" in r for r in a + b):
                all_vals = [r[k] for r in a + b for k in ("polars_first", "polars_last")]
                parity = (all(r["semantic_parity"] and r["polars_max_err"] <= 1e-12 for r in a + b)
                          and all(len(v) == 40 for v in all_vals)
                          and max(abs(x - y) for v in all_vals for x, y in zip(all_vals[0], v)) <= 1e-11)
            else:
                parity = all(len({r[k] for r in (x, y) for k in ("digest", "first_digest")}) == 1
                             for x, y in zip(a, b))
            row = dict(case=case, mode=mode, base=base, parity=parity)
            for key in ("process_ns", "warm_ns", "cpu_ns", "first_ns", "rss_kib", "install_ns"):
                row[key] = round(median(r[key] for r in b), 2)
                if key != "install_ns":
                    row[key + "_ratio"] = round(median(x[key]/y[key] for x, y in zip(a, b)), 5)
            if (case, mode) in diagnostics:
                d = diagnostics[case, mode]
                row.update(warm_hits=d["warm"]["hits"], t3_hits=d["warm"]["native_hits"],
                           t3_wall_pct=round(100*d["warm"]["kernel_times"]/(d["calls"]*d["warm_ns"]), 2),
                           **{k: d["total"][k] for k in ("compile_triggers", "rejected",
                                                         "guard_fails", "total_compile_ms")})
            yield row


def save(name, rows):
    with (HERE / name).open("w") as f:
        writer = csv.DictWriter(f, list(dict.fromkeys(k for r in rows for k in r)), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def tables(rows, cases, modes):
    for mode in modes:
        group = [r for r in rows if r["case"] in cases and r["mode"] == mode]
        print(mode, len(group), *(round(geometric_mean(r[key + "_ratio"] for r in group), 4)
                                  for key in ("warm_ns", "process_ns", "first_ns", "cpu_ns", "rss_kib")),
              "with hits", sum(bool(r.get("warm_hits")) for r in group),
              "digest differences", [r["case"] for r in group if not r["parity"]])


if __name__ == "__main__":
    import sys
    sources = sys.argv[1:] or (["repeat"] if (HERE / "repeat.jsonl.gz").exists() else ["pairs"])
    modes = ("stock", "wheel", "main", "off", "on")
    paired = []
    offset = 0
    for src in sources:
        chunk = load(src)
        paired.extend(dict(r, block=r["block"] + offset) for r in chunk)
        offset += 1 + max(r["block"] for r in chunk)
    rows = list(summarize(paired, PYTHON + LIBRARIES + CONTROLS, modes, load("diagnostics")))
    save("paired.csv", rows)
    print("mode, count, warm/process/first/CPU/RSS ratios")
    for cases in (PYTHON + LIBRARIES, PYTHON, LIBRARIES, CONTROLS):
        tables(rows, cases, modes)
    unsupported = [r["case"] for r in rows if r["mode"] == "on" and not r["warm_hits"]]
    tables(rows, unsupported, modes)
    engines = ("stock", "stock314", "cinder", "pypy")
    competitors = list(summarize(load("competitors"), PORTABLE, engines))
    save("competitors.csv", competitors)
    tables(competitors, PORTABLE, engines)
    tables(competitors, PYTHON[:9]+("regex", "csv", "packets", "serialize", *PYTHON[-3:]), engines)
