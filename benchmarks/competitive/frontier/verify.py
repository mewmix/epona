"""Independent sanity checks for archived samples and scoped counterfactuals."""
import json
from check import B, load, verify_ape
from compare import by
import inspect


def fixtures():
    import apps
    from experiments import FACTORIES,combine
    for name, factory in FACTORIES.items():
        baseline = apps.setup(name)
        candidate = factory(baseline)
        assert baseline()==candidate()
        if name=="jsonschema":
            rows = inspect.getclosurevars(baseline).nonlocals["rows"]
            for field,item in [("key",-1),("active",1),("label","bad"),("label",42)]:
                old = rows[42][field]
                rows[42][field] = item
                assert [str(e) for e in baseline()]==[str(e) for e in candidate()]
                rows[42][field] = old
    from pygments.lexers import PythonLexer
    lexer = PythonLexer()
    alternative = PythonLexer()
    alternative._tokens = {k:list(combine(v)) for k,v in lexer._tokens.items()}
    for text in ("", "def f(x):\n return x**2", "f'{x}'", "a = λ + '渋谷'", "#hi\n@foo\nclass C: ..."):
        assert list(lexer.get_tokens(text))==list(alternative.get_tokens(text))


def archive():
    verify_ape(load("ape")+load("ape-repeat"))
    for label in ("controls","libraries","crypto-checked"):
        rows = load(label)
        hashes = {}
        for row in rows:
            assert row["exit"]==0
            for key,case in row["cases"].items():
                if "error" in case:
                    assert row["mode"]=="pypy" and key[4:] in {
                        "cyaml","orjson","numpy","pandas","polars","scipy","sklearn"}
                    continue
                expected = hashes.setdefault(key,case["first"]["digest"])
                assert expected==case["first"]["digest"]==case["warm"]["digest"]
        assert all(len(g)==7 for g in by(rows,"panel","mode","cohort").values())
    for label in ("official","extended","additional","steady"):
        for _,group in by(load(label),"cohort","panel","mode").items():
            assert len(group)==7
            for r in group:
                assert "error" in r or (r["pid"] and r["warm"]>0 and r["exit"]==0)
    for _,group in by(load("experiments"),"panel").items():
        assert len(group)==21 and len({r["warm"]["digest"] for r in group})==1
    assert len(load("allocations"))==len(load("census"))==54
    assert all("error" not in r for r in load("allocations")+load("census"))
    malformed = [json.loads(s) for s in (B/"malformed.jsonl").read_text().splitlines()]
    for key in ("isolated","after_calldata"):
        assert len({str(r[key]) for r in malformed})==1


if __name__=="__main__":
    fixtures()
    archive()
