"""Install a research codec inside a benchmark worker."""

from contextlib import contextmanager
import importlib
import json
import json.encoder
import json.scanner


DECODERS = ('decode_control', 'shape', 'shape_counted', 'shape_raw', 'shape_raw_counted')
STRING_SCANS = ('scan_baseline', 'scan_dispatched', 'scan_counted', 'scan_shape')
DECODER_PROBES = (*DECODERS, *STRING_SCANS)
NUMERIC = ('numeric_control', 'numeric_el', 'numeric_dragon', 'numeric_reciprocal',
           'numeric_simd', 'numeric_all', 'numeric_shape_control', 'numeric_shape')


@contextmanager
def experiment(variant):
    if variant not in (*DECODER_PROBES, *NUMERIC, 'control', 'candidate'):
        raise ValueError('Unrecognized lab variant')
    module = importlib.import_module(f'_json_lab_{variant}')
    bindings = []
    if variant in (*DECODER_PROBES, *NUMERIC):
        decoder = json._default_decoder
        bindings.extend((
            (decoder, 'scan_once', module.make_scanner(decoder)),
            (json.scanner, 'make_scanner', module.make_scanner),
            (json.scanner, 'c_make_scanner', module.make_scanner),
        ))
    if variant not in DECODER_PROBES:
        bindings.extend((json.encoder, name, func) for name, func in (
            ('c_make_encoder', module.make_encoder),
            ('encode_basestring', module.encode_basestring),
            ('encode_basestring_ascii', module.encode_basestring_ascii),
        ))
    prior = [(obj, name, getattr(obj, name)) for obj, name, _ in bindings]
    for obj, name, value in bindings:
        setattr(obj, name, value)
    try:
        yield module if variant in (*DECODER_PROBES, *NUMERIC) else None
    finally:
        for obj, name, value in prior:
            setattr(obj, name, value)
