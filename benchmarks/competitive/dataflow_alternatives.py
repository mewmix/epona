"""Equivalent JSON aggregation via alternative APIs on the common benchmark domain."""

import io
import json
import os
import subprocess


def implementation(name, aggregate):
    if name == "orjson":
        import orjson

        return lambda doc: aggregate(orjson.loads(doc))
    if name == "msgspec":
        import msgspec

        decoder = msgspec.json.Decoder()
        return lambda doc: aggregate(decoder.decode(doc))
    if name == "simdjson":
        import simdjson

        parser = simdjson.Parser()
        return lambda doc: aggregate(parser.parse(doc, recursive=True))
    if name == "polars":
        import polars as pl

        def calculate(doc):
            frame = pl.read_json(io.StringIO(doc), schema={"keep": pl.Int64, "amount": pl.Int64})
            selected = frame.filter(pl.col("keep") > 0)
            return selected.select((pl.col("amount") * 3 - 1).sum(), pl.len()).row(0)

        return calculate
    if name == "duckdb":
        import duckdb

        conn = duckdb.connect(":memory:", config={"threads": 1})
        query = """
            SELECT coalesce(sum(row.amount * 3 - 1), 0), count(*)
            FROM unnest(from_json(?, '[{"keep":"BIGINT","amount":"BIGINT"}]')) AS records(row)
            WHERE row.keep > 0
        """
        return lambda doc: conn.execute(query, (doc,)).fetchone()
    if name in ("numpy", "numba"):
        import numpy as np

        def columns(doc):
            rows = json.loads(doc)
            return (np.fromiter((r["keep"] for r in rows), dtype=np.int64, count=len(rows)),
                    np.fromiter((r["amount"] for r in rows), dtype=np.int64, count=len(rows)))

        if name == "numpy":
            def calculate(doc):
                keep, amount = columns(doc)
                selected = amount[keep > 0]
                return int(selected.sum()) * 3 - selected.size, selected.size

            return calculate

        from numba import njit

        @njit
        def reduce(keep, amount):
            total = count = 0
            for i in range(keep.size):
                if keep[i] > 0:
                    total += amount[i] * 3 - 1
                    count += 1
            return total, count

        return lambda doc: reduce(*columns(doc))
    if name == "zig":
        executable = os.environ["EPONA_BENCH_ZIG_REFERENCE"]

        def calculate(doc):
            output = subprocess.check_output([executable], input=doc, text=True)
            return tuple(json.loads(output))

        return calculate
    raise ValueError(f"Unknown comparison API {name!r}")
