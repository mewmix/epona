import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def checker():
    path = Path(__file__).resolve().parents[1] / "benchmarks/competitive/fused_json/check_macos_target.py"
    spec = importlib.util.spec_from_file_location("check_macos_target", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_version_commands(checker):
    assert checker.minimum_versions("cmd LC_BUILD_VERSION\n platform 1\n minos 11.0\n sdk 27.0\n"
                                    "cmd LC_VERSION_MIN_MACOSX\n version 10.13\n sdk 10.15\n") == [
        (11, 0, 0), (10, 13, 0)]
    assert checker.version("27.0") > checker.version("11.0")


def test_missing_commands(checker):
    with pytest.raises(ValueError):
        checker.minimum_versions("cmd LC_SEGMENT_64\n")
