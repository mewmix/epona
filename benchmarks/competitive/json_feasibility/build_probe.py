"""Build identical-source controls for the isolated CPython JSON experiments."""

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


def shape_decoding(source):
    source = replace_once(source, '    PyObject *memo;\n} PyScannerObject;',
                          '    PyObject *memo;\n    struct EponaJsonContext *epona_shape;\n} PyScannerObject;')
    start = 'static PyObject *\n_parse_object_unicode('
    source = replace_once(source, start, '#include "pycore_dict.h"\n#include "shape_decode.h"\n\n' + start)
    init = '    int has_pairs_hook = (s->object_pairs_hook != Py_None);\n    Py_ssize_t next_idx;'
    source = replace_once(source, init, init + '''
    EponaJsonContext *context = s->epona_shape;
    EponaJsonLayout *layout = NULL;
    unsigned int field = 0;
    if (context && context->valid && context->depth <= EPONA_JSON_DEPTH)
        layout = &context->layouts[context->depth - 1];
''')
    key = '''            key = scanstring_unicode(pystr, idx + 1, s->strict, &next_idx);
            if (key == NULL)
                goto bail;
            memokey = PyDict_SetDefault(s->memo, key, key);
            if (memokey == NULL) {
                goto bail;
            }
            Py_SETREF(key, Py_NewRef(memokey));'''
    source = replace_once(source, key, '''            bool tracked = layout && field < EPONA_JSON_FIELDS &&
                           epona_shape_valid(s, context);
            const char *raw = (const char *)str + (idx + 1) * kind;
            const EponaJsonKeySpan *span = tracked && field < layout->count ?
                &layout->spans[field] : NULL;
            if (span && span->units && span->units <= end_idx - idx &&
                memcmp(raw, span->raw, span->units * kind) == 0) {
                /* Equal raw units through the closing quote imply an equal
                 * decoded key. The memo already supplied its exact str/hash. */
                key = Py_NewRef(layout->names[field]);
                next_idx = idx + 1 + span->units;
                SHAPE_COUNT(shape_hits);
            }
            else {
#ifdef EPONA_JSON_RAW_CACHE
                EponaJsonRawBucket *bucket =
                    tracked ? epona_raw_bucket(context, raw, kind, end_idx - idx) : NULL;
                const EponaJsonRawEntry *raw_hit =
                    bucket ? epona_raw_lookup(bucket, raw, kind, end_idx - idx) : NULL;
                if (raw_hit) {
                    key = Py_NewRef(raw_hit->name);
                    next_idx = idx + 1 + raw_hit->span.units;
                    SHAPE_COUNT(raw_hits);
                }
                else
#endif
                {
                    SHAPE_COUNT(shape_misses);
                    key = scanstring_unicode(pystr, idx + 1, s->strict, &next_idx);
                    if (key == NULL)
                        goto bail;
                    bool update_memo = context && epona_shape_valid(s, context);
                    memokey = PyDict_SetDefault(s->memo, key, key);
                    if (memokey == NULL)
                        goto bail;
                    Py_SETREF(key, Py_NewRef(memokey));
                    if (update_memo)
                        context->memo_version = epona_memo_version(s);
#ifdef EPONA_JSON_RAW_CACHE
                    if (bucket && context->valid)
                        epona_raw_remember(bucket, raw, next_idx - idx - 1, key);
#endif
                }
                if (tracked && context->valid) {
                    Py_ssize_t units = next_idx - idx - 1;
                    layout->names[field] = key;
                    layout->spans[field] = (EponaJsonKeySpan){
                        .raw = raw, .units = units <= EPONA_JSON_KEY_UNITS ? units : 0,
                    };
                }
            }
            if (field < EPONA_JSON_FIELDS)
                field++;''')
    end = '    *next_idx_ptr = idx + 1;\n\n    if (has_pairs_hook)'
    source = replace_once(source, end, '    if (layout)\n        layout->count = field;\n' + end)
    parse_object = '            res = _parse_object_unicode(s, pystr, idx + 1, next_idx_ptr);'
    source = replace_once(source, parse_object, '''            if (s->epona_shape)
                s->epona_shape->depth++;
''' + parse_object + '''
            if (s->epona_shape)
                s->epona_shape->depth--;''')
    constant = '    /* rval = parse_constant(constant) */'
    source = replace_once(source, constant, '''    if (s->epona_shape && s->epona_shape->valid) {
        s->epona_shape->valid = false;
        SHAPE_COUNT(shape_disabled);
    }
''' + constant)
    call = '        rval = scan_once_unicode(self, pystr, idx, &next_idx);'
    source = replace_once(source, call, '''        if (self->epona_shape) {
            /* Re-entry still shares and clears the scanner memo. */
            self->epona_shape->valid = false;
            SHAPE_COUNT(shape_disabled);
            rval = scan_once_unicode(self, pystr, idx, &next_idx);
        }
        else if (PyUnicode_CheckExact(pystr) && PyUnicode_GET_LENGTH(pystr) >= 256 &&
                 self->object_hook == Py_None && self->object_pairs_hook == Py_None &&
                 self->parse_int == (PyObject *)&PyLong_Type &&
                 self->parse_float == (PyObject *)&PyFloat_Type) {
            rval = epona_shape_scan(self, pystr, idx, &next_idx);
        }
        else {
            rval = scan_once_unicode(self, pystr, idx, &next_idx);
        }''')
    methods = 'static PyMethodDef speedups_methods[] = {'
    source = replace_once(source, methods, methods + '''
#ifdef EPONA_JSON_SHAPE_STATS
    {"_epona_shape_stats", epona_shape_stats, METH_NOARGS, NULL},
#endif''')
    slot = '    {Py_mod_multiple_interpreters, Py_MOD_PER_INTERPRETER_GIL_SUPPORTED},'
    return replace_once(source, slot, '''#ifdef EPONA_JSON_SHAPE_STATS
    {Py_mod_multiple_interpreters, Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED},
#else
''' + slot + '''
#endif''')


def numeric_conversion(source):
    source = replace_once(source, '#include <stdbool.h>                // bool',
                          '#include <stdbool.h>                // bool\n#include "numeric_probe.h"')
    anchor = '        n = idx - start;\n        numstr = PyBytes_FromStringAndSize(NULL, n);'
    source = replace_once(source, anchor, '''        n = idx - start;
#ifdef EPONA_NUMBER_EL
        if (is_float) {
            rval = number_try_float(str, kind, start, n);
            if (rval || PyErr_Occurred()) {
                *next_idx_ptr = idx;
                return rval;
            }
        }
#endif
        numstr = PyBytes_FromStringAndSize(NULL, n);''')
    source = replace_once(source, '    return PyFloat_Type.tp_repr(obj);', '    return number_float(obj);')
    for var in ('obj', 'key'):
        source = replace_once(source, f'PyLong_Type.tp_repr({var})', f'number_long({var})')
    methods = 'static PyMethodDef speedups_methods[] = {'
    return replace_once(source, methods, methods + '''
    {"number_text", number_text, METH_O, NULL},
    {"number_parse", number_parse, METH_O, NULL},
    {"number_ifma", number_ifma, METH_NOARGS, NULL},''')


def numeric_builds(original, output, deps, flags):
    pins = json.loads((HERE / 'numeric_inputs.json').read_text())
    for name, sha in pins.items():
        root = deps / name
        actual = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
        if actual != sha:
            raise ValueError(f'{name} expected {sha}, found {actual}')
        subprocess.run(['git', '-C', str(root), 'diff', '--quiet', 'HEAD', '--', 'include'], check=True)
    obj = output / 'numeric_kernel.o'
    subprocess.run(['g++', '-std=c++17', '-fPIC', *flags, '-fno-exceptions', '-fno-rtti',
                    *(f'-I{deps / name / "include"}' for name in pins),
                    '-c', str(HERE / 'numeric_kernel.cpp'), '-o', str(obj)], check=True)
    el, dragon, recip, simd = ('-DEPONA_NUMBER_' + name for name in ('EL', 'DRAGON', 'RECIPROCAL', 'SIMD'))
    plain = numeric_conversion(original)
    mixed = numeric_conversion(shape_decoding(original))
    variants = {
        'numeric_control': (plain, []),
        'numeric_el': (plain, [el]),
        'numeric_dragon': (plain, [dragon]),
        'numeric_reciprocal': (plain, [recip]),
        'numeric_simd': (plain, [simd]),
        'numeric_all': (plain, [el, dragon, simd]),
        'numeric_shape_control': (mixed, ['-DEPONA_JSON_RAW_CACHE']),
        'numeric_shape': (mixed, ['-DEPONA_JSON_RAW_CACHE', el, dragon, simd]),
    }
    return [(name, src, [str(obj), '-lstdc++'], defines) for name, (src, defines) in variants.items()]


def string_scanning(source):
    anchor = 'static PyObject *\nscanstring_unicode('
    source = replace_once(source, anchor, '#include "string_scan.h"\n\n' + anchor)
    source = replace_once(source, '            for (next = end; next < len; next++) {', '''            Py_ssize_t prefix_end = end + Py_MIN(len - end, 16);
            for (next = end; next < prefix_end; next++) {''')
    source = replace_once(source, '            c = d;', '''            if (next == prefix_end && next < len) {
                next += epona_string_scan((const unsigned char *)buf + next * kind,
                                          len - next, kind, strict);
                d = next == len ? 0 : PyUnicode_READ(kind, buf, next);
                if (d <= 0x1f && strict && next != len) {
                    raise_errmsg("Invalid control character at", pystr, next);
                    goto bail;
                }
            }
            c = d;''')
    methods = 'static PyMethodDef speedups_methods[] = {'
    source = replace_once(source, methods, methods + '''
#ifdef EPONA_SCAN_COUNT
    {"_epona_scan_stats", epona_string_scan_stats, METH_NOARGS, NULL},
#endif''')
    slot = '    {Py_mod_multiple_interpreters, Py_MOD_PER_INTERPRETER_GIL_SUPPORTED},'
    return replace_once(source, slot, '''#ifdef EPONA_SCAN_COUNT
    {Py_mod_multiple_interpreters, Py_MOD_MULTIPLE_INTERPRETERS_NOT_SUPPORTED},
#else
''' + slot + '''
#endif''')


def string_scan_builds(original, output, sanitize):
    from platform import machine

    probe = HERE.parents[2] / 'native' / 'json_scan_probe.zig'
    zig_flags = ['-O', 'Debug', '-fno-stack-check'] if sanitize else ['-O', 'ReleaseFast']

    def compile_kernel(name, cpu):
        obj = output / f'{name}.o'
        subprocess.run([sys.executable, '-m', 'ziglang', 'build-obj', str(probe),
                        *zig_flags, f'-mcpu={cpu}', '-fPIC', f'-femit-bin={obj}'], check=True)
        return str(obj)

    scan = string_scanning(original)
    shape = shape_decoding(original)
    baseline = [compile_kernel('scan_baseline', 'baseline')]
    optimized, dispatch = baseline, []
    if machine() == 'x86_64':
        optimized = [*baseline, compile_kernel('scan_avx2', 'baseline+avx2')]
        dispatch = ['-DEPONA_SCAN_AVX2']
    raw_cache = ['-DEPONA_JSON_RAW_CACHE']
    return [('decode_control', original, [], []), ('shape_raw', shape, [], raw_cache),
            ('scan_baseline', scan, baseline, []), ('scan_dispatched', scan, optimized, dispatch),
            ('scan_counted', scan, optimized, [*dispatch, '-DEPONA_SCAN_COUNT']),
            ('scan_shape', string_scanning(shape), optimized, [*dispatch, *raw_cache])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cpython_source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--sanitize', action='store_true')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--decoder', action='store_true', help='Build the repeated-layout decoder experiment')
    mode.add_argument('--numeric-deps', type=Path, help='Build numeric probes using pinned dependency checkouts')
    mode.add_argument('--string-scan', action='store_true', help='Build the decoded-string SIMD scan experiment')
    args = parser.parse_args()
    if sys.version_info[:3] != (3, 12, 14):
        raise RuntimeError('The private API probe targets CPython 3.12.14')
    raw = args.cpython_source.read_bytes()
    manifest = json.loads((HERE / 'inputs.json').read_text())
    if hashlib.sha256(raw).hexdigest() != manifest['cpython_module_sha256']:
        raise ValueError('CPython source checksum mismatch')
    original = raw.decode()
    args.output.mkdir(parents=True, exist_ok=True)
    c_flags = ['-O1', '-g', '-fsanitize=address,undefined'] if args.sanitize else ['-O3']
    if args.numeric_deps:
        builds = numeric_builds(original, args.output, args.numeric_deps, c_flags)
    elif args.string_scan:
        builds = string_scan_builds(original, args.output, args.sanitize)
    elif args.decoder:
        candidate = shape_decoding(original)
        raw_cache = '-DEPONA_JSON_RAW_CACHE'
        counted = '-DEPONA_JSON_SHAPE_STATS'
        builds = [('decode_control', original, [], []), ('shape', candidate, [], []),
                  ('shape_counted', candidate, [], [counted]), ('shape_raw', candidate, [], [raw_cache]),
                  ('shape_raw_counted', candidate, [], [raw_cache, counted])]
    else:
        quoted_obj = args.output / 'quoted_ascii.o'
        zig_flags = ['-O', 'Debug', '-fno-stack-check'] if args.sanitize else ['-O', 'ReleaseFast']
        subprocess.run([sys.executable, '-m', 'ziglang', 'build-obj', str(HERE / 'quoted_ascii.zig'),
                        *zig_flags, '-mcpu=baseline', '-fPIC', f'-femit-bin={quoted_obj}'], check=True)
        builds = [('control', original, [], []), ('candidate', experimental(original), [str(quoted_obj)], [])]
    include = Path(sysconfig.get_path('include'))
    for variant, source, objects, defines in builds:
        name = f'_json_lab_{variant}'
        source = replace_once(source, 'PyInit__json(void)', f'PyInit_{name}(void)')
        source = replace_once(source, '.m_name = "_json",', f'.m_name = "{name}",')
        file = args.output / f'{name}.c'
        file.write_text(source)
        extension = args.output / (name + sysconfig.get_config_var('EXT_SUFFIX'))
        subprocess.run(['gcc', *c_flags, *defines, '-fPIC', '-shared', f'-I{include}', f'-I{include / "internal"}',
                        f'-I{HERE}', str(file), *objects, '-o', str(extension)], check=True)
        print(extension)


if __name__ == '__main__':
    main()
