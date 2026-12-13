"""Audit every sample, including errors, before constructing any ratios."""
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

B = Path(__file__).resolve().parents[1] / "results/workload-frontier"


def load(label):
    with gzip.open(B/(label+".jsonl.gz"), "rt") as f:
        return [json.loads(line) for line in f]


def audit(rows):
    outputs = defaultdict(set)
    times = defaultdict(list)
    errors = defaultdict(set)
    for row in rows:
        key = (row["panel"],row["cohort"],row["mode"])
        times[key].append(row["process"])
        if row.get("exit") != 0 or "log" in row:
            errors[key].add(row.get("log", "failure")[-200:])
        for name, data in row.get("cases", {}).items():
            if "error" in data:
                errors[key+(name,)].add(data["error"][-150:])
            else:
                for phase in ("first", "warm"):
                    outputs[name].add(data[phase]["digest"])
        if "state" in row:
            outputs[row["panel"]].add(json.dumps(row["state"]["canonical"], sort_keys=True))
        if "help" in row:
            outputs["help"].add(row["help"])
    for key, series in sorted(times.items()):
        print(*key,len(series),round(median(series),4))
    print("Errors",dict(errors))
    print("Disagreements",{k:len(v) for k,v in outputs.items() if len(v)>1})
    return errors, outputs


if __name__ == "__main__":
    audit(load(sys.argv[1]))


def verify_ape(rows):
    assert all(r.get("exit")==0 for r in rows)
    assert len({r["help"] for r in rows if r["panel"]=="ape-help"})==1
    assert len({r["contracts"] for r in rows if r["panel"] in ("ape-compile","ape-cached")})==1
    scenarios = [r for r in rows if r["panel"] in ("ape-test","ape-foundry","ape-script")]
    assert len({json.dumps(r["state"]["canonical"],sort_keys=True) for r in scenarios})==1
    for panel in ("ape-test","ape-foundry","ape-script"):
        for key in ("trace","gas","signed_bytes"):
            assert len({r["state"][key] for r in scenarios if r["panel"]==panel})==1


def combined_tests():
    # The two Ape runs use independently randomized blocks, so assign distinct indices.
    return load("ape")+[dict(r,block=r["block"]+7) for r in load("ape-repeat")]
