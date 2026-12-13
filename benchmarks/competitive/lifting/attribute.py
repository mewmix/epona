"""Triage previously observed frames. Labels are hypotheses, never speedup estimates."""
import collections
import dis
import functools
import types
import tokenize
import csv
import gzip
import json
import os
from pathlib import Path

C = Path(__file__).resolve().parents[1]
W = Path(os.environ.get("FRONTIER", "/tmp/af-frontier"))/"benchmarks/competitive"
OUT = C/"results/lifting"


def label(name, category, stage, op, names, loops):
    if stage == "native_execution" or "native_hit" in stage:
        return "already native", stage
    if stage in ("unprofitable", "below_hotness_threshold"):
        return "insufficient computational work", stage
    if name in ("_ss", "covariance", "quantiles"):
        return "existing efficient algorithm", "single statistics pass or sorted quantiles"
    if name.startswith("_triangles_and_degree_iter"):
        return "unsupported container representation", "mutable neighbor sets on a graph object"
    if name == "evalAggregateJoin":
        return "unsupported element representation", "SPARQL group accumulators receive binding objects"
    if name == "decode_logs" or name.endswith(".decode_logs"):
        return "unsupported field projection", "ABI-dependent event decoding"
    if category == "I/O":
        return "insufficient computational work", "I/O boundary"
    if op.startswith(("STORE_ATTR", "STORE_SUBSCR", "DELETE_")) or {"update","append","add","extend"} & names:
        return "unsupported mutation", "write opcode or mutating method candidate"
    if category == "attribute" or op == "LOAD_ATTR":
        return "unsupported field projection", "unverified attribute semantics"
    if category == "dictionary" or op == "BINARY_SUBSCR":
        return "unsupported container representation", "mapping operations, no proven column"
    if category == "generator" or "<genexpr>" in name or "yield" in op.lower():
        return "unsupported iterator", "generator or iterator frame"
    if category in ("method", "dynamic calls") or "CALL" in op:
        return "unsupported callback", "dynamic dispatch"
    if category in ("string","serialization"):
        return "unsupported element representation", category
    if category in ("recursive","async","exception handling") or "JUMP" in op:
        return "unsupported control flow", category or op
    if loops or category == "container traversal":
        return "unsupported container representation", "iteration without proven stable exact domains"
    if category == "numeric":
        return "unsupported element representation", "numeric domain unproven, width unknown"
    return "insufficient computational work", "no repeated reduction evidenced"


@functools.lru_cache(None)
def opcodes(filename):
    # Match recorded locations against the exact release checkout. Never
    # attribute a source-only function to the profile.
    result = {}
    path = Path(filename)
    if not path.is_file():
        return result
    with tokenize.open(path) as source:
        stack = [compile(source.read(), filename, "exec", dont_inherit=True)]
    while stack:
        code = stack.pop()
        stack.extend(x for x in code.co_consts if type(x) is types.CodeType)
        result[code.co_firstlineno, code.co_qualname] = {i.opname for i in dis.get_instructions(code)}
    return result


def features(case, row):
    venv = "ape" if case in ("ape", "nested", "evm") else "c12"
    path = Path(os.environ.get("W","/tmp/wf"))/venv/"lib/python3.12/site-packages"/row["path"]
    if row["path"].startswith("rdflib/"):
        path = Path("/tmp/rdf")/row["path"]
    ops = opcodes(str(path)).get((row["line"],row["fn"]), set())
    priority = ("STORE_ATTR", "STORE_SUBSCR", "DELETE_SUBSCR", "YIELD_VALUE",
                "BINARY_SUBSCR", "CALL", "LOAD_ATTR", "POP_JUMP_IF_FALSE")
    op = next((k for k in priority if k in ops), "")
    return op, bool(ops)


def rows():
    with (W/"results/workload-frontier/hot.csv").open() as source:
        for r in csv.DictReader(source):
            reason, evidence = label(r["name"], r["category"], r["stage"], r["opcode"], set(), 0)
            yield dict(source="workload", barrier=reason, evidence=evidence, **r)
    with gzip.open(C/"results/algebraic/exposure.jsonl.gz","rt") as source:
        for panel in map(json.loads, source):
            if panel["mode"] != "profile":
                continue
            for case, run in panel["cases"].items():
                for r in run["executed"]:
                    names = set(r["names"])
                    loops = r["loops"]+r["generators"]
                    op, found = features(case,r)
                    reason, evidence = label(r["fn"], "", "", op, names, loops)
                    yield dict(source="algebraic", case=case, barrier=reason, evidence=evidence,
                               source_matched=found, opcode=op, reduction_review=loops >= 2 or "sum" in names, **r)


if __name__ == "__main__":
    counts = collections.Counter()
    with gzip.open(OUT/"attribution.jsonl.gz","wt") as log:
        for r in rows():
            counts[r["source"], r["barrier"]] += 1
            print(json.dumps(r), file=log)
    for k,v in sorted(counts.items()):
        print(*k,v)
