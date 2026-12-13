"""Differential output digests for the two general workers with native hits."""
import hashlib
import json
from pathlib import Path
import runpy
import sys

import engine

mode = sys.argv[1]
runtime, _ = engine.start(mode)
import pyperformance
import django.conf

root = Path(pyperformance.__file__).parent / 'data-files/benchmarks'
spectral = runpy.run_path(str(root / 'bm_spectral_norm/run_benchmark.py'))
vectors = hashlib.sha256()
for n in [7, 31, 130]:
    u = [1] * n
    for step in range(20):
        u = spectral['eval_AtA_times_u'](u)
        vectors.update(str([x.hex() for x in u]).encode())

django.conf.settings.configure(TEMPLATES=[{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
}])
django.setup()
template = runpy.run_path(str(root / 'bm_django_template/run_benchmark.py'))
html = hashlib.sha256()


class Capture:
    def bench_func(self, name, render, context):
        for _ in range(6):
            html.update(render(context).encode())


template['bench_django_template'](Capture(), 100)
print(json.dumps(dict(mode=mode, vectors=vectors.hexdigest(), html=html.hexdigest(),
                      stats=engine.report(mode, runtime))))
