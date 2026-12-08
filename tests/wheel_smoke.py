"""Installed-wheel smoke test; runs outside the checkout without Zig."""
import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, hook

assert sys.implementation.name == "cpython"
assert sys.version_info[:2] == (3, 12)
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


# Even with the default JIT option enabled, unavailable Zig must not prevent
# structural native dispatch or safe fallback for unmatched code.
with patch("epona.tier3.compiler.find_zig_executable", return_value=None):
    with epona.install(cache_dir=Path(__import__("tempfile").mkdtemp()),
                       hot_threshold=4, loop_threshold=2) as rt:
        xs = list(range(1000))
        for _ in range(8):
            assert sum_loop(xs) == 499500
            assert triangle(101) == 5050
        assert hook.code_stats(sum_loop.__code__)["hits"] > 0
        assert rt.stats()["tier3"]["zig_compiled"] == 0
print("Installed native wheel: compiler-free native dispatch and fallback verified")
