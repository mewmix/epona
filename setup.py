"""Build platform wheels with the native core and, on GIL-enabled CPython 3.11-3.15, frame hook."""
from pathlib import Path
import runpy
import sys
import sysconfig

from setuptools import Distribution, setup
from setuptools.command.build_py import build_py


class NativeDistribution(Distribution):
    def has_ext_modules(self):
        # The wheel contains native libraries. Never label it py3-none-any.
        return True


class BuildNativePy(build_py):
    def run(self):
        super().run()
        root = Path(__file__).resolve().parent
        build = runpy.run_path(str(root / "native" / "build_native.py"))
        destination = Path(self.build_lib).resolve() / "epona"
        # Stamp only the wheel build tree, without importing metadata on startup.
        init = destination / "__init__.py"
        source = init.read_text(encoding="utf-8")
        init.write_text(source.replace('__version__ = "0.1.0"',
                                       f'__version__ = "{self.distribution.get_version()}"'),
                        encoding="utf-8")
        # Never package stale native libraries from a previous local build.
        for pattern in ("_epona_core.*", "_epona_hook.*"):
            for path in destination.glob(pattern):
                if path.is_file():
                    path.unlink()
        files = build["build_all"](output_dir=destination)
        supports_hook = (
            (3, 11) <= sys.version_info[:2] < (3, 16)
            and not bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
        )
        expected = 2 if supports_hook else 1
        if len(files) != expected or not all(p.is_file() for p in files):
            raise RuntimeError("Native wheel build did not produce required extensions")


setup(distclass=NativeDistribution, cmdclass={"build_py": BuildNativePy})
