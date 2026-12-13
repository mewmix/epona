"""Audit the saved qualification without importing Epona or any upstream project."""
import gzip
import json
from pathlib import Path
from statistics import geometric_mean, median

OUT = Path(__file__).resolve().parents[1] / "results/lifting"
MODES = ("stock", "base", "candidate")


def load(name):
    with gzip.open(OUT / (name + ".jsonl.gz"), "rt") as f:
        return list(map(json.loads, f))


def blocks(rows, modes):
    assert sorted((r["mode"], r["block"]) for r in rows) == sorted(
        (m, b) for m in modes for b in range(7))


def med(rows, key, mode):
    return median(r[key] for r in rows if r["mode"] == mode)


def applications():
    rows = load("upstream") + load("negative")
    expected_hits = dict(dot=1, sphere=1, roots=1, cluster=4800,
                         small=0, evolution=0, floating=0, natural_roots=0)
    assert {r["name"] for r in rows} == set(expected_hits)
    report = {}
    for name, hits in expected_hits.items():
        subset = [r for r in rows if r["name"] == name]
        profile, = (r for r in subset if r["mode"] == "profile")
        timing = [r for r in subset if r["block"] >= 0]
        blocks(timing, MODES)
        assert len({r["digest"] for r in timing}) == 1
        for r in timing:
            n = hits if r["mode"] == "candidate" else 0
            assert r["first_hits"] == n and r["warm_hits"] == n * r["count"]
            if n:
                assert any("aggregation:moments" in rec["optimizations"] for rec in r["records"])
        info = dict(cpu_pct=100 * profile["self_s"] / profile["total_s"], first_hits=hits)
        if hits:
            prep, = (r for r in subset if r["mode"] == "prepare")
            info["prepare_ns"] = median(prep["prepare_ns"])
        for key in ("first_ns", "warm_ns", "process_ns", "rss"):
            info[key] = {m: med(timing, key, m) for m in MODES}
        report[name] = info
    return report


def math_panel(v):
    rows = load(f"panel-{v}")
    modes = (*MODES, "manual", "zig")
    blocks(rows, modes)
    expected = 2 if v == 11 else 17
    names = {s["case"] for s in rows[0]["samples"]}
    assert len(names) == expected
    plans = json.loads((OUT / f"attribution-{v}.json").read_text())["records"]
    assert {p["qualname"].split(".")[-1] for p in plans} == names
    signature = [(s["case"], s["n"], s["m"], s["skew"], s["sha256"]) for s in rows[0]["samples"]]
    hits = 0
    for r in rows:
        assert [(s["case"], s["n"], s["m"], s["skew"], s["sha256"]) for s in r["samples"]] == signature
        if r["mode"] == "candidate":
            for s in r["samples"]:
                if s["n"] >= 256:
                    assert s["first_hits"] == 1 and s["warm_hits"] == s["repeats"]
                    hits += 1 + s["repeats"]
                if s["n"] == 4:
                    assert not (s["first_hits"] or s["warm_hits"])
    assert hits == expected * 7 * 4 * 3
    return dict(hits=hits, process_ms={m: med(rows, "process", m) / 1e6 for m in modes})


def controls():
    report = {}
    for name in ("controls-12", "controls-14", "indexed"):
        with gzip.open(OUT / (name + ".json.gz")) as f:
            rows = json.load(f)["runs"]
        modes = ("stock", "main", "candidate")
        blocks(rows, modes)
        for r in rows:
            assert [s["sha256"] for s in r["samples"]] == [s["sha256"] for s in rows[0]["samples"]]
            if r["mode"] == "candidate":
                for s in r["samples"]:
                    assert s["hits"] == (0 if s["n"] == 4 else s["calls"])
                    if s["first_hits"] is not None:
                        assert s["first_hits"] == 1
        report[name] = {m: med(rows, "process_ns", m)/1e6 for m in modes}
    for v in (12,14):
        rows = load(f"guards-{v}")
        blocks(rows, MODES)
        timings = {}
        for name in rows[0]["samples"]:
            assert len({r["samples"][name]["checksum"] for r in rows}) == 1
            for r in rows:
                s = r["samples"][name]
                active = r["mode"] != "stock" and name in ("overlap", "affine", "floor")
                assert s["native_hits"] == (s["calls"] if active else 0)
            timings[name] = {m: median(r["samples"][name]["wall_ns_per_call"]
                                       for r in rows if r["mode"] == m) for m in MODES}
        report[f"guards_ns_{v}"] = timings
    return report


def independent(name, cohort):
    rows = [r for r in load(name) if r["cohort"] == cohort]
    assert all(r["exit"] == 0 and "error" not in r for r in rows)
    assert all(r["stats"]["tier3"]["eval_calls"] > 0 for r in rows if r["mode"] == "pre")
    panels = sorted({r["panel"] for r in rows})
    assert len(panels) == (7 if name == "ape" else 42)
    ratios = {}
    for panel in panels:
        cases = [r for r in rows if r["panel"] == panel]
        blocks(cases, ("stock", "pre"))
        keys = ("process",) if name == "ape" else ("process", "warm", "first")
        ratios[panel] = {k: med(cases, k, "stock") / med(cases, k, "pre") for k in keys}
    if name == "ape":
        # Mirror the pinned workload-frontier checks in a standalone evidence audit.
        assert len({r["help"] for r in rows if r["panel"] == "ape-help"}) == 1
        assert len({r["contracts"] for r in rows if r["panel"] in ("ape-compile", "ape-cached")}) == 1
        scenarios = [r for r in rows if r["panel"] in ("ape-test", "ape-script", "ape-foundry")]
        assert len({json.dumps(r["state"]["canonical"], sort_keys=True) for r in scenarios}) == 1
        for p in ("ape-test", "ape-script", "ape-foundry"):
            for k in ("trace", "gas", "signed_bytes"):
                assert len({r["state"][k] for r in scenarios if r["panel"] == p}) == 1
    return dict(geomean={k: geometric_mean(s[k] for s in ratios.values()) for k in keys},
                ratios=ratios)


def audit():
    observations = load("attribution")
    assert len(observations) == 5554
    assert sum(r.get("source_matched", False) for r in observations) == 4597
    assert sum(r["barrier"] == "already native" for r in observations) == 3
    for v in range(11, 16):
        with gzip.open(OUT / f"tests-{v}.txt.gz", "rt") as f:
            summary = f.read().strip().splitlines()[-1]
        assert "passed" in summary and "failed" not in summary and "error" not in summary
    return dict(applications=applications(), algebraic={v: math_panel(v) for v in range(11,16)},
                controls=controls(), ape=independent("ape", "ape"),
                independent={c: independent("independent", c) for c in ("c12","c14")})


if __name__ == "__main__":
    print(json.dumps(audit(), indent=2))
