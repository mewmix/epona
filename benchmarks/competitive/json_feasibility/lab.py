"""Install a research codec inside a benchmark worker."""

from contextlib import contextmanager
import importlib
import json
import json.encoder
import json.scanner


DECODERS = ('decode_control', 'shape', 'shape_counted', 'shape_raw', 'shape_raw_counted')


@contextmanager
def experiment(variant):
    if variant in DECODERS:
        module = importlib.import_module(f'_json_lab_{variant}')
        decoder = json._default_decoder
        prior = json.scanner.make_scanner, json.scanner.c_make_scanner, decoder.scan_once
        decoder.scan_once = module.make_scanner(decoder)
        json.scanner.make_scanner = json.scanner.c_make_scanner = module.make_scanner
        try:
            yield module
        finally:
            json.scanner.make_scanner, json.scanner.c_make_scanner, decoder.scan_once = prior
        return
    if variant not in ('control', 'candidate'):
        raise ValueError('Unrecognized lab variant')
    module = importlib.import_module(f'_json_lab_{variant}')
    binding = {
        'c_make_encoder': module.make_encoder,
        'encode_basestring': module.encode_basestring,
        'encode_basestring_ascii': module.encode_basestring_ascii,
    }
    prior = {name: getattr(json.encoder, name) for name in binding}
    for name, value in binding.items():
        setattr(json.encoder, name, value)
    try:
        yield
    finally:
        for name, value in prior.items():
            setattr(json.encoder, name, value)
