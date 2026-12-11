"""Opt-in integration with CPython's default JSON conversion paths."""

from __future__ import annotations

from epona.native_loader import GUARD_FALLBACK, core


class DecimalJson:
    def __init__(self, *, detailed=False):
        self._detailed = detailed
        self._decoder = None
        self._installed_scan = None
        self._installed_factory = None
        self._baseline = None
        self._final = None
        self._previous_diagnostics = None

    def install(self):
        import _json
        import json
        from types import SimpleNamespace

        if not hasattr(core, "try_json_decimal_dump"):
            return
        if hasattr(core, "json_decimal_stats"):
            self._baseline = core.json_decimal_stats()
            self._previous_diagnostics = core.json_decimal_diagnostics(self._detailed)
        note_skip = getattr(core, "json_decimal_encode_skip", None) if self._detailed else None
        decoder = json._default_decoder
        scanner = decoder.scan_once
        if (type(scanner) is _json.make_scanner and scanner.parse_float is float
                and scanner.object_hook is None and scanner.object_pairs_hook is None
                and getattr(scanner, "array_hook", None) is None):
            context = SimpleNamespace(
                strict=scanner.strict, object_hook=None, object_pairs_hook=None, array_hook=None,
                parse_float=core.json_parse_decimal, parse_int=scanner.parse_int,
                parse_constant=scanner.parse_constant,
            )
            installed_scan = _json.make_scanner(context)
            self._decoder = decoder
            self._original_scan = scanner
            self._installed_scan = installed_scan
            decoder.scan_once = installed_scan

        original = json.encoder.c_make_encoder
        if original is not _json.make_encoder:
            return

        def make_encoder(markers, default, encoder, indent, key_separator,
                         item_separator, sort_keys, skipkeys, allow_nan):
            args = (markers, default, encoder, indent, key_separator,
                    item_separator, sort_keys, skipkeys, allow_nan)
            if (type(markers) is not dict or markers or encoder is not _json.encode_basestring_ascii
                    or indent is not None or sort_keys is not False or skipkeys is not False
                    or type(key_separator) is not str or type(item_separator) is not str
                    or type(allow_nan) is not bool
                    or (key_separator, item_separator) not in ((": ", ", "), (":", ","))):
                if note_skip is not None:
                    note_skip(False)
                return original(*args)
            compact = key_separator == ":"

            def encode(value, level):
                kind = type(value)
                if (type(level) is int and level == 0
                        and (kind is list or kind is tuple or kind is dict or kind is float)):
                    result = core.try_json_decimal_dump(value, compact)
                    if result is not GUARD_FALLBACK:
                        return [result]
                elif note_skip is not None:
                    note_skip(True)
                return original(*args)(value, level)

            return encode

        self._encoder_module = json.encoder
        self._original_factory = original
        self._installed_factory = make_encoder
        json.encoder.c_make_encoder = make_encoder

    def uninstall(self):
        if self._decoder is not None and self._decoder.scan_once is self._installed_scan:
            self._decoder.scan_once = self._original_scan
        if self._installed_factory is not None and self._encoder_module.c_make_encoder is self._installed_factory:
            self._encoder_module.c_make_encoder = self._original_factory
        self._decoder = self._installed_scan = self._installed_factory = None
        if self._previous_diagnostics is not None:
            self._final = core.json_decimal_stats()
            core.json_decimal_diagnostics(self._previous_diagnostics)
            self._previous_diagnostics = None

    def reset_stats(self):
        if self._baseline is not None:
            self._baseline = self._final if self._final is not None else core.json_decimal_stats()

    def stats(self):
        if self._baseline is None:
            return {}
        end = self._final if self._final is not None else core.json_decimal_stats()
        counters = {name: value - self._baseline[name] for name, value in end.items() if name != "reasons"}
        if self._detailed:
            counters["reasons"] = {
                name: value - self._baseline["reasons"][name]
                for name, value in end["reasons"].items()
                if value != self._baseline["reasons"][name]
            }
        return counters
