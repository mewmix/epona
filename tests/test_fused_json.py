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


def total(data):
    return sum(row["amount"] for row in json.loads(data))


def squared(data):
    return sum(row["amount"]**2 for row in json.loads(data))


def filtered(data):
    return sum(row["amount"] for row in json.loads(data) if row["active"])


def grouped(data, qs):
    records = json.loads(data)
    return [sum(row["amount"] for row in records if row["category"] == q) for q in qs]


def distances(data, qs):
    records = json.loads(data)
    return [sum((row["amount"]-q)**2 for row in records) for q in qs]


def nested(data):
    return sum(2*r["info"]["value"]+3 for r in json.loads(data))


def escaping(data):
    result = json.loads(data)
    return result, sum(row["amount"] for row in result)


@pytest.fixture
def fusion(enabled):
    import gc
    import sys
    if sys.version_info < (3,12):
        pytest.skip("PEP 709 admission")
    callbacks = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = callbacks


def test_automatic_projection(fusion):
    import gc
    rows = [dict(amount=(-1)**i*(2**63-1-i), active=bool(i%2), category=str(i%3),
                 info={"value":i}) for i in range(1537)]
    data = json.dumps(rows)
    tasks = [(f,(data,)) for f in (total, squared, filtered, nested)]
    tasks.extend([(grouped,(data.encode(),["1","2","4","1"])),
                  (distances,(data,[0,1,-2**63,2**63-1]))])
    expected = [f(*args) for f,args in tasks]
    with epona.install(enable_zig_jit=False):
        for (f,args),answer in zip(tasks,expected):
            gc.collect()
            before = hook._json_stats()
            assert f(*args)==answer
            after = hook._json_stats()
            assert after["materialized"] == before["materialized"]
            assert after["projected"] == before["projected"]+1
            assert hook.code_stats(f.__code__)["hits"] == 1
        assert escaping(data) == (rows,expected[0])
        assert total("[]")==0
        assert distances(data,[])==[]
        assert filtered(json.dumps([{"active":False}]*256))==0


def test_fusion_does_not_change_observable_failures(fusion,monkeypatch):
    effects = []
    data = json.dumps([dict(amount=7)]*512)
    with epona.install(enable_zig_jit=False):
        assert total(data)==3584
        assert total(data.replace('7',str(1<<90)))==512*(1<<90)
        assert total(data.replace('7','0.25'))==128.
        missing = data.replace('{"amount": 7}', '{}',1)
        with pytest.raises(KeyError):
            total(missing)
        with pytest.raises(json.JSONDecodeError):
            total(missing+"?")
        with pytest.raises(TypeError):
            total(data.replace("7","null"))
        before = hook._json_stats()["projected"]
        with monkeypatch.context() as patch:
            patch.setattr(json,"loads",lambda obj: effects.append(obj) or [{"amount":-1}])
            assert total(data)==-1 and effects == [data]
        with monkeypatch.context() as patch:
            # Restoring an inherited bound method via setattr leaves an instance
            # override behind, correctly disabling subsequent fusion probes.
            patch.setitem(vars(json._default_decoder), "decode", lambda obj: [{"amount": 19}])
            assert total(data)==19
        assert "decode" not in vars(json._default_decoder)
        with monkeypatch.context() as patch:
            patch.setitem(globals(),"sum",lambda it: next(it))
            assert total(data)==7
        class Text(str):
            def startswith(self,*a):
                effects.append("check")
                return super().startswith(*a)
        assert total(Text(data)) == 3584 and effects[-1]=="check"
        assert hook._json_stats()["projected"]==before


def test_reinstall_concurrent_and_nested_decoding(enabled):
    import gc

    text = json.dumps([{"amount": n} for n in range(256)])
    expected = json.loads(text)
    original = json._default_decoder.scan_once
    for _ in range(3):
        with epona.install(enable_zig_jit=False):
            gc.collect()
            assert total(text) == sum(range(256))
            seen = []

            def nested_decode(obj):
                seen.append(obj)
                return json.loads(text)

            assert json.loads('{"ok":true}', object_hook=nested_decode) == expected
            assert seen == [{"ok": True}]
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                assert all(x == expected for x in pool.map(json.loads, [text]*48))
            assert json.loads(text.encode()) == expected
        assert json._default_decoder.scan_once is original


def test_mutated_utf8_and_decimal_inputs(enabled):
    import random

    rng = random.Random(998)
    cases = []
    sample = json.dumps([{"amount": -123, "name": "β🍎"}]*96, ensure_ascii=False).encode()
    for _ in range(512):
        i = rng.randrange(len(sample))
        damaged = sample[:i] + rng.randbytes(rng.randrange(1, 5)) + sample[i+1:]
        cases.append(damaged)
        cases.append(damaged.decode("utf-8", "replace"))
    for _ in range(32):
        numbers = ["-0.0", "1e-324", "-5e-324"]
        for _ in range(128):
            numbers.append(f"{rng.randrange(1,10)}.{rng.getrandbits(100)}e{rng.randrange(-340,309)}")
        cases.append("[" + ",".join(numbers) + "]")
    expected = list(map(outcome, cases))
    with epona.install(enable_zig_jit=False):
        assert list(map(outcome, cases)) == expected


def test_callback_guards_and_monitoring(fusion, monkeypatch):
    import gc
    import sys
    import types

    text = json.dumps([{"amount": 5}]*256)
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert total(text) == 1280
        before = hook._json_stats()["projected"]
        effects = []

        def size(data):
            effects.append(len(data))
            return len(data)

        with monkeypatch.context() as patch:
            patch.setattr(json, "len", size, raising=False)
            assert total(text.encode()) == 1280
            assert effects == [len(text)]
        child = next(c for c in total.__code__.co_consts if type(c) is types.CodeType)
        monitor = sys.monitoring
        tool = next(i for i in range(6) if monitor.get_tool(i) is None)
        monitor.use_tool_id(tool, "JSON guard")
        called = []
        try:
            monitor.register_callback(tool, monitor.events.PY_START, lambda code, _: called.append(code))
            monitor.set_local_events(tool, child, monitor.events.PY_START)
            assert total(text) == 1280
            assert called == [child]
        finally:
            monitor.set_local_events(tool, child, 0)
            monitor.register_callback(tool, monitor.events.PY_START, None)
            monitor.free_tool_id(tool)

        def trace(frame, event, arg):
            if event == "call" and frame.f_code is child:
                called.append(child)

        old = sys.gettrace()
        try:
            sys.settrace(trace)
            assert total(text) == 1280
        finally:
            sys.settrace(old)
        assert len(called) > 1
        assert hook._json_stats()["projected"] == before


def test_custom_whitespace_before_install(fusion, monkeypatch):
    decoder = json.JSONDecoder.decode
    original, = decoder.__defaults__
    seen = []

    def whitespace(*args):
        seen.append(args[1])
        return original(*args)

    text = json.dumps([{"amount": 5}]*256)
    monkeypatch.setattr(decoder, "__defaults__", (whitespace,))
    with epona.install(enable_zig_jit=False):
        assert total(text) == 1280
        assert seen == [0, len(text)]


def test_disabled_region_reconsidered_on_reinstall(fusion, monkeypatch):
    """Disabled JSON admission is generation-local, not a static rejection."""
    import gc

    ns = {"__name__": "epona_json_mode_fixture"}
    exec(compile("import json\ndef probe(data):\n"
                 "    return sum(row['amount'] for row in json.loads(data))\n",
                 "<json-mode-fixture>", "exec"), ns)
    probe = ns["probe"]
    small = json.dumps([{"amount": 3}] * 16)
    large = json.dumps([{"amount": 3}] * 512)
    for mode in ("", "decode"):
        monkeypatch.setenv("EPONA_SIMD_JSON", mode)
        with epona.install(enable_zig_jit=False, enable_disk_cache=False) as rt:
            for text, expected in ((small, 48), (large, 1536)):
                for _ in range(6):
                    assert probe(text) == expected
            assert not any(r.qualname == "epona_json_mode_fixture.probe"
                           for r in rt.telemetry.tier3_compilations)
            stats = hook.code_stats(probe.__code__)
            assert stats is None or stats["hits"] == 0
    monkeypatch.setenv("EPONA_SIMD_JSON", "1")
    with epona.install(enable_zig_jit=False, enable_disk_cache=False):
        gc.collect()
        before = hook._json_stats()["projected"]
        assert probe(large) == 1536
        assert hook._json_stats()["projected"] == before + 1


def test_json_admission_phase_profile(fusion, monkeypatch):
    """Cold instrumentation is opt-in and must not alter projection."""
    import gc

    monkeypatch.setenv("EPONA_JSON_PROFILE", "1")
    text = json.dumps([{"amount": 3}] * 512)
    with epona.install(enable_zig_jit=False, enable_disk_cache=False) as rt:
        gc.collect()
        before = hook._json_stats()["projected"]
        assert total(text) == 1536
        assert hook._json_stats()["projected"] == before + 1
        name = f"{total.__module__}.{total.__qualname__}"
        records = [r for r in rt.tier3._json_admission_profiles
                   if r["qualname"] == name and r["selected"]]
        assert records
        phases = records[-1]["phases_ns"]
        assert set(phases) == {"imports", "backend_guard", "normalize_bytecode",
                               "bindings", "field_and_polynomial", "compile_and_verify_witness",
                               "arena_and_provider", "match_tail", "attach"}
        assert all(type(v) is int and v >= 0 for v in phases.values())


def test_json_recognizer_does_not_import_general_typed_ir():
    """Cold JSON recognition shares the moment IR but not the typed VM."""
    import subprocess
    import sys

    code = """
import sys
from epona.tier3 import json_region
assert 'epona.tier3.aggregation' not in sys.modules
assert 'epona.tier3.ir' not in sys.modules
assert 'epona.tier3.types' not in sys.modules
assert 'epona.tier2.descriptors' not in sys.modules
from epona.tier2.schema_arena import _json_projection
from epona.tier2.descriptors import _json_projection as legacy_projection
assert _json_projection is legacy_projection
from epona.tier3.moment_ir import MomentIR
from epona.tier3.ir import MomentIR as legacy
assert MomentIR is legacy
ir = MomentIR(((0, 0, 0, 1, -2, 1),), (), False, False)
assert ir.lower() == (0, 0, 0, 1, -2, 1)
assert ir.required_orders == (0, 1, 2)
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_shared_projection_arena_layout():
    from epona.tier2.schema_arena import _json_projection

    nodes, fields, root, select = _json_projection(("record", "amount"), ("category",), grouped=True)
    assert nodes == (
        (1, 0, 0, -1, 0.0, 0.0, 0, 0),
        (10, 2, 0, -1, 0.0, 0.0, 0, 1),
        (10, 2, 0, -1, 0.0, 0.0, 1, 1),
        (7, 0, 0, -1, 0.0, 0.0, 2, 0),
        (0, 0, 0, -1, 0.0, 0.0, 0, 0),
        (10, 2, 0, -1, 0.0, 0.0, 2, 1),
        (7, 0, 0, -1, 0.0, 0.0, 5, 0),
    )
    assert fields == (("amount", 0, True, None, False),
                      ("record", 1, True, None, False),
                      ("category", 4, True, None, False))
    assert (root, select) == (3, 6)
    assert _json_projection(("amount",), ("active",))[0][3][0] == 3
    with pytest.raises(ValueError):
        _json_projection(("a", "b", "c"))


@pytest.mark.skipif(not hasattr(hook, "_json_scanner_known_hash"),
                    reason="known-hash experiment is specific to CPython 3.12")
def test_known_hash_scanner_parity():
    """No cross-document memo, preserve duplicate-key order and nested collisions."""
    scanner = hook._json_scanner_known_hash(json._default_decoder.scan_once)
    # Identical length and boundary bytes collide in the document front cache.
    a, b = "attribute-one-z", "attribute-two-z"
    row = {a: {b: 1, a: 2}, b: [3, {a: 4, b: 5}],
           "unicode🍎": "value", "pad": "x" * 64}
    payload = json.dumps([row] * 48, ensure_ascii=False)
    payload = payload.replace('"attribute-one-z": 4', '"attribute-one-z": 1, "attribute-one-z": 4')
    reference = json.loads(payload)
    before = hook._json_stats()["materialized"]
    value, end = scanner(payload + "  ", 0)
    assert value == reference and end == len(payload)
    assert repr(value) == repr(reference)
    assert hook._json_stats()["materialized"] == before + 1
    first = next(iter(value[0]))
    assert first is next(iter(value[1]))
    other, _ = scanner(payload, 0)
    assert first is not next(iter(other[0]))
    for bad in (payload + "!", payload[:-1], payload.replace('"value"', 'NaN')):
        def result(call):
            try:
                return repr(call(bad, 0))
            except Exception as exc:
                return type(exc), str(exc), getattr(exc, "pos", None)
        assert result(scanner) == result(json._default_decoder.scan_once)
