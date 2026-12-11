"""Measure unchanged batched algebra across application inputs."""

from __future__ import annotations

import argparse
import contextlib
import dis
import functools
import hashlib
import importlib.metadata
import itertools
import json
import math
import platform
import random
import re
import statistics
import sys
import types
from pathlib import Path

from bitset_algebra import measure, overlap, stdlib_inputs


ROOT = Path(__file__).resolve().parents[2]


def all_pairs(rows):
    return rows, list(itertools.combinations(range(len(rows)), 2))


def graph_neighborhoods():
    import networkx as nx

    graph = nx.les_miserables_graph()
    return all_pairs([set(graph[node]) for node in graph])


def dependency_graph():
    import networkx as nx
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    graph = nx.DiGraph()
    for distribution in importlib.metadata.distributions():
        source = canonicalize_name(distribution.metadata['Name'])
        graph.add_node(source)
        for item in distribution.requires or ():
            requirement = Requirement(item)
            if requirement.marker is None or requirement.marker.evaluate({'extra': ''}):
                graph.add_edge(source, canonicalize_name(requirement.name))
    return graph


def dependency_overlap():
    graph = dependency_graph()
    return all_pairs([set(graph.successors(node)) for node in graph])


def text_incidence():
    documents = sorted((ROOT / 'docs').rglob('*.md'))
    return all_pairs([set(re.findall(r'\b\w+\b', path.read_text().lower())) for path in documents])


def constraint_supports():
    # Feasible times for jobs and available times for shared resources.
    # Each declared compatibility edge needs the size of the intersection.
    rng = random.Random(707)
    jobs = [set(rng.sample(range(288), 60 + i % 24)) for i in range(96)]
    resources = [set(rng.sample(range(288), 70 + i % 16)) for i in range(64)]
    constraints = [(i, len(jobs) + j) for i, j in itertools.product(range(len(jobs)), range(len(resources)))
                   if (i + j) % 5 != 0]
    return jobs + resources, constraints


def fasta_kmer_overlap(path):
    lines = path.read_bytes().splitlines()
    if not lines or not lines[0].startswith(b'>') or any(line.startswith(b'>') for line in lines[1:]):
        raise ValueError('expected a single FASTA record')
    sequence = b''.join(lines[1:]).upper()
    window, k = 1200, 8
    return all_pairs([{sequence[i:i + k] for i in range(start, start + window - k + 1)}
                      for start in range(0, len(sequence) - window + 1, window)])


def code_objects(code):
    yield code
    for value in code.co_consts:
        if type(value) is types.CodeType:
            yield from code_objects(value)


def compiler_def_use():
    # Count shared local names between definitions and uses in each function.
    # Scoping IDs by code object avoids spurious cross-function matches.
    rows, pairs = [], []
    for path in sorted((ROOT / 'src/epona/tier3').glob('*.py')):
        for code in code_objects(compile(path.read_bytes(), str(path), 'exec')):
            instructions = list(dis.get_instructions(code))
            edges = [0] + [i for i, ins in enumerate(instructions) if i and ins.is_jump_target] + [len(instructions)]
            if len(edges) < 4:
                continue
            scopes = []
            for start, stop in itertools.pairwise(edges):
                ins = instructions[start:stop]
                definitions = {item.argval for item in ins if item.opname == 'STORE_FAST'}
                uses = {item.argval for item in ins if item.opname in ('LOAD_FAST', 'LOAD_FAST_CHECK', 'LOAD_FAST_BORROW')}
                scopes.append(len(rows))
                rows.extend((definitions, uses))
            pairs.extend((source, target + 1) for source in scopes for target in scopes)
            if len(pairs) >= 48_000:
                return rows, pairs
    return rows, pairs


def run_case(factory, repeats):
    import epona
    from epona.native_loader import hook
    from time import perf_counter_ns

    rows, pairs = factory()
    expected = overlap(rows, pairs)
    if not pairs:
        raise ValueError('expected at least one pair')
    samples = {mode: [] for mode in ('stock', 'existing_epona', 'adaptive')}
    telemetry = {'adaptive': [], 'existing_epona': []}
    description = None
    rng = random.Random(2718)
    calls = max(1, min(50, math.ceil(40000 / len(pairs))))
    for _ in range(repeats):
        order = list(samples)
        rng.shuffle(order)
        for mode in order:
            runtime = contextlib.nullcontext() if mode == 'stock' else epona.install(
                enable_set_algebra=mode == 'adaptive', enable_zig_jit=False, enable_disk_cache=False,
            )
            with runtime as active:
                for _ in range(4):
                    result = overlap(rows, pairs)
                assert result == expected
                before = hook.code_stats(overlap.__code__) or {} if active else {}
                start = perf_counter_ns()
                for _ in range(calls):
                    result = overlap(rows, pairs)
                elapsed = perf_counter_ns() - start
                assert result == expected
                samples[mode].append(elapsed / calls / 1e6)
                if active:
                    after = hook.code_stats(overlap.__code__) or {}
                    telemetry[mode].append({key: after.get(key, 0) - before.get(key, 0)
                                            for key in ('hits', 'guard_fails')})
                    if mode == 'adaptive' and description is None:
                        description = active.tier3.analyze_callable(overlap, (rows, pairs))
    return dict(workload=factory.__name__, rows=len(rows), pairs=len(pairs), calls_per_sample=calls,
                parity=True, samples_ms=samples, medians_ms={k: statistics.median(v) for k, v in samples.items()},
                telemetry=telemetry, analysis=description)


def qualify_dag(repeats):
    import networkx as nx
    from epona.native_loader import core

    graph = nx.condensation(dependency_graph())

    def stock():
        return {node: len(nx.descendants(graph, node)) for node in graph}

    def bitsets():
        return core._dag_descendant_counts(graph._succ)

    assert stock() == bitsets()
    samples = measure({'stock': stock, 'native_csr': bitsets}, repeats)
    return dict(workload='installed dependency components', vertices=len(graph), edges=graph.number_of_edges(),
                parity=True, samples_ms=samples, medians_ms={k: statistics.median(v) for k, v in samples.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=5)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--fasta', type=Path, help='Optional single-record FASTA for exact 8-mer overlap')
    args = parser.parse_args()
    workloads = (stdlib_inputs, graph_neighborhoods, dependency_overlap,
                 text_incidence, constraint_supports, compiler_def_use)
    report = dict(machine=platform.machine(), python=sys.version,
                  workloads=[run_case(f, args.repeats) for f in workloads], dag=qualify_dag(args.repeats))
    if args.fasta:
        factory = functools.partial(fasta_kmer_overlap, args.fasta)
        factory.__name__ = fasta_kmer_overlap.__name__
        result = run_case(factory, args.repeats)
        result.update(input=args.fasta.name, input_sha256=hashlib.sha256(args.fasta.read_bytes()).hexdigest())
        report['workloads'].append(result)
    output = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(output)
    print(output, end='')


if __name__ == '__main__':
    main()
