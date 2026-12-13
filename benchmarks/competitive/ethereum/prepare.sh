#!/bin/bash
# Run once after frontier/setup.sh from a clean $W.
set -eu
python3 benchmarks/competitive/ethereum/prepare.py
cp -r "$W/fixture" "$W/compiled"
(cd "$W/compiled" && "$W/ape/bin/ape" compile)
