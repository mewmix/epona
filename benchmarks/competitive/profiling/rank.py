"""Summarize the admission join. Preserve all rows and stage information in the source."""
from collections import Counter
import csv
import json
from check import B, load


def reason(row):
    if row.get("specialization"):
        return row["specialization"][-1]["reason"]
    return row.get("static_reason") or row["stage"]


def main():
    profiles = load("census")
    allocations = {row["case"]:row for row in load("allocations")}
    totals = {}
    with (B/"hot.csv").open("w") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["case","rank","self_cpu_pct","calls","file","line","name","category","stage","reason","opcode"])
        for d in profiles:
            case = d["case"]
            rows = [r for r in d["rows"] if r["file"]]
            counts = Counter(event for r in rows for event in r["events"])
            counts["python_code_objects"] = len(rows)
            counts["with_native_hits"] = sum(r["native_hits"]>0 for r in rows)
            counts["no_observed_native_hits"] = len(rows)-counts["with_native_hits"]
            counts["with_guard_failure"] = sum(r["guard_fails"]>0 for r in rows)
            for row in rows:
                for backend in set(item["tier"] for item in row["specialization"]):
                    counts[backend] += 1
            cpu = sum(d["cpu"].values())
            totals[case] = dict(code_counts=counts,stages=d["counts"],
                                profile_cpu=cpu,profile_self_seconds=d["cpu"],
                                t3_native_pct=100*d["native_ns"]/d["replay_ns"],
                                allocation=allocations[case],replay_stats=d["stats"])
            for rank,row in enumerate(rows[:20],1):
                filename = row["file"].split("/site-packages/")[-1]
                writer.writerow([case,rank,round(100*row["self_s"]/cpu,4),row["calls"],filename,
                                 row["line"],row["name"],row["category"],row["stage"],
                                 reason(row),row.get("opcode","")])
    (B/"coverage.json").write_text(json.dumps(totals,indent=2,sort_keys=True)+"\n")


if __name__=="__main__":
    main()
