"""Reversible, workload-scoped counterfactuals. Never imported by Epona or baseline workers."""
from collections.abc import KeysView
import copy
import gzip
import inspect
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time

import apps
import bench
import engine


def validation(fn):
    # A sufficient success check for the fixed unmodified array schema. Replay errors upstream.
    from epona import compile_json_schema
    from epona.native_loader import GUARD_FALLBACK
    cells = inspect.getclosurevars(fn).nonlocals
    validator, rows = cells["validator"], cells["rows"]
    schema = copy.deepcopy(validator.schema)
    subset = copy.deepcopy(schema)
    patterns = []
    for key,spec in subset["items"]["properties"].items():
        if "pattern" in spec:
            patterns.append((key,re.compile(spec.pop("pattern"))))
            spec["type"] = "string"
    checker = compile_json_schema(subset)
    assert checker and patterns

    def run():
        if validator.schema == schema and checker.try_check(rows) is not GUARD_FALLBACK:
            if all(pattern.search(row[key]) for row in rows for key,pattern in patterns):
                return []
        return fn()
    return run


def combine(rules):
    # Fuse only contiguous, capture-free matches with identical flags and no state changes.
    from pygments.token import _TokenType

    def batch(group):
        if len(group)<2:
            yield from group
            return
        tokens = [item[1] for item in group]
        regex = re.compile("|".join("("+m.__self__.pattern+")" for m,_,_ in group),
                           group[0][0].__self__.flags)

        def emit(lexer, match):
            yield match.start(),tokens[match.lastindex-1],match.group()
        yield regex.match,emit,None

    pending = []
    for match,token,transition in rules:
        pat = getattr(match,"__self__",None)
        if (isinstance(pat,re.Pattern) and not pat.groups and type(token) is _TokenType
                and transition is None and "(?" not in pat.pattern):
            if pending and pending[0][0].__self__.flags!=pat.flags:
                yield from batch(pending)
                pending = []
            pending.append((match,token,transition))
        else:
            yield from batch(pending)
            pending = []
            yield match,token,transition
    yield from batch(pending)


def lexer(fn):
    cells = inspect.getclosurevars(fn).nonlocals
    factory = cells["PythonLexer"]
    original = factory()._tokens
    table = {key:list(combine(rules)) for key,rules in original.items()}
    assert sum(map(len,table.values())) < sum(map(len,original.values()))

    def run():
        instance = factory()
        instance._tokens = table
        return cells["highlight"](cells["source"],instance,cells["HtmlFormatter"]())
    return run


def intersections(fn):
    # Only this worker's known callback-free, integer-keyed graph fixture.
    saved = KeysView.__and__

    def intersect(a,b):
        if type(a) is KeysView and type(b) is KeysView:
            return set(a._mapping) & set(b._mapping)
        return saved(a,b)

    def run():
        KeysView.__and__ = intersect
        try:
            return fn()
        finally:
            KeysView.__and__ = saved
    return run


FACTORIES = dict(jsonschema=validation,pygments=lexer,networkx=intersections)
REPEATS = dict(jsonschema=128,pygments=48,networkx=24)


def trial(name, mode):
    runtime,bootstrap = engine.start("pre" if mode=="prototype" else mode)
    t = time.perf_counter()
    original = apps.setup(name)
    fn = FACTORIES[name](original) if mode=="prototype" else original
    setup = time.perf_counter()-t
    first = bench.measure(fn,(),1)
    warm = bench.measure(fn,(),REPEATS[name])
    assert first["digest"]==warm["digest"]
    return dict(bootstrap=bootstrap,setup=setup,first=first,warm=warm,stats=engine.report(mode,runtime))


def run():
    os.sched_setaffinity(0,{0})
    rng = random.Random(870)
    with gzip.open(bench.B/"experiments.jsonl.gz","wt") as out:
        for block in range(7):
            jobs = [(n,m) for n in FACTORIES for m in ("stock","pre","prototype")]
            rng.shuffle(jobs)
            for name,mode in jobs:
                with tempfile.TemporaryDirectory(dir=bench.W) as d:
                    env = dict(os.environ,PYTHONPATH=str(bench.W/"c12-src"),PYTHONHASHSEED="42",EPONA_CACHE_DIR=d)
                    t = time.perf_counter()
                    raw = subprocess.check_output([bench.W/"c12/bin/python",Path(__file__).resolve(),name,mode],
                                                  cwd=d,env=env)
                    row = dict(process=time.perf_counter()-t,block=block,panel=name,mode=mode,**json.loads(raw))
                    print(json.dumps(row),file=out,flush=True)


if __name__=="__main__":
    if len(sys.argv)==1:
        run()
    else:
        print(json.dumps(trial(*sys.argv[1:])))
