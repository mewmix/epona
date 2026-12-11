# Independent application benchmarks

`original/` contains the ten byte-for-byte files from the supplied archive. `manifest.json` records the archive and member hashes and the dependency versions available in historical rows. The archive contains the original runners and historical results. The runners generate inputs from fixed seeds, installed package datasets, or interpreter source files. The dataset files themselves were absent from the archive. Reproduction of those cases depends on the recorded package and interpreter versions.

Run the original scripts from a scratch copy. Some write generated inputs or result files alongside themselves. The original independent runner also references `/mnt/data`. Preserve the original files when collecting new measurements. Record the dependency versions, interpreter, fixture provenance, and output digests for each new run. Keep clean timings separate from instrumentation and report the existing graph-overlap positive control separately.
