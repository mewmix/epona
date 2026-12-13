import concurrent.futures
import json

import pytest

import epona
from epona.native_loader import hook


def test_json_document_lease():
    before = hook._json_stats()
    assert hook._json_validate(b'[{"x":3}]')
    assert hook._json_validate('[{"x":4}]')
    assert hook._json_stats()["reused"] > before["reused"]
    for bad in ('[1] trailing', '[{},]', '{"a":1,}', '[1e]', b'["\xff"]', '["\ud800"]',
                b'[]' + b' '*(8 << 20)):
        assert not hook._json_validate(bad)
    assert hook._json_validate('["😀",false,null]')
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        assert all(pool.map(hook._json_validate, ["[1,2,3]"]*200))


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("EPONA_SIMD_JSON","1")


def outcome(text):
    try:
        return repr(json.loads(text))
    except Exception as exc:
        return type(exc), str(exc), getattr(exc, "pos", None)


def test_materialization_and_errors(enabled):
    pad = '"pad":"' + 'x'*3000 + '"'
    payload = '[{"a":1,"b":2,"a":3,' + pad + '},{"a":9,"b":5,"c":[false,true,null,"\\ud83d\\ude00"]}]'
    cases = [payload, payload+" \t\r\n", payload+"x", payload[:-2], payload.replace('1,','01,'),
             payload.replace("true", '"\\ud800"'), payload.replace("true",'"\udcff"'),
             payload.replace('false','NaN'), payload.replace('false','Infinity'),
             payload.replace("true","7"*70),payload.replace("true","9"*6000)]
    cases += [payload.replace("true",x) for x in (
        "-0", "-0.0", "5e-324", "-1e-999", "1e309", "1.7976931348623157e308",
        "18446744073709551615","-9223372036854775809","1.00000000000000011102230246251565404236316680908203125")]
    cases += [payload.encode(e) for e in ("utf-8","utf-8-sig","utf-16","utf-32","utf-16be","utf-32le")]
    cases += ["["*n+payload+"]"*n for n in (120,160,2000)]
    expected = list(map(outcome,cases))
    decoder = json._default_decoder
    original = decoder.scan_once
    with epona.install(enable_zig_jit=False) as runtime:
        assert list(map(outcome,cases)) == expected
        values, end = decoder.raw_decode(payload+"  ")
        assert end == len(payload) and list(values[0]) == ["a","b","pad"]
        assert values[0]["a"] == 3
        assert runtime.stats()["tier1"]["by_kernel_hits"]["json.scan_once"] >= 5
        long_key = "attribute with spaces"
        text = payload.replace('"a"', json.dumps(long_key))
        a,b = json.loads(text)
        assert next(iter(a)) is next(iter(b))
        assert next(iter(a)) is not next(iter(json.loads(text)[0]))
    assert decoder.scan_once is original


def test_hook_and_binding_ownership(enabled,monkeypatch):
    seen = []

    class Data(bytes):
        def decode(self,*a,**kw):
            seen.append("decode")
            return super().decode(*a,**kw)

    class Text(str):
        def startswith(self,*a,**kw):
            seen.append("startswith")
            return super().startswith(*a,**kw)

    def custom(pairs):
        seen.append(pairs)
        assert json.loads("["+"0,"*1200+"0]") == [0]*1201
        return "called"

    data = '{"n":1,"n":2,"name":"'+'a'*2048+'"}'
    with epona.install(enable_zig_jit=False):
        assert json.loads(data,object_pairs_hook=custom,parse_int=str) == "called"
        assert len(seen)==1 and seen[0][:2]==[("n","1"),("n","2")]
        assert json.loads(Data(data.encode())) == json.loads(Text(data))
        assert seen[1:] == ["decode","startswith"]
        assert json.loads(data,object_hook=lambda x: x["n"]) == 2
        decoder = json._default_decoder
        original = decoder.scan_once.__self__
        stub = lambda s,idx: (42,len(s))
        decoder.scan_once = stub
        assert json.loads(data) == 42
    try:
        assert decoder.scan_once is stub
    finally:
        decoder.scan_once = original


def test_random_documents_and_mutations(enabled):
    import random
    rng = random.Random(775)
    cases = []
    for _ in range(120):
        data = json.dumps([{"q": rng.randrange(-2**63, 2**64), "s":"δ🍎\\\n",
                            "v":rng.uniform(-1e22,1e22)} for _ in range(36)],
                          ensure_ascii=rng.choice([True,False]))
        pos = rng.randrange(len(data))
        cases.extend((data, data[:pos]+rng.choice(['"', '}', 'x', '\x00', '\\'])+data[pos+1:]))
    expected = [outcome(x) for x in cases]
    with epona.install(enable_zig_jit=False):
        assert [outcome(x) for x in cases] == expected


def test_projection_provider():
    from epona.tier2.descriptors import _json_projection
    from epona.native_loader import GUARD_FALLBACK, core
    provider = hook._json_provider()
    def run(text, keys=(), pred=(), group=False):
        schema = _json_projection(("a","x"),pred,grouped=group)
        return core._aggregate_region(provider,(text,schema),keys,14 if group else 8,
                                      1 if group else 0 if keys else 4,(0,1,0,0,0,0))
    rows = '[{"a":{"x":2,"\\u0078":4},"k":"A","ok":true},{"a":{"x":-3},"k":"B","ok":false}]'
    assert run(rows) == 1
    assert run(rows,pred=("ok",)) == 4
    assert run(rows,["B","C","A","B"],("k",),True) == [-3,0,4,-3]
    for bad in (rows+"!",rows[:-1],rows.replace('2,','2.5,').replace(':4}',':5.5}'),
                rows.replace('-3','9223372036854775808'), '[{}]', '[{"a":1}]',
                rows.replace('"A"', '["bad",]'),rows.replace('"A"', '['*180+'0'+']'*180)):
        assert run(bad) is GUARD_FALLBACK
    assert run(rows.replace("true","null"),pred=("ok",)) is GUARD_FALLBACK
    assert run(rows.replace("true","false"),pred=("ok",)) == 0
    assert run(rows,["A",3],("k",),True) is GUARD_FALLBACK
