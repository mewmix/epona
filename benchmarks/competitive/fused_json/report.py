"""Check parity and attribution before computing paired bootstrap intervals."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
import random
from statistics import median

OUT = Path(__file__).resolve().parents[1]/"results/fused-json"
FIELDS = ("first_ns", "warm_ns", "process_ns", "cpu_ns", "rss", "install_ns")


def read(panel):
    with gzip.open(OUT/(panel+".jsonl.gz")) as f:
        return list(map(json.loads, f))


def compare(a, b, indices):
    def ratio(index):
        return median(a[i] for i in index)/median(b[i] for i in index)
    draws = sorted(ratio(idx) for idx in indices)
    return [round(x, 4) for x in (ratio(range(7)), draws[50], draws[1949])]


def summarize(panel):
    rows = read(panel)
    if panel == "apps":
        # Both entire series were repeated after a profile.py import collision.
        rows = [r for r in rows if r["case"] not in ("dspy", "sglang")] + read("retry")
    groups = defaultdict(lambda: defaultdict(list))
    for row in rows:
        assert "error" not in row, row
        groups[row["case"]][row["mode"]].append(row)
    rng = random.Random(30)
    indices = [rng.choices(range(7), k=7) for _ in range(2000)]
    report = {}
    for name, group in sorted(groups.items()):
        assert len({r["digest"] for runs in group.values() for r in runs}) == 1, name
        results = report[name] = {}
        for mode, runs in sorted(group.items()):
            assert [r["block"] for r in runs] == list(range(7))
            if panel == "math" and mode in ("fused", "fused14"):
                assert all(r["native"]["projected"] == r["hits"] == r["calls"] and
                           not r["native"]["materialized"] for r in runs)
            if panel == "plain" and mode in ("decode","fused") and name in ("twitter","canada","citm_catalog"):
                assert all(r["native"]["materialized"] == r["calls"] for r in runs)
            ref = ("off" if panel=="ablation" else
                   "stock14" if mode in ("cinder","fused14","stock14") else "stock")
            item = results[mode] = {k:median(r[k] for r in runs) for k in FIELDS}
            item["native"] = {k:sum(r["native"][k] for r in runs) for k in runs[0]["native"]}
            item["hits"] = sum(r["hits"] for r in runs)
            if mode == "cinder":
                item["compiled"] = sum(r["compiled"] for r in runs)
            item["reference"] = ref
            for key in ("warm_ns", "first_ns", "process_ns"):
                item[key[:-3]+"_ratio_ci"] = compare([r[key] for r in group[ref]],
                                                     [r[key] for r in runs],indices)
            if mode=="fused" and "fast" in group:
                item["fast_ratio_ci"] = compare([r["warm_ns"] for r in group["fast"]],
                                                [r["warm_ns"] for r in runs],indices)
        print(name,*[results["fused"][k] for k in ("warm_ratio_ci","process_ratio_ci")])
    return report


if __name__ == "__main__":
    summary = {p:summarize(p) for p in ("plain","math","apps","ablation")}
    (OUT/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
