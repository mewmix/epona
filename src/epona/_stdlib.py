"""Fail closed for unknown stdlib implementations, including patched functions."""

import hashlib
import sys

# SHA-256 of the wordcode and ordered global/attribute names. Requalify
# changed implementations against the public API before extending this table.
_SS = {
    11: "667bdb5ef9a45cb760f87c0dd03bf10a320696431635c2580309465b41d050e5",
    12: "5a99b516e614e39752fd6194e024907749993d5882c5eeb2ff0a5a8394db210d",
    13: "637ec04c1a0a6b7f16d9998b3d86c9ca42bb6e2b47d3180ea6144b11e00fa85d",
    14: "fbc5defe4f0ff3ee0638a7e47c1f56be53672dc3a6513f5c1fcb48493ba20941",
    15: "5ef16c68659bcd72c0ccc34703dd46b08ef69c6c3b25c0864f153b7521ba3662",
}


_RATIO = {
    11: "2005283e14b7e6f38605e6ece90a91b7b036274bd9e884411f6d817fe4ff8317",
    12: "db21e94e749f14c407726cab7c01a1d76ffca15a245a2c1b6186fcf2cf7f5116",
    13: "3979f7046b6b5670cba9fcd8339b8fdd8c92e52fdb3a60a738bd002c08c51c63",
    14: "a6713c21629d8429cefbf0001585d2efea7f943e7dd96bb59d5d1684aaf6e788",
    15: "0b2a1b02a39aff8a3d1d4708646a6e43f78d2739031b51f79cec71d3bb1c97ab",
}


def _matches(mod, fn, expected):
    if type(fn) is not type(_matches) or fn.__globals__ is not vars(mod):
        return False
    code = fn.__code__
    return hashlib.sha256(code.co_code + repr(code.co_names).encode()).hexdigest() == expected


def compatible(name, mod):
    if sys.implementation.name != "cpython" or mod.__name__ != name:
        return False
    try:
        if name == "statistics":
            import fractions
            return (mod.Fraction is fractions.Fraction and mod._ss.__defaults__ == (None,)
                    and _matches(mod, mod._ss, _SS.get(sys.version_info.minor))
                    and _matches(mod, mod._exact_ratio, _RATIO.get(sys.version_info.minor)))
        if sys.version_info[:2] != (3, 12):
            return False
        if name == "csv":
            import _csv
            return (mod.reader is _csv.reader and type(mod.DictReader) is type
                    and _matches(mod, mod.DictReader.__next__,
                                 "a70095819541a13b98187e8998793c778fce17b7d0b55f0e1b003b06c1b34751")
                    and _matches(mod, mod.DictReader.fieldnames.fget,
                                 "f45ca541fde547b10fc9c9005e2a46f3ad38ff24945da2a0f670863c50a558ca"))
        if name == "dataclasses":
            return (_matches(mod, mod.asdict,
                             "7b4da3858cabb21dff5250dba1b1a58a27c6a2ddbe24dea352ea62539d6d684b")
                    and _matches(mod, mod._asdict_inner,
                                 "62fa414949928e45f7f3233c7e7d25d6debc13c7a325cddc6c2b23bc1613b0f8")
                    and mod.fields.__globals__ is vars(mod))
    except AttributeError:
        return False
    return False


def finish_csv_row(reader, row):
    """Continue after next(self.reader), including after a reentrant input callback."""
    reader.line_num = reader.reader.line_num
    while row == []:
        row = next(reader.reader)
    result = dict(zip(reader.fieldnames, row))
    width = len(reader.fieldnames)
    if width < len(row):
        result[reader.restkey] = row[width:]
    elif width > len(row):
        for key in reader.fieldnames[len(row):]:
            result[key] = reader.restval
    return result
