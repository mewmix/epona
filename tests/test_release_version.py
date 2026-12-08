import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "release_version", Path(__file__).resolve().parents[1] / "ci" / "release_version.py"
)
version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(version)


def test_release_version_is_deterministic_and_monotonic():
    assert version.release_version("0.1.0", 12) == "0.1.0.dev12"
    assert version.release_version("0.1.0", 13) == "0.1.0.dev13"


@pytest.mark.parametrize("base, run", [("0.1", 1), ("0.1.0.dev1", 1), ("0.1.0", 0)])
def test_rejects_invalid_version_input(base, run):
    with pytest.raises(ValueError):
        version.release_version(base, run)
