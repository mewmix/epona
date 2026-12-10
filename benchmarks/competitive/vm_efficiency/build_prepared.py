"""Build the prepared-map prototype in an isolated native research checkout."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

from workloads import ROOT


def build(output, sanitize=False):
    for folder in ('native', 'src'):
        shutil.copytree(ROOT / folder, output / folder, dirs_exist_ok=True)
    linker = 'gcc -shared'
    if sanitize:
        linker += ' -fsanitize=address,undefined -fno-omit-frame-pointer'
        build_file = output / 'native' / 'build_native.py'
        build_file.write_text(build_file.read_text().replace('"ReleaseFast",', '"Debug", "-fno-stack-check",'))
    loader = ('import runpy,sysconfig; '
              f'sysconfig.get_config_vars()["LDSHARED"]={linker!r}; '
              'runpy.run_path("native/build_native.py", run_name="__main__")')
    subprocess.run([sys.executable, '-c', loader], cwd=output, check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--sanitize', action='store_true')
    args = parser.parse_args()
    build(args.output, args.sanitize)
