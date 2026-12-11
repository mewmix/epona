"""Numeric components and end-to-end workloads for the existing JSON runner."""

import csv
from io import StringIO
import json
import logging
import random


def rows():
    rng = random.Random(521)
    return tuple((i, rng.randrange(-2**63, 2**63), rng.uniform(-180, 180), rng.random() * 1e-19)
                 for i in range(4096))


def numeric_setup(case, module):
    data = rows()
    text = module.number_text if module is not None else str
    parse = module.number_parse if module is not None else float
    if case == 'numeric-json-load':
        raw = json.dumps([dict(idx=i, total=n, position=x, delta=y) for i, n, x, y in data])
        return json.loads, (raw,), len(data), len(raw)
    if case == 'numeric-json-dump':
        records = [dict(idx=i, total=n, position=x, delta=y) for i, n, x, y in data]
        return json.dumps, (records,), len(data), None
    if case == 'numeric-str-int':
        ints = tuple(value for row in data for value in row[:2])
        return lambda: list(map(text, ints)), (), len(ints), None
    if case == 'numeric-str-float':
        floats = tuple(value for row in data for value in row[2:])
        return lambda: list(map(text, floats)), (), len(floats), None
    if case == 'numeric-float-parse':
        strings = tuple(str(value) for row in data for value in row[2:])
        return lambda: list(map(parse, strings)), (), len(strings), sum(map(len, strings))
    if case == 'numeric-csv':
        def write():
            output = StringIO(newline='')
            writer = csv.writer(output)
            writer.writerows(map(text, row) for row in data)
            return output.getvalue()

        return write, (), len(data), None
    if case == 'numeric-logging':
        formatter = logging.Formatter('%(levelname)s %(message)s')
        record = logging.LogRecord('numeric', logging.INFO, 'worker', 1, '%s %s %s %s', (), None)

        def emit():
            output = StringIO()
            for row in data:
                record.args = tuple(map(text, row))
                output.write(formatter.format(record))
                output.write('\n')
            return output.getvalue()

        return emit, (), len(data), None
    raise ValueError(f'Unknown numeric case {case}')
