"""Install only the research encoder inside a benchmark worker."""

from contextlib import contextmanager
import importlib
import json.encoder


@contextmanager
def experiment(variant):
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
