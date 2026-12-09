"""Differential contract checks and incompatible-library probes."""

import argparse
from contextlib import nullcontext
from decimal import Decimal
import io
import json
from pathlib import Path
import random

from lab import experiment


DECODE = {
    'duplicate_keys': '{"q":1,"r":2,"q":3}',
    'nonfinite': '[NaN,Infinity,-Infinity,-0.0]',
    'float_boundaries': '[5e-324,2.2250738585072014e-308,1.7976931348623157e308,1e9999]',
    'bigint': '[9223372036854775808,18446744073709551616,-1208925819614629174706177]',
    'integer_limit': '1' * 5000,
    'unicode': '["é漢😀","\\ud83d\\ude02","x\\u0000","\\uffff"]',
    'lone_surrogate': '"\\ud800"',
    'utf8_bom': b'\xef\xbb\xbf[1,2]',
    'utf16': '["π"]'.encode('utf-16'),
    'invalid_utf8': b'"\xff"',
    'trailing_comma': '[1,2,]',
    'trailing_data': '[1] 0',
    'unclosed': '{"a":1',
    'bad_escape': '"x\\q"',
    'bad_hex': '"\\u123g"',
    'raw_control': '"x\x10y"',
    'deep': '[' * 1200 + '0' + ']' * 1200,
}


def outcome(fn):
    try:
        return {'value': repr(fn())}
    except Exception as exc:
        result = {'error': type(exc).__name__, 'args': tuple(map(repr, exc.args))}
        if isinstance(exc, json.JSONDecodeError):
            result.update(pos=exc.pos, lineno=exc.lineno, colno=exc.colno, msg=exc.msg)
        return result


def decode_callbacks():
    events = []

    def convert(name, fn):
        def call(value):
            events.append((name, value))
            return fn(value)
        return call

    result = json.loads('{"d":1.1,"dupe":2,"dupe":3,"x":[NaN,{}]}',
                        parse_float=convert('float', Decimal), parse_int=convert('int', int),
                        parse_constant=convert('constant', str),
                        object_pairs_hook=convert('pairs', tuple),
                        object_hook=convert('ignored object hook', lambda x: x))
    return result, events


def encode_callbacks():
    events = []

    class Item:
        def __init__(self, name):
            self.name = name

    def convert(value):
        events.append(value.name)
        if value.name == 'fail':
            raise LookupError('callback stopped')
        return {'ascii': value.name, 'é': 'Ω'}

    success = outcome(lambda: json.dumps([Item('first'), Item('second')], default=convert))
    failure = outcome(lambda: json.dumps([Item('first'), Item('fail'), Item('unseen')], default=convert))
    return success, failure, events


def custom_string_encoder():
    c_encoder = json.encoder.encode_basestring_ascii
    calls = []

    def observe(text):
        calls.append(text)
        return c_encoder(text)

    json.encoder.encode_basestring_ascii = observe
    try:
        result = json.dumps({'key': ['value', 'é', '"quoted"']})
    finally:
        json.encoder.encode_basestring_ascii = c_encoder
    return result, calls


def recursive_encode():
    values = []
    values.append(values)
    return json.dumps(values)


def stock_checks():
    tests = {f'decode_{name}': (lambda data=data: json.loads(data)) for name, data in DECODE.items()}
    tests.update(decode_callbacks=decode_callbacks, encode_callbacks=encode_callbacks,
                 custom_string_encoder=custom_string_encoder, recursive_encode=recursive_encode,
                 decode_object_hook=lambda: json.loads('{"top":[{"nested":3}]}', object_hook=tuple),
                 permissive_control=lambda: json.loads(DECODE['raw_control'], strict=False),
                 dump_nonfinite_disabled=lambda: json.dumps([float('inf')], allow_nan=False),
                 dump_mixed_keys_sorted=lambda: json.dumps({'one': 1, 2: 'two'}, sort_keys=True),
                 dump_skipkeys=lambda: json.dumps({('skip',): 1, 'valid': 2}, skipkeys=True),
                 dump_unsupported=lambda: json.dumps({1, 2}),
                 raw_decode=lambda: json.JSONDecoder().raw_decode('[1] tail'))
    def stream():
        buffer = io.StringIO()
        json.dump({'plain': '\ud800', 'rows': list(range(3))}, buffer)
        return buffer.getvalue()
    tests['dump_stream'] = stream
    return {name: outcome(fn) for name, fn in tests.items()}


def fuzz(seed):
    rng = random.Random(seed)
    printable = ''.join(map(chr, range(32, 127))).replace('"', '').replace('\\', '')
    escapes = '\0\n\t\r\b\f\x1f\x7f\\"á漢😀\ud800\udfff'
    lengths = (0, 1, 7, 15, 16, 17, 31, 32, 33, 48, 63, 64, 65, 255, 4096)

    class StringSubclass(str):
        pass

    for i in range(750):
        text = ''.join(rng.choices(printable, k=rng.choice(lengths)))
        if i % 2:
            pos = rng.randrange(len(text) + 1)
            text = text[:pos] + rng.choice(escapes) + text[pos:]
        if i % 7 == 0:
            text = StringSubclass(text)
        number = rng.choice([2**100 + i, -0.0, i / 7, float('nan'), float('inf'), None, False])
        value = {'ascii': [text, {'escaped key ✨': (number, text)}], text: number}
        yield value, dict(ensure_ascii=bool(i % 3), sort_keys=bool(i % 5),
                          allow_nan=bool(i % 11), separators=(',', ':') if i % 4 else (', ', ': '))


def alternatives():
    import msgspec
    import orjson
    import simdjson
    import yyjson_bridge

    parser = simdjson.Parser()
    readers = {'stock': json.loads, 'orjson': orjson.loads, 'msgspec': msgspec.json.decode,
               'simdjson': lambda text: parser.parse(text, recursive=True), 'yyjson': yyjson_bridge.loads}
    writers = {'stock': json.dumps, 'orjson': orjson.dumps, 'msgspec': msgspec.json.encode, 'yyjson': yyjson_bridge.dumps}
    probes = {name: {engine: outcome(lambda: fn(data)) for engine, fn in readers.items()}
              for name, data in DECODE.items()}
    values = {'bigint': 2**100, 'nonfinite': [float('inf'), float('nan')], 'surrogate': '\ud800',
              'negative_zero': -0.0, 'integer_keys': {3: 4}, 'unicode': {'λ': '漢😀'}}
    probes.update({f'encode_{name}': {engine: outcome(lambda: fn(data)) for engine, fn in writers.items()}
                   for name, data in values.items()})
    return probes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--skip-alternatives', action='store_true')
    args = parser.parse_args()
    variants = {}
    for variant in ('stock', 'control', 'candidate'):
        decoder = json._default_decoder
        with nullcontext() if variant == 'stock' else experiment(variant):
            assert json._default_decoder is decoder
            cases = stock_checks()
            corpus = [outcome(lambda: json.dumps(value, **options)) for value, options in fuzz(569989)]
        variants[variant] = {'cases': cases, 'fuzz': corpus}
    assert variants['stock'] == variants['control'] == variants['candidate'], 'CPython contract mismatch'
    report = dict(fuzz_cases=len(variants['stock']['fuzz']), targeted_cases=variants['stock']['cases'])
    if not args.skip_alternatives:
        report['alternative_contracts'] = alternatives()
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(f"{report['fuzz_cases']} differential encoding cases and {len(report['targeted_cases'])} targeted contracts passed")


if __name__ == '__main__':
    main()
