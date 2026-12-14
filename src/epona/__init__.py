"""epona: Generalized transparent native acceleration runtime for CPython powered by Zig.

Programmatic API:
    import epona
    epona.install()    # Activate all three acceleration tiers transparently
    ...
    print(epona.stats())
    epona.uninstall()
"""

import builtins
import os
import sys

_EXPORTS = {
    "AccelConfig": "config",
    "Telemetry": "telemetry",
    "core": "native_loader", "hook": "native_loader",
    "CORE_AVAILABLE": "native_loader", "HOOK_AVAILABLE": "native_loader",
    "GUARD_FALLBACK": "native_loader",
    "KernelSpec": "tier1.registry", "KernelRegistry": "tier1.registry",
    "ComposedKernel": "tier1.registry",
    "BinaryField": "tier2.binary_schema", "BinaryLayout": "tier2.binary_schema",
    "CompiledSchema": "tier2.descriptors", "compile_schema": "tier2.descriptors",
    "compile_json_schema": "tier2.jsonschema_hook",
    "JsonSchemaAccelerator": "tier2.jsonschema_hook",
    "PydanticAccelerator": "tier2.pydantic_hook",
    "Tier3Pipeline": "tier3.pipeline",
    "register_builtin_kernels": "tier1.builtin_kernels",
    "ParityMismatch": "verifier", "verify_callable_parity": "verifier",
}


class _cached_property:
    """Zero-import replacement for functools.cached_property (avoids importing functools/collections)."""

    __slots__ = ("func", "attrname")

    def __init__(self, func):
        self.func = func
        self.attrname = func.__name__

    def __set_name__(self, owner, name):
        self.attrname = name

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        val = self.func(instance)
        instance.__dict__[self.attrname] = val
        return val


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(name)
    import importlib
    value = getattr(importlib.import_module("." + module, __name__), name)
    globals()[name] = value
    return value


__version__ = "0.1.0"

_ETH_HOOK_TARGETS = frozenset((
    "eth_utils.address",
    "eth_utils.crypto",
    "eth_utils",
    "rlp.codec",
    "rlp",
    "eth_abi.registry",
    "eth_abi.codec",
    "eth_abi.abi",
    "eth_abi",
    "ape_ethereum.ecosystem",
))

_APP_HOOK_TARGETS = frozenset((
    "markupsafe",
    "jinja2.runtime",
    "jinja2.filters",
    "django.utils.html",
    "django.template.base",
    "django.template.defaultfilters",
    "networkx.algorithms.centrality.betweenness",
    "networkx.algorithms.cluster",
    "networkx.algorithms.shortest_paths.weighted",
    "networkx.algorithms.link_prediction",
    "networkx",
))

_STDLIB_FAST_TARGETS = frozenset(("dataclasses", "csv", "statistics"))

_EXPECTED_DC_ATOMIC = frozenset({
    type(None),
    type(NotImplemented),
    bool,
    type(len),
    bytes,
    type((lambda: None).__code__),
    complex,
    type(...),
    float,
    type(lambda: None),
    int,
    property,
    range,
    str,
    type,
})


class _LazyModuleHookFinder:
    """Zero-dependency sys.meta_path hook for deferred module activation."""

    def __init__(self, targets, callback) -> None:
        self._targets = frozenset((targets,)) if isinstance(targets, str) else targets
        self._callback = callback
        self._active = set()

    def find_spec(self, fullname: str, path, target=None):
        if fullname not in self._targets or fullname in self._active:
            return None
        self._active.add(fullname)
        try:
            for finder in tuple(sys.meta_path):
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(fullname, path, target)
                if spec is not None:
                    if not hasattr(spec.loader, "exec_module"):
                        return spec
                    orig_loader = spec.loader
                    cb = self._callback

                    class _WrapLoader:
                        def create_module(self, s):
                            return orig_loader.create_module(s) if hasattr(orig_loader, "create_module") else None

                        def exec_module(self, module):
                            # Don't leave a loader retaining the whole runtime.
                            if spec.loader is self:
                                spec.loader = orig_loader
                            if module.__loader__ is self:
                                module.__loader__ = orig_loader
                            orig_loader.exec_module(module)
                            try:
                                cb(fullname, module)
                            except Exception:
                                # An optional accelerator must not break an import.
                                cb.__self__.uninstall()


                    spec.loader = _WrapLoader()
                    return spec
        finally:
            self._active.discard(fullname)
        return None


class _HookStatsProvider:
    __slots__ = ("_fn",)

    def __init__(self, fn):
        self._fn = fn

    def stats(self):
        return self._fn()


class AcceleratorRuntime:
    """Unified controller coordinating Tier 1, Tier 2, and Tier 3 acceleration."""

    def __init__(self, config=None) -> None:
        from epona.config import AccelConfig

        self.config = config or AccelConfig()
        self._installed = False
        self._router = None
        self._tier3_hook_installed = False
        self._dc_installed = False
        self._csv_installed = False
        self._stats_saved = None
        self._eth_loaded = False
        self._app_loaded = False

    @_cached_property
    def telemetry(self):
        from epona.telemetry import Telemetry
        return Telemetry()

    @_cached_property
    def tier1(self):
        from epona.tier1.registry import KernelRegistry
        from epona.tier1.builtin_kernels import register_builtin_kernels
        registry = KernelRegistry(telemetry=self.telemetry)
        register_builtin_kernels(registry, library_pipelines=self.config.enable_networkx_link_prediction)
        self._eth_loaded = True
        self._app_loaded = True
        if os.environ.get("EPONA_SIMD_JSON") in ("decode", "1") and not self.config.enable_decimal_json:
            from epona.native_loader import hook
            if hasattr(hook, "_json_scanner"):
                from epona.tier1.json_backend import JsonBackend
                self._json_backend = JsonBackend(registry, self.telemetry)
        if self._installed and not registry._installed:
            registry.install()
        return registry

    @_cached_property
    def tier2_pydantic(self):
        from epona.tier2.pydantic_hook import PydanticAccelerator
        return PydanticAccelerator(telemetry=self.telemetry)

    @_cached_property
    def tier2_jsonschema(self):
        from epona.tier2.jsonschema_hook import JsonSchemaAccelerator
        return JsonSchemaAccelerator(telemetry=self.telemetry)

    def _activate_jsonschema(self, module):
        self.tier2_jsonschema.install()
        return self.tier2_jsonschema._activate_module(module)

    @_cached_property
    def tier3(self):
        from epona.tier3.pipeline import Tier3Pipeline
        pipeline = Tier3Pipeline(config=self.config, telemetry=self.telemetry)
        # Explicit access may materialize the pipeline before the first trigger.
        pipeline._installed = self._tier3_hook_installed
        return pipeline

    @property
    def is_installed(self) -> bool:
        return self._installed

    def _activate_stdlib_fast(self, fullname: str, mod) -> None:
        from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, HOOK_AVAILABLE, core, hook
        from epona._stdlib import compatible, finish_csv_row
        if not compatible(fullname, mod):
            return
        if fullname == "dataclasses":
            if self._dc_installed or not (HOOK_AVAILABLE and hasattr(hook, "_install_dc_asdict")):
                return
            asdict_fn = getattr(mod, "asdict", None)
            inner_fn = getattr(mod, "_asdict_inner", None)
            field_cls = getattr(mod, "Field", None)
            field_marker = getattr(mod, "_FIELD", None)
            if (asdict_fn is None or inner_fn is None or field_cls is None or field_marker is None
                    or getattr(mod, "_ATOMIC_TYPES", None) != _EXPECTED_DC_ATOMIC):
                return
            if hook._install_dc_asdict(asdict_fn, inner_fn, field_cls, field_marker, builtins.__dict__):
                self._dc_installed = True
                self.telemetry.tier1_stat_providers.append(
                    ("dataclasses.asdict", _HookStatsProvider(hook._dc_asdict_stats))
                )
        elif fullname == "csv":
            if self._csv_installed or not (HOOK_AVAILABLE and hasattr(hook, "_install_csv_dictreader")):
                return
            dr_cls = getattr(mod, "DictReader", None)
            next_fn = getattr(dr_cls, "__next__", None) if dr_cls is not None else None
            if dr_cls is None or next_fn is None:
                return
            if hook._install_csv_dictreader(dr_cls, next_fn, builtins.__dict__, type(mod.reader(())), finish_csv_row):
                self._csv_installed = True
                self.telemetry.tier1_stat_providers.append(
                    ("csv.DictReader.__next__", _HookStatsProvider(hook._csv_dictreader_stats))
                )
        elif fullname == "statistics":
            if self._stats_saved is not None or not (CORE_AVAILABLE and hasattr(core, "try_exact_float_ss")):
                return
            orig_ss = getattr(mod, "_ss", None)
            Fraction = getattr(mod, "Fraction", None)
            if orig_ss is None or Fraction is None or getattr(orig_ss, "__epona_app_patched__", False):
                return
            try_exact_ss = core.try_exact_float_ss
            sentinel = GUARD_FALLBACK
            hits = self.telemetry.tier1_hits
            fallbacks = self.telemetry.tier1_fallbacks

            original_code = orig_ss.__code__
            ratio = mod._exact_ratio
            ratio_code = ratio.__code__
            missing = object()
            ns = vars(mod)
            dependencies = {key: ns.get(key, builtins.__dict__.get(key, missing))
                            for key in original_code.co_names}

            def _ss_fast(data, c=None):
                if (c is None and (type(data) is list or type(data) is tuple)
                        and orig_ss.__code__ is original_code
                        and ratio.__code__ is ratio_code
                        and all(ns.get(k, builtins.__dict__.get(k, missing)) is v
                                for k, v in dependencies.items())):
                    res = try_exact_ss(data)
                    if res is not sentinel:
                        num, sx, e0, n = res
                        if e0 < 0:
                            shift = -e0
                            ssd = Fraction(num, n << (shift * 2))
                            mean_f = Fraction(sx, n << shift)
                        elif e0 > 0:
                            ssd = Fraction(num << (e0 * 2), n)
                            mean_f = Fraction(sx << e0, n)
                        else:
                            ssd = Fraction(num, n)
                            mean_f = Fraction(sx, n)
                        hits["statistics._ss"] += 1
                        return (float, ssd, mean_f, n)
                fallbacks["statistics._ss"] += 1
                return orig_ss(data, c)

            _ss_fast.__name__ = orig_ss.__name__
            _ss_fast.__qualname__ = orig_ss.__qualname__
            _ss_fast.__doc__ = orig_ss.__doc__
            _ss_fast.__wrapped__ = orig_ss
            _ss_fast.__epona_app_patched__ = True
            _ss_fast.__epona_original__ = orig_ss
            self._stats_saved = (mod, orig_ss, _ss_fast)
            mod._ss = _ss_fast

    def _on_routed_module(self, fullname: str, module) -> None:
        if not self._installed:
            return
        if fullname == "jsonschema" and self.config.enable_tier2:
            self._activate_jsonschema(module)
            return
        if not self.config.enable_tier1:
            return
        if fullname in _STDLIB_FAST_TARGETS:
            self._activate_stdlib_fast(fullname, module)
            return
        if fullname in _APP_HOOK_TARGETS or fullname in _ETH_HOOK_TARGETS or fullname == "json":
            # Materialize full Tier 1 registry on first heavy target library import
            reg = self.tier1
            if not reg._installed:
                reg.install()
            reg.activate_for_module(fullname, module)

    def _install_tier3_lazy(self) -> None:
        from epona.native_loader import GUARD_FALLBACK, HOOK_AVAILABLE, hook
        if not HOOK_AVAILABLE:
            return
        cfg = self.config
        if not cfg.lazy_initialization or cfg.profile_only or cfg.admission_diagnostics or "tier3" in self.__dict__:
            self.tier3.install()
            self._tier3_hook_installed = True
            return

        rt = self

        def _lazy_compile(*args):
            code, sample, _, _, fn = args
            # Avoid loading the compiler for trivial accessors or unsupported
            # mutable captures on the default zero-argument hot path.
            if (not sample and cfg.enable_profitability_model and cfg.hot_threshold >= 16
                    and not cfg.enable_object_vm and not cfg.enable_experimental_semantics):
                try:
                    cells = fn.__closure__ if fn is not None else ()
                    if len(code.co_code) <= 16 or any(
                            type(c.cell_contents) is list or type(c.cell_contents) is dict
                            for c in cells or ()):
                        hook.reject_signature(code, sample)
                        return
                except ValueError:  # empty closure cell
                    pass
            p = rt.tier3
            return p._on_compile_trigger(*args)

        def _lazy_math(*args):
            p = rt.tier3
            return p._on_compile_trigger(*args, True)

        tlevel = 3 if cfg.measure_native_time else cfg.telemetry_level
        partial_ok = (
            cfg.enable_partial_execution
            and not cfg.enable_zig_jit
            and sys.version_info[:2] == (3, 12)
            and hasattr(hook, "_prefix_candidate")
        )
        kw = {}
        if hasattr(hook, "_set_provider"):
            kw["set_algebra"] = cfg.enable_set_algebra and sys.version_info >= (3, 12)
        if cfg.enable_guarded_objects and hasattr(hook, "_guarded_lookup_candidate"):
            kw["guarded_objects"] = True
        if cfg.enable_record_loops and hasattr(hook, "_record_loop"):
            kw["record_loops"] = True
        if cfg.enable_object_vm and hasattr(hook, "_make_object_vm"):
            kw["object_vm"] = True
        if cfg.enable_experimental_semantics:
            kw["experimental_semantics"] = True
        if partial_ok:
            kw["partial_execution"] = True

        hook.install(
            compile_callback=_lazy_compile,
            math_callback=_lazy_math,
            profile_callback=None,
            fallback_sentinel=GUARD_FALLBACK,
            hot_threshold=cfg.hot_threshold,
            loop_threshold=cfg.loop_threshold,
            profile_only=False,
            measure_time=cfg.measure_native_time,
            telemetry_level=tlevel,
            excluded_prefixes=cfg.excluded_module_prefixes,
            compiler_free=not cfg.enable_zig_jit,
            prepared_sequences=(cfg.enable_prepared_sequences and cfg.enable_ir_vm
                                and sys.version_info[:2] == (3, 12)),
            **kw,
        )
        self._tier3_hook_installed = True

    def install(self):
        if self._installed:
            return self
        global _ACTIVE_RUNTIME
        if _ACTIVE_RUNTIME is not None and _ACTIVE_RUNTIME is not self:
            raise RuntimeError("another Epona runtime is active")
        _ACTIVE_RUNTIME = self
        try:
            return self._activate()
        except BaseException:
            self._installed = True
            self.uninstall()
            raise

    def _activate(self):
        cfg = self.config
        watched = set()

        if cfg.enable_tier2:
            if cfg.enable_pydantic_override:
                self.tier2_pydantic.install()
            if "jsonschema" in sys.modules:
                self._activate_jsonschema(sys.modules["jsonschema"])
            else:
                watched.add("jsonschema")
        if cfg.enable_tier2 and cfg.enable_decimal_json:
            from epona.tier2.decimal_json import DecimalJson

            self._decimal_json = DecimalJson(detailed=cfg.telemetry_level >= 2)
            self._decimal_json.install()
        if cfg.enable_tier3:
            self._install_tier3_lazy()
        if cfg.enable_tier1:
            simd_json = os.environ.get("EPONA_SIMD_JSON") in ("decode", "1") and not cfg.enable_decimal_json
            need_full_t1 = simd_json or not cfg.lazy_initialization or "tier1" in self.__dict__
            targets = _STDLIB_FAST_TARGETS if cfg.enable_library_pipelines else ()
            for name in targets:
                mod = sys.modules.get(name)
                if mod is not None:
                    self._activate_stdlib_fast(name, mod)
                else:
                    watched.add(name)
            if not need_full_t1:
                for name in _APP_HOOK_TARGETS:
                    if name in sys.modules:
                        need_full_t1 = True
                        break
            if not need_full_t1:
                for name in _ETH_HOOK_TARGETS:
                    if name in sys.modules:
                        need_full_t1 = True
                        break
            if need_full_t1:
                self.tier1.install()
            else:
                watched.update(_APP_HOOK_TARGETS)
                watched.update(_ETH_HOOK_TARGETS)
                if simd_json:
                    watched.add("json")

        if watched:
            router = _LazyModuleHookFinder(frozenset(watched), self._on_routed_module)
            self._router = router
            sys.meta_path.insert(0, router)

        from epona.native_loader import HOOK_AVAILABLE, hook
        self._fast_kernel_base = int(hook.get_stats().get("fast_kernel_matches", 0)) if HOOK_AVAILABLE else 0
        self._installed = True
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        if self._router is not None:
            try:
                sys.meta_path.remove(self._router)
            except ValueError:
                pass
            self._router = None
        if self._stats_saved is not None:
            mod, orig_ss, fast_ss = self._stats_saved
            try:
                if getattr(mod, "_ss", None) is fast_ss:
                    mod._ss = orig_ss
            except Exception:
                pass
            self._stats_saved = None
        from epona.native_loader import HOOK_AVAILABLE, hook
        if self._dc_installed and HOOK_AVAILABLE and hasattr(hook, "_uninstall_dc_asdict"):
            try:
                hook._uninstall_dc_asdict()
            except Exception:
                pass
            self._dc_installed = False
        if self._csv_installed and HOOK_AVAILABLE and hasattr(hook, "_uninstall_csv_dictreader"):
            try:
                hook._uninstall_csv_dictreader()
            except Exception:
                pass
            self._csv_installed = False
        if "tier3" in self.__dict__:
            self.__dict__["tier3"].uninstall()
            self._tier3_hook_installed = False
        elif self._tier3_hook_installed:
            if HOOK_AVAILABLE:
                hook.uninstall()
            self._tier3_hook_installed = False
        for name in ("_decimal_json", "tier2_jsonschema", "tier2_pydantic", "tier1"):
            adapter = self.__dict__.get(name)
            if adapter is not None:
                adapter.uninstall()
        self._installed = False
        if "telemetry" in self.__dict__:
            providers = self.telemetry.tier1_stat_providers
            providers[:] = [(n, p) for n, p in providers if not isinstance(p, _HookStatsProvider)]
        global _ACTIVE_RUNTIME
        if _ACTIVE_RUNTIME is self:
            _ACTIVE_RUNTIME = None

    def stats(self) -> dict:
        from epona.native_loader import HOOK_AVAILABLE, hook
        if "tier2_pydantic" in self.__dict__:
            self.tier2_pydantic.sync_telemetry()
        if "_json_backend" in self.__dict__:
            self._json_backend.sync()
        hs = dict(hook.get_stats()) if HOOK_AVAILABLE else {}
        if self.config.enable_tier3:
            base = getattr(self, "_fast_kernel_base", 0)
            hs["fast_kernel_matches"] = max(0, int(hs.get("fast_kernel_matches", 0)) - base)
        else:
            hs["fast_kernel_matches"] = 0
        decimal_json = self.__dict__.get("_decimal_json")
        return self.telemetry.snapshot(hook_stats=hs, json_decimal=decimal_json.stats() if decimal_json else None)

    def reset_stats(self) -> None:
        from epona.native_loader import HOOK_AVAILABLE, hook
        self.telemetry.reset()
        if "_json_backend" in self.__dict__:
            self._json_backend.reset_stats()
        decimal_json = self.__dict__.get("_decimal_json")
        if decimal_json is not None:
            decimal_json.reset_stats()
        if HOOK_AVAILABLE:
            hook.reset_stats()
        self._fast_kernel_base = 0

    def analyze(self, fn, *sample_args) -> dict:
        return self.tier3.analyze_callable(fn, sample_args)

    def __enter__(self):
        return self.install()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.uninstall()


_GLOBAL_RUNTIME = None
_ACTIVE_RUNTIME = None


def install(config=None, **kwargs):
    """Install epona transparently into the active CPython interpreter."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None and _GLOBAL_RUNTIME.is_installed:
        return _GLOBAL_RUNTIME
    from epona.config import AccelConfig
    cfg = config or AccelConfig(**kwargs)
    _GLOBAL_RUNTIME = AcceleratorRuntime(cfg).install()
    return _GLOBAL_RUNTIME


def uninstall() -> None:
    """Uninstall epona and restore stock CPython execution."""
    global _GLOBAL_RUNTIME
    if _GLOBAL_RUNTIME is not None:
        _GLOBAL_RUNTIME.uninstall()


def stats() -> dict:
    """Return structured telemetry across all three acceleration tiers."""
    if _GLOBAL_RUNTIME is None:
        from epona.telemetry import Telemetry
        return Telemetry().snapshot()
    return _GLOBAL_RUNTIME.stats()


def analyze(fn, *sample_args) -> dict:
    """Analyze whether a Python function is eligible for Tier 3 specialization."""
    rt = _GLOBAL_RUNTIME or AcceleratorRuntime()
    return rt.analyze(fn, *sample_args)


def get_runtime():
    return _GLOBAL_RUNTIME


__all__ = [
    "__version__",
    "AccelConfig",
    "AcceleratorRuntime",
    "BinaryField",
    "BinaryLayout",
    "CompiledSchema",
    "ComposedKernel",
    "CORE_AVAILABLE",
    "GUARD_FALLBACK",
    "HOOK_AVAILABLE",
    "KernelRegistry",
    "KernelSpec",
    "ParityMismatch",
    "analyze",
    "compile_schema",
    "core",
    "get_runtime",
    "hook",
    "install",
    "stats",
    "uninstall",
    "verify_callable_parity",
]
