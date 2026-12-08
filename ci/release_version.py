"""Derive a PEP 440 development version for a CI run, without changing Git history."""
from __future__ import annotations

import argparse
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def release_version(base: str, run_number: int) -> str:
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", base):
        raise ValueError(f"Expected a three-component release base, got {base!r}")
    if run_number < 1:
        raise ValueError("Run number must be positive")
    return f"{base}.dev{run_number}"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-number", required=True, type=int)
    p.add_argument("--write", action="store_true")
    p.add_argument("--expect")
    args = p.parse_args()
    path = ROOT / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    base = tomllib.loads(text)["project"]["version"]
    version = release_version(base, args.run_number)
    if args.expect and version != args.expect:
        raise SystemExit(f"Version mismatch: {version} != {args.expect}")
    if args.write:
        updated, count = re.subn(
            rf'(?m)^version = "{re.escape(base)}"$',
            f'version = "{version}"', text,
        )
        if count != 1 or tomllib.loads(updated)["project"]["version"] != version:
            raise SystemExit("Could not stamp project version")
        path.write_text(updated, encoding="utf-8")
    print(version)


if __name__ == "__main__":
    main()
