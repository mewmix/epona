#!/bin/bash
set -eu
P=$(echo "$W"/c14/lib/*/site-packages/pyperformance/data-files/benchmarks)
CC=gcc LDSHARED="gcc -shared" uv pip install --python "$W/c12/bin/python" --target "$W/extras/c12/bm_dulwich_log" -r "$P/bm_dulwich_log/requirements.txt"
uv pip freeze --python "$W/c12/bin/python" --target "$W/extras/c12/bm_dulwich_log" >"$F/locks/extra/c12/dulwich_log.txt"
cp -r "$P/bm_2to3/vendor" "$W/2to3"
uv pip install --python "$W/c14/bin/python" --target "$W/extras/c14/bm_2to3" "$W/2to3"
cd "$F"
python3 - <<'PY'
from official import *
with gzip.open(B/"repair.jsonl.gz","wt") as out:
    for n,c in (("dulwich_log","c12"),("concurrent_imap","c14"),("2to3","c14")):
        with tempfile.TemporaryDirectory(dir=W) as d:
            rec = worker(n,dict(definitions())[n],c,"stock",0,Path(d),overlay=W/"extras"/c/("bm_"+n))
            print(n,c,rec.get("error","ok"),flush=True)
            print(json.dumps(rec),file=out,flush=True)
PY
