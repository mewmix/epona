#!/bin/bash
# Optional stock dependency retry. Keep each benchmark's requirements out of the panel venv.
set -eu
F=$(realpath "$(dirname "$0")")
for c in c12 c14; do
    python="$W/$c/bin/python"
    for name in tornado_http coverage sqlglot_v2 docutils asyncio_websockets html5lib tomli_loads sqlalchemy_imperative dask genshi xdsl sphinx dulwich_log fastapi mako chameleon crypto_pyaes; do
        path="$W/extras/$c/bm_$name"
        mkdir -p "$path"
        lock="$F/locks/extra/$c/$name.txt"
        if [ "$name" = dulwich_log ] && [ "$c" = c12 ]; then
            continue
        fi
        if [ -e "$lock" ]; then
            req="$lock"
        else
            req=$(echo "$W/$c"/lib/*/site-packages/pyperformance/data-files/benchmarks/bm_"$name"/requirements.txt)
        fi
        echo "$c $name"
        if timeout 90 uv pip install --python "$python" --target "$path" -r "$req" > "$path/install.log" 2>&1; then
            mkdir -p "$(dirname "$lock")"
            uv pip freeze --python "$python" --target "$path" >"$lock"
        else
            tail -5 "$path/install.log" | cut -c1-200
        fi
    done
done
