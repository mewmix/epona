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
