#!/bin/bash
# Read-only smoke check. Never include public RPC latency in scores.
set -eu
: "${W:?Set W to the frontier workspace}"
url=https://ethereum-rpc.publicnode.com
block=${1:-$(curl --fail -sS --max-time 10 -H 'Content-Type: application/json' \
    --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' "$url" |
    python -c 'import json,sys;print(int(json.load(sys.stdin)["result"],16))')}
echo "block=$block"
anvil --host 127.0.0.1 --port 18545 --fork-url "$url" --fork-block-number "$block" \
    --accounts 0 --chain-id 31337 --silent &
child=$!
trap 'kill "$child" 2>/dev/null || true; wait "$child" || true' EXIT
for i in $(seq 1 30); do
    kill -0 "$child"
    if curl -s --max-time 1 -H 'Content-Type: application/json' \
        --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' \
        http://127.0.0.1:18545 >/dev/null; then break; fi
    sleep 1
done
kill -0 "$child"
cd "$W/compiled"
for mode in stock pre cinder; do
    PYTHONPATH="$W/c14-src:$F" "$W/ape-c14/bin/python" - "$mode" "$block" <<'PY'
import sys
import engine
mode = sys.argv[1]
runtime, _ = engine.start(mode)
import ape
with ape.networks.parse_network_choice("ethereum:local:http://127.0.0.1:18545") as provider:
    height = ape.chain.blocks.height
    assert height == int(sys.argv[2])
    token = ape.Contract('0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2', abi=[
        dict(type='function', name=name, inputs=[], outputs=[dict(type=kind, name='')],
             stateMutability='view')
        for name, kind in [('decimals', 'uint8'), ('symbol', 'string')]
    ])
    result = token.decimals(), token.symbol()
    assert result == (18, 'WETH')
    print(mode, height, result)
PY
done
