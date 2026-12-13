"""Profile stock first. Join code identities to a separate admission replay."""
import cProfile
import dis
import json
import pathlib
import runpy
import sys
import time
import types


def workloads():
    import pyperformance
    from babel.numbers import format_currency
    from chemicals.iapws import iapws97_region3_rho
    from django.template import Context, Engine
    from eth_utils import to_checksum_address
    import networkx as nx
    from packaging.version import Version
    import sympy

    path = pathlib.Path(pyperformance.__file__).parent / "data-files/benchmarks/bm_nbody/run_benchmark.py"
    nbody = runpy.run_path(str(path))
    graph = nx.karate_club_graph()
    template = Engine().from_string("{% for item in items %}{{ item }}{% endfor %}")
    ctx = Context({"items": ["<text>"] * 200}, use_l10n=False)
    x = sympy.Symbol("x")
    return {
        "nbody": lambda: nbody["advance"](.01, 200),
        "networkx": lambda: [nx.clustering(graph) for _ in range(8)],
        "sympy": lambda: [sympy.factor(x**4 - k**2) for k in range(1, 20)],
        "django": lambda: [template.render(ctx) for _ in range(8)],
        "babel": lambda: [format_currency(i, "USD", locale="en_US") for i in range(200)],
        "packaging": lambda: [Version(f"2.{i}.0rc2") for i in range(800)],
        "chemicals": lambda: [iapws97_region3_rho(649. + i % 6 * .01, 22.6e6) for i in range(2000)],
        "ethereum": lambda: [to_checksum_address(i.to_bytes(20, "big")) for i in range(200)],
    }


def inspect_code(code, decision):
    from epona.tier3.bytecode_frontend import _SUPPORTED_OPNAMES
    ops = list(dis.get_instructions(code))
    names = {i.opname for i in ops}
    tags = {
        "call": any(x.startswith("CALL") for x in names),
        "attribute": bool(names & {"LOAD_ATTR", "LOAD_METHOD"}),
        "dynamic": "unsupported_argument_types" in decision["events"]
        or decision["stage"] == "unsupported_local_or_operand",
        "allocation": any(x.startswith("BUILD_") for x in names),
        "edge": any(i.is_jump_target for i in ops),
        "exception": bool(code.co_exceptiontable),
        "mutation": bool(names & {"STORE_ATTR", "STORE_SUBSCR", "STORE_GLOBAL", "STORE_DEREF",
                                  "DELETE_ATTR", "DELETE_SUBSCR", "LIST_APPEND", "MAP_ADD"}),
        "iterator": bool(names & {"GET_ITER", "FOR_ITER", "RETURN_GENERATOR", "YIELD_VALUE"}),
        "opcode": bool(names - _SUPPORTED_OPNAMES),
    }
    # Upper bound for a scalar entry region. Count only completed stores.
    work = stored = slots = 0
    for i in ops:
        if i.opname == "BINARY_OP" and i.argrepr in ("+", "-", "*", "/"):
            work += 1
        elif i.opname == "STORE_FAST":
            stored = work
            slots += 1
        elif i.opname not in ("RESUME", "LOAD_FAST", "LOAD_CONST", "NOP"):
            break
    return dict(features=[k for k, v in tags.items() if v], prefix_ops=stored,
                stores=slots, boundary=i.opname, instructions=len(ops))


def profile_mpmath():
    from chemicals import iapws
    iapws.use_mpmath_backend()
    fn = iapws.iapws97_region3_n
    args = (649., 22.6e6)

    def run():
        for _ in range(2000):
            fn(*args)

    run()
    prof = cProfile.Profile(time.process_time)
    prof.runcall(run)
    import epona
    runtime = epona.install(enable_zig_jit=False, admission_diagnostics=True)
    run()
    rows = [dict(name=s.code.co_qualname, calls=s.callcount, self_ms=s.inlinetime * 1000,
                 path=s.code.co_filename, admission=runtime.tier3.admission(s.code))
            for s in sorted(prof.getstats(), key=lambda x: -x.inlinetime)
            if isinstance(s.code, types.CodeType)]
    print(json.dumps(dict(rows=rows, whole=runtime.analyze(fn, *args)), indent=2))
    epona.uninstall()


def main():
    cases = workloads()
    profiles = {}
    for name, run in cases.items():
        run()
        prof = cProfile.Profile(time.process_time)
        for _ in range(3):
            prof.runcall(run)
        profiles[name] = sorted(
            (s for s in prof.getstats() if isinstance(s.code, types.CodeType)
             and s.code.co_filename != __file__), key=lambda s: -s.inlinetime)[:30]

    import epona
    runtime = epona.install(enable_zig_jit=False, admission_diagnostics=True)
    for run in cases.values():
        for _ in range(3):
            run()
    rows = []
    for name, profile in profiles.items():
        for s in profile:
            code = s.code
            decision = runtime.tier3.admission(code)
            rows.append(dict(case=name, function=code.co_qualname, path=code.co_filename,
                             line=code.co_firstlineno, calls=s.callcount, self_ms=s.inlinetime*1000,
                             admission=decision, **inspect_code(code, decision)))
    epona.uninstall()
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    profile_mpmath() if "--mp" in sys.argv else main()
