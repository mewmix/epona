"""Executed upstream discovery on local, deterministic inputs. No timers for qualification."""
import cProfile
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.extend(("/tmp/sl-alg", "/tmp/sl-ds", "/tmp/sl-pkgs"))
OUT = Path(__file__).resolve().parents[1]/"results/lifting"


def cases():
    import numpy as np
    import pandas as pd
    import empyrical
    from intervaltree import IntervalTree
    from machine_learning.dbscan import dbscan
    from deap.benchmarks import sphere
    from scratch.linear_algebra import dot
    from sympy.polys.rootoftools import ComplexRootOf
    from more_itertools import distinct_permutations
    from constraint import Problem, AllDifferentConstraint
    from cerberus import Validator
    from bitcoin.core import CTransaction, CTxOut
    from scipy.stats import rankdata
    from maths.euclidean_distance import euclidean_distance_no_np
    from maths.joint_probability_distribution import expectation

    x = [i % 19-9 for i in range(4096)]
    y = x[::-1]
    series = pd.Series(np.array(x)/10000)
    tree = IntervalTree.from_tuples((i*10, i*10+31, i) for i in range(2048))
    puzzle = Problem()
    puzzle.addVariables("abcd", range(6))
    puzzle.addConstraint(AllDifferentConstraint())
    validator = Validator({"amount":{"type":"integer","min":0}})
    tx = CTransaction(vout=[CTxOut(i+1) for i in range(256)])
    yield "finance", lambda: float(empyrical.max_drawdown(series)), "NumPy cumulative maximum"
    yield "time_series", lambda: float(series.rolling(32).mean().sum()), "pandas native rolling window"
    yield "spatial", lambda: dbscan([x[j:j+512] for j in range(48)], 50., 2), "length guard and zip distance"
    yield "genomic_intervals", lambda: [len(tree.overlap(i,i+23)) for i in range(0,20000,50)], "indexed tree, observable sets"
    yield "numerical", lambda: euclidean_distance_no_np(x,y), "zip difference then Python exponent"
    yield "ranking", lambda: rankdata(x).tolist(), "SciPy array ranking"
    yield "recommendation_dot", lambda: dot(x,y), "length assertion then zip dot"
    yield "enumeration", lambda: sum(1 for _ in distinct_permutations('aabbccdd')), "stateful iterator"
    yield "constraint", lambda: len(puzzle.getSolutions()), "mutating search"
    yield "blockchain", lambda: tx.GetHash().hex(), "binary serialization and native hash"
    yield "statistics", lambda: expectation(x, [1/len(x)]*len(x)), "float weights, decline"
    yield "validation", lambda: sum(validator.validate({'amount':v}) for v in x[:512]), "mutable validation state"
    yield "objective", lambda: sphere(x), "single squared moment and tuple result"
    yield "multiplicity", lambda: ComplexRootOf._count_roots([(None,None,2)]*512), "unpacked integer field"


def ethereum():
    from eth_abi import encode, decode
    from eth_account import Account
    from eth_utils import keccak
    schema = ["address","uint256"]
    raw = [encode(schema, ["0x"+"11"*20, (1 << 190)+i]) for i in range(256)]
    tx = dict(nonce=0,gas=21000,gasPrice=10**9,to="0x"+"11"*20,value=10**20,chainId=1337)
    yield "event", lambda: [decode(schema,x) for x in raw], "ABI decoding, 191-bit values"
    yield "transaction", lambda: keccak(Account.sign_transaction(tx,b"\x11"*32).raw_transaction).hex(), "local signed transaction, serialization"


if __name__ == "__main__":
    eth = "eth" in sys.argv
    results = {}
    for name, fn, boundary in (ethereum() if eth else cases()):
        prof = cProfile.Profile(time.process_time)
        value = prof.runcall(fn)
        rows = sorted((s for s in prof.getstats() if hasattr(s.code,"co_filename")), key=lambda s:-s.inlinetime)
        results[name] = dict(reason=boundary, digest=hashlib.sha256(repr(value).encode()).hexdigest(),
                             functions=[(s.code.co_filename.split("site-packages/")[-1],s.code.co_firstlineno,
                                         s.code.co_qualname,s.callcount,s.inlinetime) for s in rows[:12]])
        print(name,rows[0].code.co_qualname)
    (OUT/("eth.json" if eth else "discovery.json")).write_text(json.dumps(results, indent=1)+"\n")
