"""End-to-end tests on unmodified third-party packages and epona CLI commands."""

from __future__ import annotations

import colorsys
import json
import subprocess
import sys

import haversine
import jsonschema
import pytest
import utm

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_unmodified_thirdparty_packages_parity():
    coords = [(37.7749 + i * 0.01, -122.4194 + i * 0.01) for i in range(50)]
    ref_hav = [haversine.haversine(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]
    ref_utm = [utm.from_latlon(lat, lon) for lat, lon in coords]
    ref_hsv = [colorsys.rgb_to_hsv(i / 50.0, 0.3, 0.7) for i in range(50)]

    schema = {
        "type": "object",
        "properties": {"lat": {"type": "number"}, "lon": {"type": "number"}},
        "required": ["lat", "lon"],
    }
    validator = jsonschema.Draft202012Validator(schema)

    with epona.install(hot_threshold=4, loop_threshold=2):
        got_hav = [haversine.haversine(coords[i], coords[i + 1]) for i in range(len(coords) - 1)]
        got_utm = [utm.from_latlon(lat, lon) for lat, lon in coords]
        got_hsv = [colorsys.rgb_to_hsv(i / 50.0, 0.3, 0.7) for i in range(50)]
        for lat, lon in coords:
            validator.validate({"lat": lat, "lon": lon})
        st = epona.stats()

    assert all(abs(a - b) < 1e-12 for a, b in zip(ref_hav, got_hav))
    assert got_utm == ref_utm
    assert got_hsv == ref_hsv
    assert st["tier2"]["hits"] >= 50
    assert st["tier3"]["native_hits"] > 0


def test_cli_run_profile_analyze_verify_and_module(tmp_path):
    script = tmp_path / "sample_app.py"
    script.write_text(
        "def compute(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i * 3 + 1\n"
        "    return s\n"
        "res = 0\n"
        "for _ in range(5):\n"
        "    res = compute(1000)\n"
        "print(res)\n",
        encoding="utf-8",
    )

    # 1. epona run --stats
    p_run = subprocess.run(
        [sys.executable, "-m", "epona", "run", "--stats", str(script)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert p_run.stdout.strip() == str(sum(i * 3 + 1 for i in range(1000)))
    assert "[epona]" in p_run.stderr

    # 2. epona --auto
    p_auto = subprocess.run(
        [sys.executable, "-m", "epona", "--auto", str(script)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert p_auto.stdout.strip() == p_run.stdout.strip()

    # 3. epona verify --json
    p_ver = subprocess.run(
        [sys.executable, "-m", "epona", "verify", "--json", str(script)],
        capture_output=True,
        text=True,
        check=True,
    )
    ver_data = json.loads(p_ver.stdout)
    assert ver_data["parity_passed"] is True

    # 4. epona analyze --json
    p_ana = subprocess.run(
        [sys.executable, "-m", "epona", "analyze", "--json", str(script)],
        capture_output=True,
        text=True,
        check=True,
    )
    ana_data = json.loads(p_ana.stdout)
    compute = next(item for item in ana_data["eligible"] if item["function"].endswith("compute"))
    assert compute["dispatch_mode"].startswith("precompiled:")

    # 5. epona profile --json
    p_prof = subprocess.run(
        [sys.executable, "-m", "epona", "profile", "--json", str(script)],
        capture_output=True,
        text=True,
        check=True,
    )
    prof_data = json.loads(p_prof.stdout)
    assert prof_data["core_available"] is True and prof_data["hook_available"] is True

    # 6. python -m epona -m <module>
    p_mod = subprocess.run(
        [sys.executable, "-m", "epona", "-m", "json.tool"],
        input='{"a": 1}',
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"a": 1' in p_mod.stdout


def test_idle_install_does_not_import_compiler_or_schema_adapters():
    import subprocess
    import sys

    subprocess.run([sys.executable, "-c", """
import sys, epona
rt = epona.install()
assert 'epona.tier3.compiler' not in sys.modules
assert 'epona.tier3.lifter' not in sys.modules
assert 'epona.tier2.descriptors' not in sys.modules
epona.uninstall()
assert 'epona.tier2.descriptors' not in sys.modules
from epona import BinaryLayout, Tier3Pipeline
"""], check=True)


def test_lab_subprocess_timing_and_backend(tmp_path):
    script = tmp_path / "lab_fixture.py"
    script.write_text(
        "def bitwise(n):\n"
        "    total = 0\n"
        "    for i in range(n):\n"
        "        total += (i * 3) ^ (i >> 2)\n"
        "    return total\n",
        encoding="utf-8",
    )
    result = subprocess.run([sys.executable, "-m", "epona", "lab", f"{script}:bitwise",
                             "--json", "--args", "[100]", "--blocks", "1", "--calls", "8"],
                            capture_output=True, text=True, check=True)
    report = json.loads(result.stdout)
    assert report["parity"]
    assert "FOR_ITER" in report["bytecode"]
    assert report["analysis"]["dispatch_mode"] == "ir-vm"
    assert report["analysis"]["vm"]["static_instructions"] > 0
    assert report["samples"][1]["warm_native_hits"] == 8
    assert report["samples"][1]["warm_guard_fails"] == 0
