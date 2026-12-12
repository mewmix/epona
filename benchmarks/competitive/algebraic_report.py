"""Verify the recorded panels and emit Markdown tables of median observations."""
import gzip
import json
from pathlib import Path
from statistics import median

RESULTS = Path(__file__).with_name("results") / "algebraic"
MODES = ("stock", "base", "candidate", "manual", "zig")


def read(name):
    with gzip.open(RESULTS/name, "rt") as f:
        return list(map(json.loads, f))


def table(columns, rows):
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|"*len(columns))
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")
    print()


def verify(minor):
    panel = read(f"panel-{minor}.jsonl.gz")
    confirmation = read(f"confirm-{minor}.jsonl.gz")
    assert len(panel) == 35 and len(confirmation) == 7
    for block in range(7):
        assert sorted(r["mode"] for r in panel if r["block"] == block) == sorted(MODES)
    cases = panel[0]["samples"]
    hits = 0
    for r in panel+confirmation:
        for a,b in zip(cases, r["samples"], strict=True):
            for k in ("case","n","m","skew","sha256","repeats"):
                assert a[k] == b[k]
            if r["mode"] == "candidate":
                if b["n"] >= 256:
                    assert b["first_hits"] == 1 and b["warm_hits"] == b["repeats"]
                    hits += 1+b["warm_hits"]
                if b["n"] == 4:
                    assert not b["first_hits"] and not b["warm_hits"]
    assert hits == (336 if minor == 11 else 2856)
    return panel, confirmation


def main():
    processes = []
    for minor in range(11, 16):
        panel, confirmation = verify(minor)
        times = [median(r["process"] for r in panel if r["mode"] == m) / 1e6 for m in MODES]
        rss = [median(r["rss"] for r in panel if r["mode"] == m) for m in ("stock", "candidate")]
        processes.append([panel[0]["version"].split()[0], *[round(t,2) for t in times],
                          f"{times[0]/times[2]:.1f}×", *rss,
                          round(median(r["process"] for r in confirmation)/1e6,2)])
    table(["CPython", "Stock", "Base", "Candidate", "Python", "Zig", "Stock / candidate",
           "Stock KiB", "Candidate KiB", "Recheck"], processes)

    panel, confirmation = verify(12)
    rows = []
    for j,sample in enumerate(panel[0]["samples"]):
        if j % 6:
            continue

        def measure(mode, offset=0, field="warm"):
            return median(r["samples"][j+offset][field] for r in panel if r["mode"] == mode)/1000

        times = [measure(m) for m in MODES]
        ratios = [measure("stock", k)/measure("candidate", k) for k in (0,3,4,5)]
        rows.append([sample["case"], *[round(t,1) for t in times], round(measure("candidate",0,"first"),1),
                     *[f"{t:.1f}×" for t in ratios]])
    table(["Case", "Stock", "Base", "Candidate", "Python", "Zig", "First", "Full", "Skew", "64²", "Tiny"], rows)


if __name__ == "__main__":
    main()
