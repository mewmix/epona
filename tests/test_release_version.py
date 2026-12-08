import importlib.util
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_version", ROOT / "ci" / "release_version.py")
version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(version)


def test_release_version_is_deterministic_monotonic_and_pep440():
    v12 = version.release_version("0.1.0", 12)
    v13 = version.release_version("0.1.0", 13)
    assert v12 == "0.1.0.dev12"
    assert v13 == "0.1.0.dev13"
    assert Version(v12) < Version(v13) < Version("0.1.0")
    assert Version(v12).is_devrelease


@pytest.mark.parametrize("base, run", [("0.1", 1), ("0.1.0.dev1", 1), ("0.1.0", 0), ("0.1.0", -5)])
def test_rejects_invalid_version_input(base, run):
    with pytest.raises(ValueError):
        version.release_version(base, run)


def test_release_version_stamp_cli_in_isolated_checkout(tmp_path):
    (tmp_path / "ci").mkdir()
    shutil.copy2(ROOT / "ci" / "release_version.py", tmp_path / "ci" / "release_version.py")
    shutil.copy2(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    out = subprocess.check_output(
        [sys.executable, str(tmp_path / "ci" / "release_version.py"), "--run-number", "42", "--write", "--expect", "0.1.0.dev42"],
        text=True,
    ).strip()
    assert out == "0.1.0.dev42"
    stamped = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert stamped == "0.1.0.dev42"
    # Second write without base version must fail closed
    res = subprocess.run(
        [sys.executable, str(tmp_path / "ci" / "release_version.py"), "--run-number", "43", "--write"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
