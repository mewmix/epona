"""Identical Python workloads for transparent engines and runtime configurations."""

import json


def range_sum(n):
    total = 0
    for value in range(n):
        total += value
    return total


def range_affine(start, stop, step, scale, bias, seed):
    total = seed
    for value in range(start, stop, step):
        total += value * scale + bias
    return total


def range_floor(start, stop, step, scale, bias, divisor, seed):
    total = seed
    for value in range(start, stop, step):
        total += (scale * value + bias) // divisor
    return total


def sequence_sum(values):
    total = 0
    for value in values:
        total += value
    return total


def validate_records(validator, records):
    for record in records:
        validator.validate(record)
    return len(records)


def decode_json(document):
    return json.loads(document)


def setup(name):
    if name.startswith("ethereum-"):
        from ethereum_workloads import setup as setup_ethereum

        return setup_ethereum(name)
    if name == "range_sum":
        return range_sum, (200_000,)
    if name == "range_affine":
        return range_affine, (150_000, -150_000, -3, 7, -19, 42)
    if name == "sequence_sum":
        return sequence_sum, (list(range(-25_000, 25_000)),)

    records = [{"name": f"row-{i}", "index": i, "active": i % 2 == 0} for i in range(256)]
    if name == "json_decode":
        return decode_json, (json.dumps(records),)
    if name == "jsonschema":
        from jsonschema import Draft202012Validator

        validator = Draft202012Validator({
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 1},
                "index": {"type": "integer", "minimum": 0},
                "active": {"type": "boolean"},
            },
            "required": ["name", "index", "active"],
            "additionalProperties": False,
        })
        return validate_records, (validator, records)
    raise ValueError(f"Unknown workload {name!r}")


WORKLOADS = ("range_sum", "range_affine", "sequence_sum", "jsonschema", "json_decode")
