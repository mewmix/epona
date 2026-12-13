#!/bin/bash
# Run at the repository root with locked cohort environments under $W.
set -eu
: "${W:=/tmp/wf}"
for name in c12 c14; do
    dest="$W/$name-src/epona"
    mkdir -p "$dest"
    cp -r src/epona/*.py src/epona/tier* "$dest/"
    "$W/$name/bin/python" - "$dest" <<'PY'
import sysconfig, sys
from pathlib import Path
sysconfig.get_config_vars()["LDSHARED"] = "gcc -shared"
from native.build_native import build_all
build_all(output_dir=Path(sys.argv[1]))
PY
done
