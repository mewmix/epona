"""Regression test for native build command deployment-target propagation."""
import importlib.util
from pathlib import Path

import pytest


@pytest.mark.parametrize("override, configured, minimum", [
    ("11.0", "10.13", "11.0"),
    (None, "11.0", "11.0"),
])
def test_macos_deployment_target(monkeypatch, tmp_path, override, configured, minimum):
    path = Path(__file__).resolve().parents[1] / "native" / "build_native.py"
    spec = importlib.util.spec_from_file_location("epona_native_build_test", path)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setattr(build, "find_zig", lambda: "zig")
    monkeypatch.setattr(build, "_atomic_publish", lambda *a: None)
    monkeypatch.setattr(build.shutil, "which", lambda x: x)
    monkeypatch.setenv("SDKROOT", "/mock-sdk")
    monkeypatch.setenv("CXX", "clang++")
    monkeypatch.delenv("MACOSX_DEPLOYMENT_TARGET", raising=False)
    if override:
        monkeypatch.setenv("MACOSX_DEPLOYMENT_TARGET", override)
    values = {"MACOSX_DEPLOYMENT_TARGET": configured, "LDSHARED": "clang -bundle",
              "EXT_SUFFIX": ".so", "Py_GIL_DISABLED": False}
    monkeypatch.setattr(build.sysconfig, "get_config_var", values.get)
    monkeypatch.setattr(build.sysconfig, "get_path", lambda key: "/mock-include")
    calls = []
    monkeypatch.setattr(build.subprocess, "run", lambda cmd, **kw: calls.append((cmd, kw["env"].copy())))
    build.build_all(output_dir=tmp_path / "out")
    assert len(calls) == 5
    assert all(env["MACOSX_DEPLOYMENT_TARGET"] == minimum for _, env in calls)
    assert f"native-macos.{minimum}" in calls[0][0]
    assert all(f"-mmacosx-version-min={minimum}" in cmd for cmd, _ in calls[1:])
