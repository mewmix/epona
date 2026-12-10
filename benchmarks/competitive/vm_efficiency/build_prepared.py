"""Build the prepared-map prototype in an isolated native research checkout."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

from workloads import ROOT


BRIDGE = '''
extern PyObject *za_vm_prepared_map(const ZaVmProgram *, PyObject *, int);

static PyObject *py_vm_prepared_map(PyObject *m, PyObject *args) {
    PyObject *capsule, *sequence;
    int reuse;
    if (!PyArg_ParseTuple(args, "OOp", &capsule, &sequence, &reuse))
        return NULL;
    if (!PyCapsule_IsValid(capsule, "epona.ctx_native_fn") ||
        PyCapsule_GetDestructor(capsule) != release_vm_kernel_capsule) {
        PyErr_SetString(PyExc_TypeError, "expected an Epona VM capsule");
        return NULL;
    }
    const ZaVmCapsule *vm = PyCapsule_GetPointer(capsule, "epona.ctx_native_fn");
    if (!vm)
        return NULL;
    PyObject *result = za_vm_prepared_map(&vm->prog, sequence, reuse);
    if (!result && !PyErr_Occurred()) {
        ModuleState *state = PyModule_GetState(m);
        return Py_NewRef(state->guard_fallback);
    }
    return result;
}
'''


def build(output, sanitize=False):
    for folder in ('native', 'src'):
        shutil.copytree(ROOT / folder, output / folder, dirs_exist_ok=True)
    zig = output / 'native' / 'ir_vm.zig'
    zig.write_text(zig.read_text() + '\n' + Path(__file__).with_name('prepared_map.zig').read_text())
    bridge = output / 'native' / 'module_core.c'
    source = bridge.read_text()
    marker = 'static PyObject *py_make_vm_kernel('
    method = '    {"make_vm_kernel",'
    assert source.count(marker) == source.count(method) == 1
    source = source.replace(marker, BRIDGE + '\n' + marker, 1)
    bridge.write_text(source.replace(method, '    {"vm_prepared_map", py_vm_prepared_map, METH_VARARGS, NULL},\n' + method, 1))
    linker = 'gcc -shared'
    if sanitize:
        linker += ' -fsanitize=address,undefined -fno-omit-frame-pointer'
        build_file = output / 'native' / 'build_native.py'
        build_file.write_text(build_file.read_text().replace('"ReleaseFast",', '"Debug", "-fno-stack-check",'))
    loader = ('import runpy,sysconfig; '
              f'sysconfig.get_config_vars()["LDSHARED"]={linker!r}; '
              'runpy.run_path("native/build_native.py", run_name="__main__")')
    subprocess.run([sys.executable, '-c', loader], cwd=output, check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--sanitize', action='store_true')
    args = parser.parse_args()
    build(args.output, args.sanitize)
