#!/usr/bin/env bash
set -eu
D=benchmarks/competitive/json_feasibility
R=benchmarks/competitive/results/fused-json
export EPONA_JSON_CORPORA=/tmp/fj-data EPONA_JSON_LAB=/tmp/fj-comp
for mode in wheel base; do
  export EPONA_JSON_FRONTIER=/tmp/fj-$mode
  if [[ "$mode" == base ]]; then export EPONA_JSON_FRONTIER=/tmp/fj-base/src; fi
  "$W/c12/bin/python" "$D/bench.py" --engine stock --engine frontier --samples 7 --calls 4 \
    --case pyperf-load --case requests-load --case django-load --case load-twitter \
    --case load-citm_catalog --case load-canada --case load-repeated --case load-unicode \
    --case load-api --case malformed --case hooks --output "/tmp/fj-$mode.json"
  gzip -nc "/tmp/fj-$mode.json" > "$R/$mode.json.gz"
done
gcc -O2 -fPIC -shared "$D/sample_pc.c" -o /tmp/fj-sampler.so
"$W/c12/bin/python" "$D/profile.py" --case load-twitter --case load-repeated --case load-canada \
    --case pyperf-load --case requests-load --case django-load --sampler /tmp/fj-sampler.so --output /tmp/fj-profile.json
gzip -nc /tmp/fj-profile.json > "$R/profile.json.gz"
