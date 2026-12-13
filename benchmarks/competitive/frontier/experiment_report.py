"""Paired experiment estimates including import and materialization costs."""
from compare import by, load, interval, paired

for (name,),rows in sorted(by(load("experiments"),"panel").items()):
    for baseline in ("stock","pre"):
        selected = [dict(r,mode="stock" if r["mode"]==baseline else "prototype")
                    for r in rows if r["mode"] in (baseline,"prototype")]
        for metric in ("process","warm"):
            def cost(row):
                return row["process"] if metric=="process" else row["warm"]["wall"]
            ratio = interval(paired(selected,"prototype",cost))
            print(name,baseline,metric,"%.3f [%.3f, %.3f]"%ratio)
