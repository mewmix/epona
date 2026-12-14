"""Cold import and exclusive semantic stage timings, in isolated subprocesses."""
import json
import subprocess
import sys
import time

clock = time.process_time_ns


def helper(x):
    return (x - 10) * 3


def reduction(xs):
    return sum(helper(x) ** 2 for x in xs)


def window(xs, width):
    return [max(xs[i:i+width]) for i in range(len(xs)-width+1)]


def probe(fn):
    import epona
    from epona.tier3 import pipeline

    args = (list(range(12000)),) if fn is reduction else (list(range(3000)), 64)
    start = clock()
    from epona.tier3 import semantic
    cold = clock() - start
    totals = dict(import_ns=cold, normalize=0, ir=0, interproc=0, rewrite=0, plan=0, guards=0)
    current = []

    def time_method(owner, name, stage):
        original = getattr(owner, name)

        def timed(*a, **kw):
            current.append([clock(), 0])
            try:
                return original(*a, **kw)
            finally:
                start, children = current.pop()
                elapsed = clock() - start
                totals[stage] += elapsed - children
                if current:
                    current[-1][1] += elapsed

        setattr(owner, name, timed)

    for module in (semantic.frontend, semantic.interproc):
        time_method(module, 'normalize_bytecode', 'normalize')
    time_method(semantic, 'lift_to_semantic_ir', 'ir')
    time_method(semantic.InterproceduralAnalyzer, 'resolve_and_inline_call', 'interproc')
    time_method(semantic.SemanticRewriter, 'rewrite_function', 'rewrite')
    time_method(semantic.SemanticPlanner, 'plan', 'plan')
    for name in vars(semantic.GuardSet):
        if name.startswith('watch_') or name in ('__init__', 'merge', 'is_valid'):
            time_method(semantic.GuardSet, name, 'guards')
    time_method(semantic.planner, '_make_guarded_runner', 'guards')
    begin = clock()
    _, plan = semantic.optimize_semantic(fn.__code__, args, fn.__globals__, fn.__builtins__, fn)
    assert plan.guards.is_valid()
    total = clock() - begin
    active = (not hasattr(pipeline, '_qualified_semantic')
              or pipeline._qualified_semantic(fn.__code__, args, fn.__globals__, fn.__builtins__))
    return dict(totals, case=fn.__name__, default_allowed=active, analysis_ns=total,
                strategy=plan.strategy)


if __name__ == '__main__':
    if len(sys.argv) > 1:
        print(json.dumps(probe(globals()[sys.argv[1]])))
    else:
        for _ in range(7):
            for case in ('window', 'reduction'):
                subprocess.run([sys.executable, __file__, case], check=True)
