"""Pinned, unchanged workloads and small phase-isolation fixtures."""

import hashlib
import json
import os
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
MANIFEST = json.loads((HERE / 'inputs.json').read_text())
PUBLIC = ('twitter', 'canada', 'citm_catalog')
DIAGNOSTICS = (*PUBLIC, 'api', 'repeated', 'unicode', 'long-string', 'deep')
APPLICATIONS = ('pyperf-load', 'pyperf-dump', 'requests-load', 'requests-dump-twitter',
                'requests-dump-citm_catalog', 'django-load', 'django-dump', 'web3-load')
CONTROLS = ('malformed', 'hooks', 'pretty')


def public(name):
    filename = f'{name}.json'
    raw = (Path(os.environ['EPONA_JSON_CORPORA']) / filename).read_bytes()
    size, digest = MANIFEST['corpora'][filename]
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f'Corpus hash check failed for {filename}')
    return raw.decode('utf-8')


def pyperf_module(operation):
    import pyperformance

    name = dict(load='json_loads', dump='json_dumps')[operation]
    filename = Path(pyperformance.__file__).parent / 'data-files' / 'benchmarks' / f'bm_{name}' / 'run_benchmark.py'
    return runpy.run_path(str(filename))


def document(name):
    if name in PUBLIC:
        return public(name)
    if name == 'api':
        return '{"jsonrpc":"2.0","id":19,"result":{"number":"0x12452","transactions":["0xab","0xcd"]}}'
    if name in ('repeated', 'repeated-small', 'repeated-large'):
        record = pyperf_module('load')['DICT']
        count = {'repeated': 2800, 'repeated-small': 28, 'repeated-large': 11200}[name]
        return json.dumps([dict(record, id=i) for i in range(count)])
    if name == 'unicode':
        return json.dumps([{'name': '東京 Αθήνα café 🦋', 'message': 'line\n\t"quote" and \\backslash'}] * 2500)
    if name == 'long-string':
        return json.dumps(['plain ASCII segment across vector boundaries ' * 8000,
                           'escaped quote " and control\n with 😀 ' * 500], ensure_ascii=False)
    if name == 'deep':
        return '[' * 180 + '{"x":[-0.0,120.125,220003],"active":true}' + ']' * 180
    raise ValueError(f'Unknown fixture {name}')


def setup(case):
    """Return callable, positional arguments, units per call, and input bytes if known."""
    if case == 'pyperf-load':
        fixture = pyperf_module('load')
        texts = tuple(json.dumps(fixture[k]) for k in ('DICT', 'TUPLE', 'DICT_GROUP'))
        return fixture['bench_json_loads'], (texts,), 60, 20 * sum(len(t) for t in texts)
    if case == 'pyperf-dump':
        fixture = pyperf_module('dump')
        entries = [fixture[k] for k in fixture['CASES']]
        args = [(value, range(count)) for value, count in entries]
        return fixture['bench_json_dumps'], (args,), sum(n for _, n in entries), None
    if case == 'requests-load':
        import requests
        from requests.compat import json as request_json

        if request_json.__name__ != 'json':
            raise RuntimeError('Requests must use the standard library for this comparison')
        text = public('twitter')
        response = requests.Response()
        response._content = text.encode()
        response.encoding = 'utf-8'
        return response.json, (), 1, len(response.content)
    if case.startswith('requests-dump-'):
        from requests import Request
        from requests.compat import json as request_json

        if request_json.__name__ != 'json':
            raise RuntimeError('Requests must use the standard library for this comparison')
        data = json.loads(public(case.removeprefix('requests-dump-')))
        request = Request('POST', 'https://example.invalid/api/import', json=data)

        def prepare():
            prepared = request.prepare()
            return prepared.body, tuple(prepared.headers.items())

        return prepare, (), 1, None
    if case.startswith('django-'):
        from django.core.signing import JSONSerializer

        text = public('citm_catalog')
        serializer = JSONSerializer()
        if case == 'django-load':
            raw = serializer.dumps(json.loads(text))
            return serializer.loads, (raw,), 1, len(raw)
        return serializer.dumps, (json.loads(text),), 1, None
    if case == 'web3-load':
        from web3.providers.base import JSONBaseProvider

        raw = document('api').encode()
        return JSONBaseProvider.decode_rpc_response, (raw,), 1, len(raw)
    if case == 'malformed':
        text = public('twitter')
        text = text[:text.rfind('}')]

        def error(document_text):
            try:
                json.loads(document_text)
            except json.JSONDecodeError as exc:
                return type(exc).__name__, exc.msg, exc.pos, exc.lineno, exc.colno
            raise AssertionError('Malformed fixture was accepted')

        return error, (text,), 1, len(text.encode())
    if case == 'hooks':
        text = document('api')
        return lambda raw: json.loads(raw, object_pairs_hook=tuple, parse_int=str), (text,), 1, len(text)
    if case == 'pretty':
        return lambda value: json.dumps(value, indent=2, ensure_ascii=False), (json.loads(document('api')),), 1, None
    operation, fixture = case.split('-', 1)
    text = document(fixture)
    if operation == 'load':
        return json.loads, (text,), 1, len(text.encode())
    if operation == 'dump':
        return json.dumps, (json.loads(text),), 1, None
    raise ValueError(f'Unknown case {case}')
