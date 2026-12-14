"""Differential fuzzing qualification for flat and recursive EVM ABI encoding/decoding
against stock `eth_abi`, covering malformed offsets, truncation, strict/non-strict padding,
signed integers, nested tuples, and nested static/dynamic arrays.
"""

from __future__ import annotations

import gc
import json
import multiprocessing
from contextlib import nullcontext
import random
import sys
import pytest

eth_abi = pytest.importorskip("eth_abi")

import epona
from epona.native_loader import GUARD_FALLBACK, core


def _rand_prim(rng: random.Random, ty: str):
    if ty == "address":
        return "0x" + "".join(rng.choice("0123456789abcdef") for _ in range(40))
    if ty == "bool":
        return rng.choice([True, False])
    if ty == "bytes":
        return bytes(rng.getrandbits(8) for _ in range(rng.choice([0, 1, 7, 31, 32, 33, 65])))
    if ty == "string":
        return rng.choice(["", "a", "hello-epona", "渋谷 café " * 3, "x" * 33])
    if ty.startswith("bytes"):
        k = int(ty[5:])
        return bytes(rng.getrandbits(8) for _ in range(k))
    if ty.startswith("uint"):
        bits = int(ty[4:])
        hi = (1 << bits) - 1
        return rng.choice([0, 1, 42, hi, rng.randint(0, min(hi, (1 << 64) - 1))])
    if ty.startswith("int"):
        bits = int(ty[3:])
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
        return rng.choice([0, 1, -1, lo, hi, rng.randint(max(lo, -(1 << 63)), min(hi, (1 << 63) - 1))])
    raise ValueError(ty)


SCHEMAS = [
    ["(uint256,uint256[])[]"],
    ["(address,(int128,bytes)[])[]"],
    ["((int8,string),bool[2])[]"],
    ["uint256[][]"],
    ["(bytes4,uint8,int16,int256)[2]"],
    ["((uint256,int256)[2],bytes[])"],
    ["(int8,int16,int64,int128,int256)", "(uint8,uint64,uint256,bool,address)"],
    ["(bytes1,bytes4,bytes32,string,bytes)[]"],
]


def _gen_val(rng: random.Random, schema: str):
    if schema == "(uint256,uint256[])[]":
        return [(_rand_prim(rng, "uint256"), [_rand_prim(rng, "uint256") for _ in range(rng.randint(0, 4))])
                for _ in range(rng.randint(0, 4))]
    if schema == "(address,(int128,bytes)[])[]":
        return [(_rand_prim(rng, "address"), [(_rand_prim(rng, "int128"), _rand_prim(rng, "bytes")) for _ in range(rng.randint(0, 3))])
                for _ in range(rng.randint(0, 3))]
    if schema == "((int8,string),bool[2])[]":
        return [((_rand_prim(rng, "int8"), _rand_prim(rng, "string")), [_rand_prim(rng, "bool"), _rand_prim(rng, "bool")])
                for _ in range(rng.randint(0, 3))]
    if schema == "uint256[][]":
        return [[_rand_prim(rng, "uint256") for _ in range(rng.randint(0, 4))] for _ in range(rng.randint(0, 4))]
    if schema == "(bytes4,uint8,int16,int256)[2]":
        return [(_rand_prim(rng, "bytes4"), _rand_prim(rng, "uint8"), _rand_prim(rng, "int16"), _rand_prim(rng, "int256"))
                for _ in range(2)]
    if schema == "((uint256,int256)[2],bytes[])":
        return ([(_rand_prim(rng, "uint256"), _rand_prim(rng, "int256")) for _ in range(2)],
                [_rand_prim(rng, "bytes") for _ in range(rng.randint(0, 3))])
    if schema == "(int8,int16,int64,int128,int256)":
        return tuple(_rand_prim(rng, t) for t in ("int8", "int16", "int64", "int128", "int256"))
    if schema == "(uint8,uint64,uint256,bool,address)":
        return tuple(_rand_prim(rng, t) for t in ("uint8", "uint64", "uint256", "bool", "address"))
    if schema == "(bytes1,bytes4,bytes32,string,bytes)[]":
        return [tuple(_rand_prim(rng, t) for t in ("bytes1", "bytes4", "bytes32", "string", "bytes"))
                for _ in range(rng.randint(0, 3))]
    raise ValueError(schema)


SEED = 20261214


def _worker(kind, pipe):
    # Leave address space for interpreter imports, but bound pathological expansion.
    if sys.platform == "linux":
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = 512 << 20
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    context = epona.install(enable_tier2=False, enable_tier3=False) if kind == "tier1" else nullcontext()
    with context as runtime:
        pipe.send("ready")
        while (case := pipe.recv()) is not None:
            schema, payload, strict = case
            try:
                if kind == "native":
                    value = core.try_abi_decode(schema, payload, strict, False, None, None, None)
                else:
                    value = eth_abi.decode(schema, payload, strict=strict)
                result = ("fallback",) if value is GUARD_FALLBACK else ("ok", value)
            except Exception as exc:
                result = ("error", type(exc).__module__, type(exc).__qualname__)
            if runtime:
                stats = runtime.stats()["tier1"]
                counts = tuple(stats[key].get("eth_abi.decode", 0)
                               for key in ("by_kernel_hits", "by_kernel_fallbacks"))
            else:
                counts = None
            pipe.send((result, counts))


@pytest.fixture
def check_decode(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    workers = {}
    counts = (0, 0)
    index = 0

    def check(schema, payload, strict, *, valid=False, bounded=False, invalid=False):
        nonlocal counts, index
        index += 1
        case = schema, payload, strict
        record = dict(seed=SEED, index=index, schema=schema, payload=payload.hex(), strict=strict)
        results = {}
        try:
            for kind, (process, pipe) in workers.items():
                pipe.send(case)
                if not pipe.poll(3):
                    pytest.fail(f"{kind} decode timeout, exit={process.exitcode}")
                try:
                    results[kind], current = pipe.recv()
                except EOFError:
                    pytest.fail(f"{kind} decoder exited, exit={process.exitcode}")
            ref, native, hooked = results["stock"], results["native"], results["tier1"]
            assert ref != ("error", "builtins", "MemoryError")
            assert hooked == ref
            hit = native[0] == "ok"
            assert current == (counts[0] + hit, counts[1] + (not hit))
            counts = current
            if invalid:
                assert ref[0] == "error"
            if valid:
                assert hit and ref[0] == "ok"
            if bounded or ref[0] == "error":
                assert native == ("fallback",)
            else:
                assert native == ("fallback",) or native == ref
        except BaseException as exc:
            path = tmp_path / f"abi-{SEED}-{index}.json"
            path.write_text(json.dumps(dict(record, results=repr(results))))
            exc.add_note(f"{path} {record!r}")
            raise

    try:
        for kind in ("native", "stock", "tier1"):
            parent, child = ctx.Pipe()
            process = ctx.Process(target=_worker, args=(kind, child))
            process.start()
            child.close()
            workers[kind] = process, parent
            assert parent.poll(30) and parent.recv() == "ready", kind
        yield check
    finally:
        for process, pipe in workers.values():
            if process.is_alive():
                try:
                    pipe.send(None)
                except OSError:
                    pass
            process.join(1)
            if process.is_alive():
                process.kill()
                process.join()
            pipe.close()


def test_recursive_abi_differential_fuzz_valid_and_mutated(check_decode):
    rng = random.Random(SEED)

    for schema in SCHEMAS:
        for _ in range(25):
            vals = [_gen_val(rng, s) for s in schema]
            ref_enc = eth_abi.encode(schema, vals)
            got_enc = core.try_abi_encode(schema, vals)
            assert got_enc is not GUARD_FALLBACK
            assert got_enc == ref_enc

            # 1. Valid decode in both strict=True and strict=False (must hit natively!)
            for strict in (True, False):
                check_decode(schema, ref_enc, strict, valid=True)

            # 2. Truncation mutations
            if len(ref_enc) > 0:
                for cut in (0, 1, 15, 31, len(ref_enc) // 2, len(ref_enc) - 1):
                    if cut < len(ref_enc):
                        for strict in (True, False):
                            check_decode(schema, ref_enc[:cut], strict)

            # 3. Adversarial word / offset / padding byte mutations
            if len(ref_enc) >= 32:
                nwords = len(ref_enc) // 32
                for _m in range(4):
                    buf = bytearray(ref_enc)
                    widx = rng.randrange(nwords)
                    mutation = rng.randrange(6)
                    if mutation == 0:
                        # Corrupt offset word to 0 (points into head -> InvalidPointer)
                        buf[widx * 32 : (widx + 1) * 32] = (0).to_bytes(32, "big")
                    elif mutation == 1:
                        # Corrupt offset word to 1 (unaligned < head -> InvalidPointer)
                        buf[widx * 32 : (widx + 1) * 32] = (1).to_bytes(32, "big")
                    elif mutation == 2:
                        # Huge offset (2^255 or len+64)
                        bad_off = rng.choice([len(buf) + 64, 1 << 65, 1 << 255])
                        buf[widx * 32 : (widx + 1) * 32] = bad_off.to_bytes(32, "big")
                    elif mutation == 3:
                        # Flip padding byte in word (catches strict & non-strict NonEmptyPaddingBytes)
                        buf[widx * 32 + rng.choice([0, 1, 11, 30, 31])] ^= rng.choice([0x01, 0x02, 0x80, 0xFF])
                    elif mutation == 4:
                        # Flip invalid UTF-8 byte in tail
                        pos = rng.randrange(len(buf))
                        buf[pos] = 0xFF
                    else:
                        # Random byte flip
                        pos = rng.randrange(len(buf))
                        buf[pos] ^= rng.randint(1, 255)
                    mutated = bytes(buf)
                    for strict in (True, False):
                        check_decode(schema, mutated, strict)


def _word(value):
    return value.to_bytes(32, "big")


def test_adversarial_offsets_and_lengths(check_decode):
    start = _word(32)
    for strict in (True, False):
        for size in (2**64 - 1, 2**255, 2**256 - 1):
            for schema in ("bytes", "uint256[]", "uint256[][]"):
                check_decode([schema], start + _word(size), strict)
        for schema, payload in [
            (["bytes", "bytes"], _word(64) * 2 + _word(1) + b"x".ljust(32, b"\0")),
            (["string"], start + _word(1) + b"\xff".ljust(32, b"\0")),
            (["bytes"], start + _word(1) + b"x" * 32),
            (["bytes[]"], start + _word(1) + start + _word(1) + b"x" * 32),
            (["int8"], _word(128)),
            (["int16"], b"\xff" * 30 + b"\0\1"),
            (["uint256[][]"], start + _word(1) + _word(0)),
        ]:
            check_decode(schema, payload, strict)
        # 32 aliases at each level produce 32**3 leaves from just 100 words.
        fan = _word(32) + _word(32 * 32) * 32
        check_decode(["uint256[][][]"], start + fan * 2 + _word(32) + _word(42) * 32,
                     strict, bounded=True)


def test_recursive_abi_end_to_end_exception_and_refcount_parity(check_decode):
    """Verify full Tier 1 hooked eth_abi.decode raises identical exceptions on malformed payloads and is refcount-neutral."""
    types = ["(uint256,uint256[])[]"]
    valid = eth_abi.encode(types, [[(1, [2, 3]), (4, [])]])
    bad_cases = [
        (0).to_bytes(32, "big") + valid[32:],            # InvalidPointer (< head)
        (1).to_bytes(32, "big") + valid[32:],            # InvalidPointer (unaligned < head)
        valid[:-3],                                      # InsufficientDataBytes
        (32).to_bytes(32, "big") + (1).to_bytes(32, "big") + (0).to_bytes(32, "big") + b"\x00" * 32,
    ]
    check_decode(types, valid, True, valid=True)
    for payload in bad_cases:
        check_decode(types, payload, True, invalid=True)

    # Refcount neutrality on repeated nested encode/decode & fallback
    gc.collect()
    rc_before = sys.getrefcount(types)
    for _ in range(500):
        _ = core.try_abi_decode(types, valid, 1, 0, None, None, None)
        _ = core.try_abi_decode(types, bad_cases[0], 1, 0, None, None, None)
    gc.collect()
    assert sys.getrefcount(types) == rc_before


def test_partial_tuple_cleanup_on_wrapper_allocation_failure():
    class Box:
        alive = 0

        def __init__(self, value):
            Box.alive += 1
            if value == fail_at:
                raise MemoryError

        def __del__(self):
            Box.alive -= 1

    for types, values in [(["uint256[]"], [[1, 2, 3]]), (["(uint256,uint256[])"], [(1, [2, 3])])]:
        data = bytearray(eth_abi.encode(types, values))
        for fail_at in (1, 2, 3):
            with pytest.raises(MemoryError):
                core.try_abi_decode(types, data, True, False, Box, None, None)
            gc.collect()
            assert Box.alive == 0
            data.extend(b"x")  # exported Py_buffer must have been released
            data.pop()
