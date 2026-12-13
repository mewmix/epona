#!/bin/bash
# Source from the repository root. Requires Linux x86_64, uv 0.13.9, npm, gcc and curl.
set -eu
export W=${W:-/tmp/wf}
export F=$PWD/benchmarks/competitive/frontier B=$PWD/benchmarks/competitive/results/workload-frontier
export HOME="$W/home" PATH="$W/bin:$PATH" EPONA_CACHE_DIR="$W/cache" UV_PYTHON_INSTALL_DIR="$W/python"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mkdir -p "$HOME/.solcx" "$W/bin"
uv python install --no-bin 3.12.14 3.14.10 pypy@3.12.14
for pair in c12:3.12.14 c14:3.14.10 pp:pypy@3.12.14 ape:3.12.14; do
    envdir="$W/${pair%:*}"
    uv venv --python "${pair#*:}" "$envdir"
    uv pip sync --python "$envdir/bin/python" "$F/locks/${pair%:*}.txt"
done
cp benchmarks/competitive/ethereum/package*.json "$W/"
npm ci --prefix "$W" --ignore-scripts
ln -sf "$W/node_modules/@foundry-rs/anvil-linux-amd64/bin/anvil" "$W/bin/anvil"
curl -fsSL 'https://binaries.soliditylang.org/linux-amd64/solc-linux-amd64-v0.8.28+commit.7893614a' -o "$HOME/.solcx/solc-v0.8.28"
echo "9a0fb7e0db2c0641dbae1c5cc645dc686820c83af516226abb1c0a2f76636f25  $HOME/.solcx/solc-v0.8.28" | sha256sum -c -
echo "b47362d2159aa0f2f575320e5e529bb5a91093cb62dc6bd30c0022018aa9f738  $W/bin/anvil" | sha256sum -c -
chmod +x "$HOME/.solcx/solc-v0.8.28"
bash "$F/build.sh"
bash "$F/qualify.sh"
