"""Optional SIMD default scanner. Leave loads, decode and keyword handling intact."""
from types import ModuleType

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
        self.sync()
        if self.decoder is not None and self.decoder.scan_once is self.scanner:
            self.decoder.scan_once = self.original
        self.decoder = None
