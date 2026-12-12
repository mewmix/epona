"""Build Markdown and machine-readable, paired results from unfiltered worker records."""
import csv
import json
from statistics import geometric_mean,median
from compare import by,interval,paired
from check import load,B



def summary(group,metric,mode):
    if any("error" in r or "log" in r or r.get("exit") for r in group if r["mode"] in ("stock",mode)):
        return None
    return interval(paired(group,mode,metric))


def fmt(triple):
    if triple is None:
        return "—"
    return "%.3f× [%.3f, %.3f]" % triple


def delta(row,name):
    keys = list(row["cases"])
    index = keys.index(name)
    now = row["cases"][name]["cumulative"]
    previous = row["cases"][keys[index-1]]["cumulative"] if index else {}
    return [now[tier][key]-previous.get(tier,{}).get(key,0) for tier,key in
            (("tier1","hits"),("tier2","hits"),("tier3","native_hits"))]


def applications():
    samples = load("libraries")+load("crypto-checked")
    census = {r["case"]:r for r in load("census")}
    out = ["# Library transactions","",
           "Stock is median wall time in µs per warm transaction. Other columns show median paired stock/runtime ratios with 95% bootstrap intervals. Higher is faster. A dash indicates a missing comparison. PyPy uses Python 3.12, CinderX uses 3.14.",
           "", "Coverage is the median count of Tier 1 / 2 / 3 hits in the precompiled case window including setup and first call. The last column gives the largest stock self CPU entry under profiling, including built-ins. See coverage.json and boundaries.json for separate timed diagnostics.",""]
    records = []
    for (cohort,),group in sorted(by(samples,"cohort").items()):
        out += [f"## {dict(c12='CPython 3.12.14',c14='CPython 3.14.10',ape='Ethereum on CPython 3.12.14')[cohort]}","",
                "| Application | Stock µs | Epona pre | Epona Zig | CinderX | PyPy | Native hits | Top CPU entry |",
                "|---|---:|---:|---:|---:|---:|---:|---|"]
        for name in sorted(set().union(*(r["cases"] for r in group))):
            rows = [r for r in group if name in r["cases"]]
            hits = list(map(median,zip(*(delta(r,name) for r in rows if r["mode"]=="pre"))))
            hot = census[name]["rows"][0]
            share = hot["self_s"]/sum(census[name]["cpu"].values())
            for phase in ("first","warm"):
                def metric(r):
                    d = r["cases"][name][phase]
                    return d["wall"]*1e6/d["calls"]
                stock = median(metric(r) for r in rows if r["mode"]=="stock")
                text = [name, "%.2f"%stock]
                for mode in ("pre","jit","cinder","pypy"):
                    subset = [r for r in rows if r["mode"]==mode]
                    rate = None
                    if subset and all("error" not in r["cases"][name] for r in subset):
                        assert len(subset)==7
                        rate = summary(rows,metric,mode)
                        records.append([cohort,name,phase,mode,stock,median(map(metric,subset)),*rate])
                    text.append(fmt(rate))
                if phase=="warm":
                    text += ["/".join(map(str,hits)), "`"+hot["name"].replace("|","/")+"` %.1f%%"%(100*share)]
                    out.append("| "+" | ".join(text)+" |")
        out.append("")
    (B/"LIBRARIES.md").write_text("\n".join(out))
    with (B/"transactions.csv").open("w") as f:
        writer = csv.writer(f,lineterminator="\n")
        writer.writerow("cohort case phase mode stock_us other_us speedup low high".split())
        writer.writerows(records)


def independent(labels):
    rows = sum((load(label) for label in labels),[])
    result = []
    out = ["# Official worker results","",
           "Each cell gives median paired warm speedup and a 95% bootstrap interval. See the CSV for first value, worker process wall and RSS. Only task zero of a multi-task definition was run. Missing worker results are listed separately.",""]
    for (cohort,),groups in sorted(by(rows,"cohort").items()):
        modes = ["pre","jit","pypy" if cohort=="c12" else "cinder"]
        out += ["## "+cohort,"","| Definition | "+" | ".join(modes)+" |","|---|---:|---:|---:|"]
        series = {m:[] for m in modes}
        for (name,),group in sorted(by(groups,"panel").items()):
            assert len(group)==28
            text = [name]
            for mode in modes:
                for metric in ("first","process","rss","warm"):
                    rate = summary(group,lambda r:r[metric],mode)
                    if rate:
                        stock,other = (median(r[metric] for r in group if r["mode"]==m) for m in ("stock",mode))
                        result.append([cohort,name,mode,metric,stock,other,*rate])
                text.append(fmt(rate))
                if rate:
                    series[mode].append((rate[0],name))
            out += ["| "+" | ".join(text)+" |"]
        for label,fn in [("Count",len),("Geometric mean",geometric_mean),("Median",median)]:
            out.append("| "+label+" | "+" | ".join((str(len(series[m])) if fn is len else "%.3f"%fn([s for s,_ in series[m]])) for m in modes)+" |")
        out += ["| Worst | "+" | ".join("%.3f× %s"%min(series[m]) for m in modes)+" |",""]
    stem = "steady" if labels==["steady"] else "independent"
    (B/(stem+".md")).write_text("\n".join(out))
    with (B/(stem+".csv")).open("w") as f:
        writer = csv.writer(f,lineterminator="\n")
        writer.writerow("cohort definition mode metric stock other ratio low high".split())
        writer.writerows(result)


if __name__=="__main__":
    applications()
    independent(["steady"])
    independent(["official","extended","additional"])
