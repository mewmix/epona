"""Stock-only diagnostic. Use exclusive time to avoid double charging nested calls."""
from collections import Counter
import cProfile
import gzip
import json
import os
from pathlib import Path
import sys
import time
from lifecycle import launch


def bucket(name,file):
    if any(k in name for k in ("posix.open","posix.stat","posix.lstat","posix.listdir",
                                 "posix.scandir","posix.read","posix.write","_io.FileIO","_io.Buffered","_io.open")):
        return "filesystem_or_fd"
    if "socket." in name or "select." in name:
        return "socket_or_select"
    if "waitpid" in name or file.endswith("/subprocess.py"):
        return "subprocess_or_wait"
    if "importlib" in file or "builtins.__import__" in name:
        return "import_machinery"
    if "/site-packages/eth/" in file or "/site-packages/trie/" in file:
        return "evm_or_trie"
    if "/ape_foundry/" in file or "/ape_test/" in file or "/eth_tester/" in file:
        return "provider_python"
    if not file:
        return "other_native_or_builtin"
    return "other_python"


task, kind, filename = sys.argv[1:]
timer = time.process_time if kind=="cpu" else time.perf_counter
p = cProfile.Profile(timer=timer)
result = p.runcall(launch,task)
buckets = Counter()
hot = []
for entry in sorted(p.getstats(), key=lambda e:-e.inlinetime):
    code = entry.code
    name = getattr(code,"co_qualname",str(code))
    file = getattr(code,"co_filename","")
    category = bucket(name,file)
    buckets[category] += entry.inlinetime
    if len(hot)<100 or category=="provider_python":
        hot.append(dict(name=name,file=file,line=getattr(code,"co_firstlineno",None),calls=entry.callcount,
                        exclusive=entry.inlinetime,inclusive=entry.totaltime,bucket=category))
with gzip.open(filename,"wt") as f:
    json.dump(dict(task=task,timer=kind,phases=result,buckets=buckets,hot=hot),f)
