"""Verify every native object/library's recorded macOS minimum against its wheel tag."""
import argparse
from pathlib import Path
import re
import subprocess


def minimum_versions(output):
    command = None
    versions = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 2:
            continue
        if fields[0] == "cmd":
            command = fields[1]
        elif ((command == "LC_BUILD_VERSION" and fields[0] == "minos")
              or (command == "LC_VERSION_MIN_MACOSX" and fields[0] == "version")):
            versions.append(version(fields[1]))
            command = None
    if not versions:
        raise ValueError("No macOS minimum version load commands")
    return versions


def version(value):
    parts = tuple(int(x) for x in value.split("."))
    return (parts + (0, 0, 0))[:3]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("wheel", type=Path)
    p.add_argument("binaries", type=Path, nargs="+")
    args = p.parse_args()
    match = re.search(r"-macosx_(\d+)_(\d+)_", args.wheel.name)
    if not match:
        p.error("Expected a macOS wheel tag")
    target = tuple(map(int, match.groups())) + (0,)
    for path in args.binaries:
        output = subprocess.check_output(["xcrun", "otool", "-l", str(path)], text=True)
        versions = minimum_versions(output)
        print(f"{path.name}: {versions}; wheel minimum {target}", flush=True)
        if any(v > target for v in versions):
            raise SystemExit(f"Deployment target exceeds wheel tag: {path.name}")


if __name__ == "__main__":
    main()
