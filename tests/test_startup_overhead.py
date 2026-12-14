"""Phase 4 startup isolation, lazy routing, and direct C GC scan tests."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest


def _run_py(code: str) -> str:
    p = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return p.stdout.strip()


def test_import_and_install_avoid_heavy_stdlib_modules():
    out = _run_py(
        """
import sys
initial = set(sys.modules)
import epona
rt = epona.install(enable_zig_jit=False, enable_disk_cache=False,
                   enable_record_loops=True, enable_object_vm=True)
heavy = [
    "functools", "collections", "importlib", "dis", "inspect",
    "epona.tier3.pipeline", "epona.tier1.registry", "epona.tier1.app_hooks",
]
loaded = [m for m in heavy if m in sys.modules and m not in initial]
stats = rt.stats()
epona.uninstall()
import json
print(json.dumps({"loaded": loaded, "installed_ok": isinstance(stats, dict)}))
"""
    )
    data = json.loads(out)
    assert data["installed_ok"] is True
    assert data["loaded"] == [], f"Unexpected eagerly loaded modules: {data['loaded']}"


def test_lazy_stdlib_hooks_activate_post_install():
    out = _run_py(
        """
import io, json, sys
import epona
rt = epona.install(enable_zig_jit=False, enable_disk_cache=False, enable_library_pipelines=True)

from dataclasses import dataclass, asdict
import csv, statistics

@dataclass
class Row:
    a: int
    b: str

dc_res = asdict(Row(1, "x"))
csv_res = list(csv.DictReader(io.StringIO("k,v\\n1,2\\n3,4\\n")))
st_res = statistics.stdev([1.0, 2.0, 3.0, 4.0, 5.0])
s = rt.stats()
t1_hits = s["tier1"]["hits"]
epona.uninstall()
print(json.dumps({
    "dc": dc_res,
    "csv": csv_res,
    "st": round(st_res, 6),
    "t1_hits": t1_hits,
    "reg_loaded": "epona.tier1.registry" in sys.modules,
}))
"""
    )
    data = json.loads(out)
    assert data["dc"] == {"a": 1, "b": "x"}
    assert data["csv"] == [{"k": "1", "v": "2"}, {"k": "3", "v": "4"}]
    assert abs(data["st"] - 1.581139) < 1e-5
    if sys.version_info[:2] == (3, 12):
        assert data["t1_hits"] >= 3
    assert data["reg_loaded"] is False


def test_pre_imported_stdlib_and_repeat_install_cycles():
    out = _run_py(
        """
import io, json
from dataclasses import dataclass, asdict
import csv, statistics
import epona

@dataclass
class Item:
    x: int

for cycle in range(3):
    rt = epona.install(enable_zig_jit=False, enable_disk_cache=False, enable_library_pipelines=True)
    assert asdict(Item(cycle)) == {"x": cycle}
    assert list(csv.DictReader(io.StringIO("a\\n1\\n"))) == [{"a": "1"}]
    assert statistics.variance([1.0, 2.0, 3.0]) == 1.0
    epona.uninstall()

assert asdict(Item(99)) == {"x": 99}
assert list(csv.DictReader(io.StringIO("a\\n9\\n"))) == [{"a": "9"}]
assert statistics.variance([1.0, 2.0, 3.0]) == 1.0
print("OK")
"""
    )
    assert out == "OK"


def test_explicit_tier_access_and_direct_gc_scan_existing_function():
    out = _run_py(
        """
import json, sys
import epona

# Define a hot function BEFORE epona.install() to exercise direct C GC scan
def pre_existing_sum(rows):
    total = 0.0
    for r in rows:
        total += r["x"] * r["y"]
    return total

rows = [{"x": float(i), "y": 1.5} for i in range(256)]
expected = pre_existing_sum(rows)

rt = epona.install(enable_zig_jit=False, enable_disk_cache=False,
                   enable_record_loops=True, enable_object_vm=True)
for _ in range(4):
    got = pre_existing_sum(rows)
assert got == expected
t1 = rt.tier1
t3 = rt.tier3
hits = rt.stats()["summary"]["total_native_hits"]
installed = (t1._installed, t3._installed)
epona.uninstall()
assert not t1._installed and not t3._installed
print(json.dumps({"hits": hits, "t1_ok": installed[0], "t3_ok": installed[1]}))
"""
    )
    data = json.loads(out)
    assert data["t1_ok"] is True
    assert data["t3_ok"] is True
    if sys.version_info[:2] == (3, 12):
        assert data["hits"] > 0


def test_frozen_stdlib_code_never_compiled():
    out = _run_py(
        """
import json, pathlib
import epona
rt = epona.install(enable_zig_jit=False, enable_disk_cache=False,
                   enable_record_loops=True, enable_object_vm=True)
for i in range(40):
    _ = pathlib.Path(f"/tmp/fake_{i}/a/b").parent.name
specs = []
if "tier3" in rt.__dict__:
    specs = [c.co_filename for c in rt.tier3._specialized_codes.values()
             if (c.co_filename or "").startswith("<frozen ")]
epona.uninstall()
print(json.dumps({"frozen_specs": specs}))
"""
    )
    data = json.loads(out)
    assert data["frozen_specs"] == []


@pytest.mark.skipif(not __import__("epona").HOOK_AVAILABLE, reason="requires native hook")
def test_tier_access_before_compilation_does_not_leak_hook():
    assert _run_py("""
import epona
for _ in range(4):
    rt = epona.install(enable_zig_jit=False)
    assert rt.tier3._installed and epona.hook.get_stats()["enabled"]
    epona.uninstall()
    assert not rt.tier3._installed and not epona.hook.get_stats()["enabled"]
print("ok")
""") == "ok"


def test_reload_custom_finder_and_parallel_imports():
    assert _run_py("""
import sys, importlib, concurrent.futures, epona
class Finder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'statistics':
            import csv
        return None

finder = Finder()
sys.meta_path.insert(0, finder)
initial = list(sys.meta_path)
rt = epona.install(enable_library_pipelines=True, enable_zig_jit=False)
assert epona.install() is rt
with concurrent.futures.ThreadPoolExecutor(3) as pool:
    mods = list(pool.map(importlib.import_module, ['statistics', 'dataclasses', 'csv']))
statistics = mods[0]
assert statistics.variance([1., 2., 3.]) == 1.
assert rt.stats()['tier1']['by_kernel_hits'].get('statistics._ss')
assert all('_WrapLoader' not in repr(m.__loader__) for m in mods)
importlib.reload(statistics)
new = statistics._ss
epona.uninstall()
assert statistics._ss is new
assert sys.meta_path == initial
print('ok')
""") == "ok"


def test_failed_and_circular_import_preserve_import_state():
    assert _run_py("""
import sys, importlib, importlib.util, epona
class Loader:
    def create_module(self, spec):
        return None
    def exec_module(self, mod):
        assert importlib.import_module('statistics') is mod
        raise ImportError('fixture')
class Finder:
    def find_spec(self, fullname, path, target=None):
        if fullname == 'statistics':
            return importlib.util.spec_from_loader(fullname, Loader())
finder = Finder()
sys.meta_path.insert(0, finder)
with epona.install(enable_library_pipelines=True):
    try:
        import statistics
    except ImportError as exc:
        assert exc.args == ('fixture',)
    else:
        raise AssertionError
    assert 'statistics' not in sys.modules
    sys.meta_path.remove(finder)
    import statistics
    assert statistics.variance([2., 3., 4.]) == 1.
print('ok')
""") == "ok"


def test_activation_rollback_and_overlapping_owners():
    assert _run_py("""
import sys, epona, statistics
initial = list(sys.meta_path)
rt = epona.AcceleratorRuntime(epona.AccelConfig(enable_library_pipelines=True))
def fail(name, mod):
    raise ValueError('activation')
rt._activate_stdlib_fast = fail
try:
    rt.install()
except ValueError as exc:
    assert exc.args == ('activation',)
else:
    raise AssertionError
assert not rt.is_installed and sys.meta_path == initial
assert not epona.hook.get_stats()['enabled']
with epona.install() as first:
    try:
        epona.AcceleratorRuntime().install()
    except RuntimeError:
        pass
    else:
        raise AssertionError
    assert first.is_installed
assert sys.meta_path == initial
print('ok')
""") == "ok"
