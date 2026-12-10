"""Build an identical-source control and a single CPython encoder experiment."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import sysconfig


HERE = Path(__file__).resolve().parent


def replace_once(source, needle, replacement):
    if source.count(needle) != 1:
        raise ValueError('CPython encoder source does not match the pinned layout')
    return source.replace(needle, replacement, 1)


def experimental(source):
    start = ('static int\nencoder_listencode_obj(PyEncoderObject *s, _PyUnicodeWriter *writer,\n'
             '                       PyObject *obj, Py_ssize_t indent_level)\n{')
    source = replace_once(source, start, '#include "quoted_ascii.h"\n\n' + start)
    value = '    else if (PyUnicode_Check(obj)) {\n        PyObject *encoded = encoder_encode_string(s, obj);'
    source = replace_once(source, value, '''    else if (PyUnicode_Check(obj)) {
        int fast_ascii = try_write_quoted_ascii(s, writer, obj);
        if (fast_ascii != 0)
            return fast_ascii < 0 ? -1 : 0;
        PyObject *encoded = encoder_encode_string(s, obj);''')
    key = '''    encoded = encoder_encode_string(s, keystr);
    Py_DECREF(keystr);
    if (encoded == NULL) {
        return -1;
    }

    if (_steal_accumulate(writer, encoded) < 0) {
        return -1;
    }'''
    source = replace_once(source, key, '''    int fast_ascii = try_write_quoted_ascii(s, writer, keystr);
    if (fast_ascii == 0) {
        encoded = encoder_encode_string(s, keystr);
        Py_DECREF(keystr);
        if (encoded == NULL || _steal_accumulate(writer, encoded) < 0) {
            return -1;
        }
    }
    else {
        Py_DECREF(keystr);
        if (fast_ascii < 0) {
            return -1;
        }
    }''')
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cpython_source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--sanitize', action='store_true')
    args = parser.parse_args()
    if sys.version_info[:3] != (3, 12, 14):
        raise RuntimeError('The private API probe targets CPython 3.12.14')
    raw = args.cpython_source.read_bytes()
    manifest = json.loads((HERE / 'inputs.json').read_text())
    if hashlib.sha256(raw).hexdigest() != manifest['cpython_module_sha256']:
        raise ValueError('CPython source checksum mismatch')
    original = raw.decode()
    args.output.mkdir(parents=True, exist_ok=True)
    quoted_obj = args.output / 'quoted_ascii.o'
    zig_flags = ['-O', 'Debug', '-fno-stack-check'] if args.sanitize else ['-O', 'ReleaseFast']
    c_flags = ['-O1', '-g', '-fsanitize=address,undefined'] if args.sanitize else ['-O3']
    subprocess.run([sys.executable, '-m', 'ziglang', 'build-obj', str(HERE / 'quoted_ascii.zig'),
                    *zig_flags, '-mcpu=baseline', '-fPIC', f'-femit-bin={quoted_obj}'], check=True)
    include = Path(sysconfig.get_path('include'))
    for variant, source in (('control', original), ('candidate', experimental(original))):
        name = f'_json_lab_{variant}'
        source = replace_once(source, 'PyInit__json(void)', f'PyInit_{name}(void)')
        source = replace_once(source, '.m_name = "_json",', f'.m_name = "{name}",')
        file = args.output / f'{name}.c'
        file.write_text(source)
        objects = [str(quoted_obj)] if variant == 'candidate' else []
        extension = args.output / (name + sysconfig.get_config_var('EXT_SUFFIX'))
        subprocess.run(['gcc', *c_flags, '-fPIC', '-shared', f'-I{include}', f'-I{include / "internal"}',
                        f'-I{HERE}', str(file), *objects, '-o', str(extension)], check=True)
        print(extension)


if __name__ == '__main__':
    main()
