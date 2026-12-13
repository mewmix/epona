"""Recheck independent graph and binding workloads with admission enabled."""
import cProfile
import json
from pathlib import Path
import sys
import time

import epona
sys.path.extend(("/tmp/rdf", str(Path(__file__).resolve().parents[1])))
import algebraic_exposure as exposure
sys.path.insert(0, str(exposure.FRONTIER))


def check(name):
    fn, count = exposure.setup(name)
    expected = fn()
    prof = cProfile.Profile(time.process_time)
    for _ in range(count):
        assert prof.runcall(fn) == expected
    records = []
    with epona.install(enable_zig_jit=False, admission_diagnostics=True) as rt:
        for _ in range(count):
            assert fn() == expected
        total = 0
        for stat in prof.getstats():
            code = stat.code
            total += stat.inlinetime
            if isinstance(code,str):
                continue
            if not any(key in code.co_qualname for key in (
                    "_triangles_and_degree_iter", "AtlasView.", "graph.<locals>.<genexpr>",
                    "evalAggregateJoin", "Aggregator.update", "FrozenBindings.", "Counter.update",
                    "Mapping.keys", "Set.__and__")):
                continue
            records.append(dict(path=code.co_filename, line=code.co_firstlineno, fn=code.co_qualname,
                                calls=stat.callcount, self_s=stat.inlinetime,
                                admission=rt.tier3.admission(code)))
        plans = [r for r in rt.stats()["tier3"]["functions"]
                 if any(o.startswith(("aggregation:", "set_algebra:")) for o in r["optimizations"])]
    assert records
    return dict(name=name, stock_cpu_s=total, count=count, result=expected, plans=plans,
                records=sorted(records,key=lambda r:-r["self_s"]))


if __name__ == "__main__":
    print(json.dumps([check(n) for n in ("networkx","rdflib")]))
