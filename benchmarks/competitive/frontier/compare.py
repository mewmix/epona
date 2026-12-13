"""Paired block medians and percentile intervals on whole blocks."""
from collections import defaultdict
import math
from statistics import median
import sys
from check import load,combined_tests


def paired(group, mode, metric):
    base = {r["block"]:metric(r) for r in group if r["mode"] == "stock"}
    other = {r["block"]:metric(r) for r in group if r["mode"] == mode}
    assert len(base) >= 7 and base.keys()==other.keys()
    return [base[i]/other[i] for i in sorted(base)]


def interval(series):
    # Exact percentile bootstrap of the median for odd n, via order statistics.
    n = len(series)
    ordered = sorted(series)
    assert n%2 == 1
    for i in range(1,n+1):
        p = i/n
        cdf = sum(math.comb(n,k)*p**k*(1-p)**(n-k) for k in range(n//2+1,n+1))
        if cdf >= 0.025:
            return median(series),ordered[i-1],ordered[-i]


def by(rows, *keys):
    grouped = defaultdict(list)
    for row in rows:
        grouped[tuple(row[k] for k in keys)].append(row)
    return grouped


def official(rows):
    for (cohort,),group in sorted(by(rows,"cohort").items()):
        for mode in ("pre","jit","cinder" if cohort=="c14" else "pypy"):
            rates = []
            for (name,),items in sorted(by(group,"panel").items()):
                rate = interval(paired(items,mode,lambda r:r["warm"]))
                print(cohort,mode,name,*[round(x,3) for x in rate])
                rates.append(rate[0])
            print(cohort,mode,"geomean",round(math.prod(rates)**(1/len(rates)),3),"median",round(median(rates),3))


if __name__=="__main__":
    rows = combined_tests() if sys.argv[1]=="ape-all" else load(sys.argv[1])
    if sys.argv[1] in ("official","steady"):
        official(rows)
    else:
        for key,items in sorted(by(rows,"cohort","panel").items()):
            if sys.argv[1]=="ape-tiers":
                for mode in sorted({r["mode"] for r in items}):
                    print(mode,interval(paired(items,mode,lambda r:r["process"])))
                continue
            print(*key, *[tuple(round(x,3) for x in interval(paired(items,m,lambda r:r["process"])))
                          for m in ("pre","jit")])
