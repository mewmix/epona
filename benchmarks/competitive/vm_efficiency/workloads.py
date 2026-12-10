"""Existing frontier fixtures, loaded without changing their function bodies."""

import ast
import importlib.util
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
VM_CASES = ('leibniz', 'sieve', 'fib', 'fnv', 'squares', 'trig', 'division',
            'spectral_norm', 'fannkuch_8', 'fannkuch_9')
CONTROLS = ('polynomial', 'recurrence', 'json_decode', 'deltablue')
EVOLUTION_CASES = ('evolution_polynomial', 'evolution_affine', 'evolution_geometric')


def source_function(path, name):
    module = ast.parse(path.read_text(), filename=str(path))
    functions = [node for node in ast.walk(module) if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(functions) != 1:
        raise ValueError(f'Expected one function {name} in {path}')
    namespace = {'math': math, '__name__': 'vm_fixtures'}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[name]


def public_module(name):
    import pyperformance

    path = Path(pyperformance.__file__).resolve().parent / 'data-files' / 'benchmarks' / f'bm_{name}' / 'run_benchmark.py'
    spec = importlib.util.spec_from_file_location(f'bm_{name}', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setup(case):
    """Return target, timed inputs, small warmup inputs, code targets, timed repeats."""
    p5 = ROOT / 'benchmarks' / 'competitive' / 'p5_vm_math_bench.py'
    tests = ROOT / 'tests' / 'test_ir_vm_and_math.py'
    fixtures = {
        'leibniz': (p5, 'leibniz_pi', (200_000,), (200,), 20),
        'sieve': (p5, 'sieve_primes', (100_000,), (100,), 20),
        'fib': (p5, 'fib_rec', (28,), (10,), 10),
        'fnv': (p5, 'bytes_fnv1a', (bytes(range(256)) * 256,), (b'abc',), 30),
        'squares': (tests, 'build_squares', (50_000,), (20,), 20),
        'trig': (tests, 'trig_stats', ([i * 0.1 for i in range(30_000)],), ([0.1, 0.2],), 20),
        'division': (tests, 'div_loop', (list(range(-35_000, 35_000)), 7), ([-10, 11], 7), 20),
        'polynomial': (p5, 'poly_cubic', (200_000,), (20,), 10),
        'recurrence': (p5, 'fib_iter_mod', (200_000, 1_000_000_007), (20, 1_000_000_007), 10),
    }
    if case in fixtures:
        path, name, inputs, small, rounds = fixtures[case]
        fn = source_function(path, name)
        return fn, inputs, small, [fn], rounds
    if case in EVOLUTION_CASES:
        path = Path(__file__).with_name('evolution_contracts.py')
        fixtures = {
            'evolution_polynomial': ('ascending', (1, 20000, 4, 7), (1, 40, 4, 7)),
            'evolution_affine': ('affine', (200000, 3, 1, 7), (30, 3, 1, 7)),
            'evolution_geometric': ('geometric', (200000, 4, 1, 2), (30, 4, 1, 2)),
        }
        name, args, small = fixtures[case]
        fn = source_function(path, name)
        return fn, args, small, [fn], 20
    if case == 'spectral_norm':
        mod = public_module(case)

        def spectral():
            # Same kernel and outer loop as the frontier Checkpoint 6C worker.
            u = [1] * 130
            for _ in range(10):
                v = mod.eval_AtA_times_u(u)
                u = mod.eval_AtA_times_u(v)
            return sum(u)

        return spectral, (), None, [mod.part_A_times_u, mod.part_At_times_u], 4
    if case.startswith('fannkuch_'):
        mod = public_module('fannkuch')
        n = int(case[-1])
        return mod.fannkuch, (n,), (5,), [mod.fannkuch], 5 if n == 8 else 2
    if case == 'json_decode':
        raw = json.dumps([{'name': f'row-{i}', 'index': i, 'active': i % 2 == 0} for i in range(256)])

        def decode(text):
            return json.loads(text)

        return decode, (raw,), (raw,), [decode], 500
    if case == 'deltablue':
        mod = public_module(case)
        return mod.delta_blue, (100,), (100,), [], 10
    raise ValueError(f'Unknown workload {case}')
