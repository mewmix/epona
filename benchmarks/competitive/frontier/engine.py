"""External process bootstrap. Keep the timed import boundary explicit."""
import sys
import time


def start(mode, **extra):
    begin = time.perf_counter()
    runtime = None
    if mode == "cinder":
        import cinderx
        import cinderx.jit

        cinderx.init()
        cinderx.jit.auto()
        runtime = cinderx.jit
        assert runtime.is_enabled()
    elif mode == "pypy":
        assert sys.implementation.name == "pypy"
    elif mode != "stock":
        import epona

        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        if mode != "import":
            assert mode in ("pre", "jit", "persistent", "t1", "t2", "t3")
            runtime = epona.install(
                enable_zig_jit=mode in ("jit", "persistent"),
                enable_tier1=mode not in ("t2", "t3"),
                enable_tier2=mode not in ("t1", "t3"),
                enable_tier3=mode not in ("t1", "t2"),
                **extra,
            )
    return runtime, time.perf_counter() - begin


def report(mode, runtime):
    if mode == "cinder":
        return dict(enabled=runtime.is_enabled(), compiled=len(runtime.get_compiled_functions()),
                    compile_ms=runtime.get_compilation_time())
    if runtime is None:
        return {}
    stats = runtime.stats()
    stats["tier3"].pop("functions", None)
    return stats


def probe(n):
    total = 0
    for i in range(n):
        total += i * i
    return total


if __name__ == "__main__":
    import json
    import platform

    mode = sys.argv[1]
    runtime, bootstrap = start(mode)
    for _ in range(10000):
        assert probe(100) == 328350
    info = report(mode, runtime)
    if mode == "cinder":
        info.update(probe_compiled=runtime.is_jit_compiled(probe),
                    calls=runtime.get_compile_after_n_calls(), bytecodes=runtime.get_compile_after_n_bytecodes())
        assert info["probe_compiled"]
    print(json.dumps(dict(version=sys.version, implementation=platform.python_implementation(),
                          mode=mode, bootstrap_s=bootstrap, info=info)))
