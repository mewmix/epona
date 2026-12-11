"""Installed-wheel smoke test; runs outside the checkout without Zig."""
import importlib.util
import sys
import sysconfig
from pathlib import Path
from unittest.mock import patch

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, hook
from optimization_workloads import qualify

assert sys.implementation.name == "cpython"
assert (3, 11) <= sys.version_info[:2] < (3, 16)
assert not sysconfig.get_config_var("Py_GIL_DISABLED"), "Free-threaded CPython is unsupported"
assert CORE_AVAILABLE and HOOK_AVAILABLE, "Wheel must contain both native extensions"
assert importlib.util.find_spec("ziglang") is None, "Wheel unexpectedly requires Zig"
assert "site-packages" in Path(epona.__file__).parts, epona.__file__


def sum_loop(xs):
    total = 0
    for x in xs:
        total += x
    return total


def triangle(n):
    total = 0
    for i in range(n):
        total += i
    return total


def bitwise_sum(n):
    total = 0
    for i in range(n):
        total += i ^ 1
    return total


def unsupported_text_operation(value):
    return value.removeprefix("test:")


# Even with the default JIT option enabled, unavailable Zig must not prevent
# structural native dispatch or safe fallback for unmatched code.
cache_dir = Path(__import__("tempfile").mkdtemp())
with patch("epona.tier3.compiler.find_zig_executable", return_value=None):
    with epona.install(cache_dir=cache_dir,
                       hot_threshold=4, loop_threshold=2) as rt:
        xs = list(range(1000))
        for _ in range(8):
            assert sum_loop(xs) == 499500
            assert triangle(101) == 5050
            assert bitwise_sum(101) == 5051
            assert unsupported_text_operation("test:fallback") == "fallback"
        assert hook.code_stats(sum_loop.__code__)["hits"] > 0
        assert hook.code_stats(triangle.__code__)["hits"] > 0
        assert hook.code_stats(bitwise_sum.__code__)["hits"] > 0
        assert (hook.code_stats(unsupported_text_operation.__code__) or {}).get("hits", 0) == 0
        assert rt.stats()["tier3"]["zig_compiled"] == 0
    qualify(cache_dir)
print("Installed native wheel: compiler-free native dispatch and fallback verified")
