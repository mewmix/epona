"""Check both import histories without assuming a particular decoder policy."""
import json
import sys
from engine import start
from chain import setup

runtime, _ = start(sys.argv[1])
from ethereum_workloads import setup as upstream
before = setup("malformed")()
fn, args = upstream("ethereum-ape-calldata")
fn(*args)
after = setup("malformed")()
print(json.dumps(dict(mode=sys.argv[1], isolated=before, after_calldata=after)))
