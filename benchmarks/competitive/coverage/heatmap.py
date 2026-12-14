"""Rank exclusive CPU and render the dominant cells of the census as Markdown."""
from collections import Counter
import gzip
import json
from pathlib import Path

from portfolio import PYTHON, LIBRARIES, CONTROLS

HERE = Path(__file__).parent


def read(name):
    with gzip.open(HERE / (name + ".json.gz")) as f:
        return json.load(f)


def render(data):
    rows = data["functions"]
    totals = {case: sum(r["cpu_ms"] for r in records) for case, records in rows.items()}
    lines = ["# Stock exclusive CPU heatmap", "",
             "Each cell gives the percentage of that workload’s profiled process CPU. "
             "Shading runs from ░ under 10% to ▒ under 30%, ▓ under 60% and █ at least 60%. "
             "A dot indicates zero. The last column gives the profiled cost of one invocation.",
             "", "Opcode and input columns overlap. They count the whole exclusive cost of functions "
             "containing that opcode or observed with that argument shape. A shape records positional "
             "arguments and the first element type for sequences. The reason table assigns one category "
             "per function. The full [machine-readable census](baseline.json.gz) includes all cells, "
             "adaptive opcodes, admission events and secondary evidence.", ""]
    for axis, title in (("reason", "Primary attribution"), ("opcode", "Opcode exposure"),
                        ("representation", "Observed input shapes")):
        cells = {r["label"]: r["ms"] for r in data["heatmap"] if r["axis"] == axis and r["label"]}
        if axis == "opcode":
            names = ["LOAD_ATTR", "STORE_ATTR", "CALL", "FOR_ITER", "BINARY_SUBSCR",
                     "BINARY_OP", "YIELD_VALUE", "POP_JUMP_IF_FALSE"]
        else:
            names = sorted(cells, key=lambda key: -sum(cells[key].get(c, 0) for c in PYTHON))[:8]
        lines.extend([f"## {title}", "", "|Workload|" + "|".join(names) + "|ms|",
                      "|---|" + "---:|" * (len(names)+1)])
        for case in PYTHON + LIBRARIES + CONTROLS:
            values = []
            for name in names:
                pct = 100*cells.get(name, {}).get(case, 0)/totals[case]
                shade = "░▒▓█"[sum(pct >= n for n in (10, 30, 60))]
                values.append(f"{shade} {pct:.1f}" if pct else "·")
            lines.append(f"|{case}|" + "|".join(values) + f"|{totals[case]:.2f}|")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    data = read("baseline")
    (HERE / "heatmap.md").write_text(render(data), encoding="utf8")
    for cohort in (PYTHON, LIBRARIES, CONTROLS):
        reasons = Counter()
        for case in cohort:
            for r in data["functions"][case]:
                reasons[r["reason"]] += r["cpu_ms"]
        print(round(reasons.total(), 3), [(k, round(v, 2)) for k, v in reasons.most_common()])
