"""Optional SIMD default scanner. Leave loads, decode and keyword handling intact."""
import sys
from types import FunctionType, ModuleType

from epona.native_loader import hook


class JsonBackend:
    def __init__(self, registry, telemetry):
        self.telemetry = telemetry
        self.decoder = None
        registry.register_module_hook("json", self.install)
        registry.register_uninstall_hook(self.uninstall)

    def install(self, module):
        import _json
        if type(module) is not ModuleType or self.decoder is not None:
            return
        decoder = vars(module).get("_default_decoder")
        if type(decoder) is not vars(module).get("JSONDecoder"):
            return
        scanner = vars(decoder).get("scan_once")
        if (type(scanner) is not _json.make_scanner or scanner.parse_float is not float
                or scanner.parse_int is not int or not scanner.strict
                or scanner.object_hook is not None or scanner.object_pairs_hook is not None
                or getattr(scanner, "array_hook", None) is not None):
            return
        self.original = scanner
        self.scanner = hook._json_scanner(scanner)
        self.decoder = decoder
        self.reset_stats()
        decoder.scan_once = self.scanner
        global _active
        import os
        if os.environ.get("EPONA_SIMD_JSON") == "1":
            self.module = module
            self.chain = _chain(module,decoder)
            if self.chain:
                _active = self

    def valid(self):
        if self is not _active or self.decoder is None:
            return False
        current = _chain(self.module,self.decoder)
        return current is not None and all(a is b for a,b in zip(self.chain,current))

    def reset_stats(self):
        self.baseline = hook._json_stats()

    def sync(self):
        if self.decoder is not None:
            stats = hook._json_stats()
            for category, key in ((self.telemetry.tier1_hits, "materialized"),
                                  (self.telemetry.tier1_fallbacks, "declined")):
                count = stats[key] - self.baseline[key]
                if count:
                    category["json.scan_once"] += count
            self.baseline = stats

    def uninstall(self):
        global _active
        if self is _active:
            _active = None
        self.sync()
        if self.decoder is not None and self.decoder.scan_once is self.scanner:
            self.decoder.scan_once = self.original
        self.decoder = None


# Tier 3 may bypass the Python decoder only while the default call chain
# observed at activation is intact. Path A needs no such assumption.
_active = None


def _chain(module, decoder):
    if type(module) is not ModuleType or sys.modules.get("json") is not module:
        return None
    mod = vars(module)
    if type(decoder) is not mod.get("JSONDecoder") or type(mod.get("decoder")) is not ModuleType:
        return None
    if mod.get("_default_decoder") is not decoder or "__getattribute__" in vars(type(decoder)):
        return None
    helpers = vars(mod["decoder"])
    if any(key in mod for key in ("isinstance","str","bytes","bytearray")) or "len" in helpers:
        return None
    cls = type(decoder)
    instance = vars(decoder)
    if "decode" in instance or "raw_decode" in instance:
        return None
    functions = (mod.get("loads"), mod.get("detect_encoding"), vars(cls).get("decode"),
                 vars(cls).get("raw_decode"))
    state = []
    for fn, name in zip(functions, ("loads","detect_encoding","decode","raw_decode")):
        if type(fn) is not FunctionType or fn.__code__.co_name != name:
            return None
        if fn.__code__.co_filename != fn.__globals__.get("__file__"):
            return None
        if fn.__globals__ is not (mod if name in ("loads","detect_encoding") else helpers):
            return None
        state.extend((fn, fn.__code__, fn.__defaults__))
    defaults = functions[0].__kwdefaults__
    if (type(defaults) is not dict or len(defaults) != functions[0].__code__.co_kwonlyargcount
            or any(v is not None for v in defaults.values())):
        return None
    state.extend((mod.get("_default_decoder"),instance.get("scan_once")))
    return state
