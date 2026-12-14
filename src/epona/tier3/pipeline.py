"""End-to-end Tier 3 automatic hot-path specialization controller."""

from __future__ import annotations

import builtins
import os
import sys
import time
import types

from epona.config import AccelConfig
from epona.native_loader import GUARD_FALLBACK, HOOK_AVAILABLE, hook
from epona.telemetry import CompilationRecord, Telemetry

_PKG_ROOT_PREFIX = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep


class _cached_property:
    __slots__ = ("func", "attrname")

    def __init__(self, func):
        self.func = func
        self.attrname = func.__name__

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        val = self.func(instance)
        instance.__dict__[self.attrname] = val
        return val


def _select_precompiled(ir, *, allow_kernel, try_evolution):
    from epona.tier3.kernel_matcher import match_precompiled_kernel

    if ir.virtual_objects:
        return None
    matched = match_precompiled_kernel(ir) if allow_kernel else None
    if matched is not None or not try_evolution or not ir.has_loop:
        return matched

    from epona.tier3.scalar_evolution import reduce_evolution

    if reduce_evolution(ir) and allow_kernel:
        return match_precompiled_kernel(ir)
    return None


def _kernel_reason(name):
    family = name.rsplit(".", 1)[-1]
    if family in {"poly_range_sum", "affine_range_sum", "range_sum_0"}:
        return "Closed-form kernel with constant work in the trip count"
    if family in {"linear_recurrence2", "affine_floor_sum"}:
        return "Complete mathematical kernel avoids iteration over the input range"
    return "Complete structural kernel runs without loop lowering or runtime compilation"


def _qualified_semantic(code, args, namespace, builtin_namespace):
    """Require complete witnesses before loading the experimental recognizers."""
    if (sys.version_info[:2] != (3, 12) or code.co_freevars or code.co_kwonlyargcount
            or code.co_flags & 0x3ac or len(args) != code.co_argcount
            or type(namespace) is not dict or type(builtin_namespace) is not dict):
        return False
    names = code.co_names
    if len(args) == 2 and type(args[0]) is type(args[1]) and (
            type(args[0]) is bytes or type(args[0]) is str or type(args[0]) is bytearray):
        if names == ("sum", "zip"):
            if min(map(len, args)) < 512:
                return False
            body = "return sum(x != y for x, y in zip(a, b))"
        elif "min" in names and "list" in names and "range" in names:
            # The edit-distance lifter already requires a complete witness.
            if len(args[0]) * len(args[1]) < 8192:
                return False
            body = None
        else:
            return False
    elif (len(args) == 2 and (type(args[0]) is list or type(args[0]) is tuple)
          and type(args[1]) is int and 1 < args[1] <= len(args[0])
          and len(args[0]) >= 512 and len(names) == 3 and names[:2] == ("range", "len")
          and names[2] in ("max", "min", "sum")):
        body = f"return [{names[2]}(a[i:i+b]) for i in range(len(a)-b+1)]"
    elif (len(args) == 3 and names == ("sum",) and type(args[2]) is int
          and (type(args[0]) is list or type(args[0]) is tuple)
          and (type(args[1]) is list or type(args[1]) is tuple)
          and len(args[0]) * len(args[1]) >= 8192):
        body = "return [sum((x-p)**2 + (y-q)**2 <= r for x,y in a) for p,q in b]"
    else:
        return False
    from epona.tier3.reductions import _safe_constants, bindings_valid, verify

    if body is None:
        if any(v is not None and type(v) is not int for v in code.co_consts):
            return False
    elif not _safe_constants(code, True):
        return False
    if not bindings_valid(code, namespace, builtin_namespace):
        return False
    return body is None or verify(code, "a,b,r" if len(args) == 3 else "a,b", "    " + body)


class Tier3Pipeline:
    """Manages PEP 523 hot-path profiling, lifting, optimization, Zig codegen, and guarded dispatch."""

    def __init__(self, config: AccelConfig, telemetry: Telemetry) -> None:
        self.config = config
        self.telemetry = telemetry
        self._installed = False
        self._specialized_codes: dict[int, types.CodeType] = {}
        self._cold_compiles: int = 0
        self._admission_records = {} if config.admission_diagnostics else None
        # Separate opt-in cold JSON instrumentation, without native watcher
        # tracing or any timing in the attached execution path.
        self._json_admission_profiles = [] if os.getenv("EPONA_JSON_PROFILE") == "1" else None

    @_cached_property
    def compiler(self):
        from epona.tier3.compiler import ZigNativeCompiler
        return ZigNativeCompiler(self.config)

    def _is_excluded(self, code: types.CodeType, f_globals: Any) -> bool:
        mod_name = f_globals.get("__name__", "") if isinstance(f_globals, dict) else ""
        if any(mod_name == p or mod_name.startswith(p + ".") for p in self.config.excluded_module_prefixes):
            return True
        fn = code.co_filename or ""
        if fn.startswith(_PKG_ROOT_PREFIX) or fn.startswith("<frozen "):
            return True
        return False

    def _can_try_vm(self, ir, evolved):
        return (self.config.enable_ir_vm and (ir.has_loop or ir.is_recursive or self.config.hot_threshold < 16)
                and hasattr(hook, "attach_native_capsule")
                and (evolved or ir.virtual_objects or not self.config.enable_zig_jit or not self.compiler.available))

    def _on_profile_sample(self, code: types.CodeType, arg_types_tup: tuple[Any, ...], f_globals: Any) -> None:
        if self._is_excluded(code, f_globals):
            return
        key = f"{f_globals.get('__name__', '<unknown>') if isinstance(f_globals, dict) else '<unknown>'}.{getattr(code, 'co_qualname', code.co_name)}"
        rec = self.telemetry.profiled_functions.setdefault(
            key,
            {
                "qualname": getattr(code, "co_qualname", code.co_name),
                "module": f_globals.get("__name__", "") if isinstance(f_globals, dict) else "",
                "filename": code.co_filename,
                "lineno": code.co_firstlineno,
                "code": code,
                "globals": f_globals,
                "observed_arg_types": set(),
            },
        )
        rec["observed_arg_types"].add(tuple(getattr(t, "__name__", str(t)) for t in arg_types_tup))

    def _on_compile_trigger(
        self,
        code: types.CodeType,
        sample_args: tuple[Any, ...],
        f_globals: Any,
        f_builtins: Any,
        funcobj: Any,
        math_only: bool = False,
    ) -> None:
        if not HOOK_AVAILABLE:
            return
        if self._is_excluded(code, f_globals):
            hook.blacklist_code(code)
            return

        qual = getattr(code, "co_qualname", code.co_name)
        mod_name = f_globals.get("__name__", "") if isinstance(f_globals, dict) else ""
        full_name = f"{mod_name}.{qual}" if mod_name else qual

        # Do not import fusion-only recognizers in decode-only mode or
        # for names that the JSON region matcher would immediately decline.
        if (len(sample_args) in (1, 2)
                and code.co_names in (("json", "loads", "sum"), ("sum", "json", "loads"))
                and getattr(sys.modules.get("epona.tier1.json_backend"), "_active", None) is not None
                and self._attach_json(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (self.config.enable_set_algebra and hasattr(hook, "_set_provider")
                and sys.version_info >= (3, 12) and len(sample_args) == 2
                and (type(sample_args[0]) is list or type(sample_args[0]) is tuple) and sample_args[0]
                and (type(sample_args[0][0]) is set or type(sample_args[0][0]) is frozenset)
                and self._attach_set_region(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (len(sample_args) in (2, 3) and len(code.co_code) <= 768
                and (type(sample_args[0]) is list or type(sample_args[0]) is tuple)
                and (type(sample_args[1]) is list or type(sample_args[1]) is tuple)
                and (len(sample_args) == 2 or type(sample_args[2]) is int)
                and self._attach_convolution(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (len(sample_args) in (1, 2, 3) and len(code.co_code) <= 512
                and (all(type(a) is list or type(a) is tuple for a in sample_args)
                     or (code.co_names == ("sum",)))
                and self._attach_aggregate(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (len(sample_args) in (1, 2) and len(code.co_code) <= 256
                and all(type(a) is list or type(a) is tuple for a in sample_args)
                and (not code.co_names or set(code.co_names) <= {"append", "get", "sum", "min", "max", "zip"})
                and self._attach_scan_relational(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (code.co_names == ("sum", "range") or (math_only and code.co_names == ("range",))):
            if self._attach_range(code, sample_args, f_globals, f_builtins, full_name):
                return
        if math_only:
            if (self.config.enable_semantic_ir
                    and len(sample_args) in (1, 2, 3) and len(code.co_code) <= 768):
                self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)
            return

        if (self.config.enable_record_loops and hasattr(hook, "_record_loop") and
                len(sample_args) == 1 and (type(sample_args[0]) is list or type(sample_args[0]) is tuple) and
                128 <= len(sample_args[0]) <= 262144 and
                self._attach_record_loop(code, sample_args[0], f_globals, f_builtins, full_name)):
            return

        if (self.config.enable_guarded_objects and hasattr(hook, "_guarded_lookup_candidate")
                and hook._guarded_lookup_candidate(code)
                and self._attach_guarded_lookup(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (self._partial_enabled() and hook._prefix_candidate(code)
                and all(type(a) is float for a in sample_args)
                and self._attach_prefix(code, sample_args, f_globals, f_builtins, full_name)):
            return

        if (self.config.enable_object_vm and hasattr(hook, "_make_object_vm")
                and any(type(a) not in (int, float, bool, str, bytes, bytearray, list, tuple, set, frozenset, dict, range)
                        for a in sample_args)
                and self._attach_object_vm(code, f_globals, f_builtins, full_name, sample_args)):
            return

        from epona.tier3.bytecode_frontend import check_code_static_eligibility

        static_reject = check_code_static_eligibility(code)
        if static_reject is not None:
            if (self.config.enable_semantic_ir
                    and len(sample_args) in (1, 2, 3) and len(code.co_code) <= 768
                    and self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)):
                return
            if (self.config.enable_object_vm and hasattr(hook, "_make_object_vm")
                    and self._attach_object_vm(code, f_globals, f_builtins, full_name, sample_args)):
                return
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=(),
                    reason=f"[permanent_code] {static_reject}",
                )
            )
            hook.blacklist_code(code)
            return

        from epona.tier3.types import TypeKind, observe_value_type

        if (self.config.enable_prepared_sequences and self.config.enable_ir_vm
                and len(sample_args) == 2 and type(sample_args[0]) is types.FunctionType
                and self._attach_prepared(code, sample_args, f_globals, f_builtins, full_name)):
            return

        observed = tuple(observe_value_type(a) for a in sample_args)
        arg_type_names = tuple(t.value for t in observed)

        if any(t == TypeKind.UNKNOWN for t in observed):
            if (self.config.enable_semantic_ir
                    and len(sample_args) in (1, 2, 3) and len(code.co_code) <= 768
                    and self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)):
                return
            if (self.config.enable_object_vm and hasattr(hook, "_make_object_vm")
                    and self._attach_object_vm(code, f_globals, f_builtins, full_name, sample_args)):
                return
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    reason="[observed_type] unsupported or unstable argument types",
                )
            )
            hook.reject_signature(code, sample_args)
            return

        t0 = time.perf_counter()
        guard_types = tuple(t.py_guard_type for t in observed)
        elem_kinds = tuple(t.elem_guard_code for t in observed)
        manifest = None
        cached = None
        try_evolution = self.config.enable_scalar_evolution and self.config.enable_ir_vm
        use_manifest = self.config.enable_disk_cache and self.config.enable_zig_jit
        if use_manifest:
            manifest = self.compiler.manifest_path(code, arg_type_names, f_globals, f_builtins)
            cached = self.compiler.read_manifest(manifest)

        def attach(path, keys, uses_builtins, opts, hit, dependencies=(), reason=""):
            hook.attach_native(code, str(path), "epona_entry", f_globals, f_builtins,
                               arg_types=guard_types, watched_global_keys=keys,
                               watch_builtins=uses_builtins,
                               closure_func=funcobj if code.co_freevars else None,
                               dependencies=tuple(dependencies),
                               elem_kinds=elem_kinds)
            self._specialized_codes[id(code)] = code
            elapsed = (time.perf_counter() - t0) * 1000
            self.telemetry.tier3_cache_hits += int(hit)
            self.telemetry.tier3_cache_misses += int(not hit)
            self.telemetry.tier3_total_compile_ms += elapsed
            self.telemetry.tier3_compilations.append(CompilationRecord(
                qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
                tier="tier3-zig", arg_types=arg_type_names, compile_ms=elapsed,
                cache_hit=hit, optimizations=tuple(opts), so_path=str(path), reason=reason))

        if cached is not None:
            if "rejection" in cached:
                # The manifest records scalar lifting failures, not semantic decisions.
                if (self.config.enable_semantic_ir and not self.config.enable_experimental_semantics
                        and len(code.co_code) <= 768 and len(sample_args) in (1, 2, 3)
                        and self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)):
                    return
                self.telemetry.tier3_rejected += 1
                self.telemetry.tier3_compilations.append(CompilationRecord(
                    qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
                    tier="rejected", arg_types=arg_type_names, cache_hit=True,
                    compile_ms=(time.perf_counter() - t0) * 1000, reason=cached["rejection"]))
                hook.reject_signature(code, sample_args)
                return
            try:
                attach(manifest.parent / cached["artifact"], cached["keys"],
                       cached["builtins"], cached["optimizations"], True,
                       reason="Validated cached specialization avoids new compilation")
                return
            except (KeyError, TypeError, RuntimeError, OSError):
                pass

        from epona.tier3.lifter import LiftError, lift_code_to_ir
        try:
            ir = lift_code_to_ir(
                code,
                observed,
                f_globals=f_globals if isinstance(f_globals, dict) else {},
                f_builtins=f_builtins if isinstance(f_builtins, dict) else builtins.__dict__,
                funcobj=funcobj,
            )
            from epona.tier3.optimizer import optimize_ir
            optimize_ir(ir)
            matched = _select_precompiled(ir, allow_kernel=not code.co_freevars,
                                          try_evolution=try_evolution)
            if (not matched and not self.config.enable_zig_jit and self.config.enable_semantic_ir
                    and len(sample_args) in (1, 2, 3) and len(code.co_code) <= 768
                    and self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)):
                return
        except LiftError as err:
            if (self.config.enable_semantic_ir
                    and len(sample_args) in (1, 2, 3) and len(code.co_code) <= 768
                    and self._attach_semantic(code, sample_args, f_globals, f_builtins, funcobj, full_name)):
                return
            if (self.config.enable_object_vm and hasattr(hook, "_make_object_vm")
                    and self._attach_object_vm(code, f_globals, f_builtins, full_name, sample_args)):
                return
            if getattr(err, "stable", True) and manifest is not None:
                try:
                    self.compiler.save_rejection(manifest, str(err))
                except OSError:
                    pass
            cat = getattr(err, "category", "observed_type")
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    compile_ms=(time.perf_counter() - t0) * 1000,
                    reason=f"[{cat}] {err}",
                )
            )
            if cat == "permanent_code":
                hook.blacklist_code(code)
            else:
                hook.reject_signature(code, sample_args)
            return
        except Exception as err:
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    reason=f"[transient_lift] lift error: {err}",
                )
            )
            hook.reject_signature(code, sample_args)
            return

        watched_globals = tuple(sorted(ir.watched_globals)) if ir.watched_globals else None

        def assumptions_still_valid() -> bool:
            for kind, owner, key, expected in ir.lift_assumptions:
                if kind == "dict_val":
                    if key not in owner or owner[key] is not expected:
                        return False
                elif kind == "dict_absent":
                    if key in owner:
                        return False
                elif kind == "cell":
                    try:
                        if owner.cell_contents is not expected:
                            return False
                    except ValueError:
                        return False
                elif kind == "fn_code":
                    if getattr(owner, "__code__", None) is not expected:
                        return False
                elif kind == "fn_globals":
                    if getattr(owner, "__globals__", None) is not expected:
                        return False
            for owner, key, expected in ir.dependencies:
                if isinstance(owner, types.FunctionType):
                    if owner.__code__ is not expected:
                        return False
                elif isinstance(owner, types.CellType):
                    try:
                        if owner.cell_contents is not expected:
                            return False
                    except ValueError:
                        return False
                elif isinstance(owner, dict):
                    if key not in owner or owner[key] is not expected:
                        return False
            return True

        # Attach a complete precompiled kernel before lowering any residual IR.
        if matched is not None:
            if not assumptions_still_valid():
                return
            kname, kobj = matched
            fg = f_globals if isinstance(f_globals, dict) else {}
            fb = f_builtins if isinstance(f_builtins, dict) else builtins.__dict__
            if not callable(kobj) and hasattr(hook, "attach_native_capsule"):
                hook.attach_native_capsule(
                    code,
                    kobj,
                    fg,
                    fb,
                    arg_types=guard_types,
                    watched_global_keys=watched_globals,
                    watch_builtins=ir.uses_builtins,
                    elem_kinds=elem_kinds,
                )
            else:
                hook.attach_callable(
                    code,
                    kobj,
                    fg,
                    fb,
                    arg_types=guard_types,
                    watched_global_keys=watched_globals,
                    watch_builtins=ir.uses_builtins,
                    elem_kinds=elem_kinds,
                )
            self._specialized_codes[id(code)] = code
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.telemetry.tier3_kernel_matches += 1
            self.telemetry.tier3_total_compile_ms += elapsed_ms
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="tier3-kernel",
                    arg_types=arg_type_names,
                    compile_ms=elapsed_ms,
                    cache_hit=True,
                    optimizations=tuple(ir.optimizations_applied) + (f"kernel:{kname}",),
                    reason=_kernel_reason(kname),
                )
            )
            return

        # Fast path 1b: Compiler-free unboxed Zig Typed-IR VM inside `_epona_core.abi3.so`!
        # Used whenever Zig JIT is disabled or unavailable, delivering <0.2 ms specialization
        # with zero external compiler and full dependency/closure guard safety.
        evolved = any(opt.startswith("strength:") for opt in ir.optimizations_applied)
        if self._can_try_vm(ir, evolved):
            from epona.tier3.vm_compiler import compile_ir_to_vm_capsule

            vm_cap = compile_ir_to_vm_capsule(ir)
            if vm_cap is not None:
                if not assumptions_still_valid():
                    return
                fg = f_globals if isinstance(f_globals, dict) else {}
                fb = f_builtins if isinstance(f_builtins, dict) else builtins.__dict__
                dependencies = tuple(ir.dependencies)
                if ir.virtual_objects:
                    import weakref

                    # The normal namespace epochs and closure guards protect
                    # bindings. Keep no strong cache edges to helpers or inputs.
                    if not hasattr(hook, "_guarded_region_kernel"):
                        hook.reject_signature(code, sample_args)
                        return
                    guards = [weakref.ref(funcobj), weakref.ref(code)]
                    for owner, _, expected in dependencies:
                        if type(owner) is types.FunctionType:
                            guards.extend((weakref.ref(owner), weakref.ref(expected)))
                        elif owner is not fg and type(owner) is not types.CellType:
                            hook.reject_signature(code, sample_args)
                            return
                    skip = -1
                    if ir.record_keys:
                        from epona.tier3.profitability import record_skip_index

                        skip = record_skip_index(ir)
                    vm_cap = hook._guarded_region_kernel(
                        vm_cap, tuple(guards), ir.record_keys, skip, *ir.record_layout
                    )
                    if vm_cap is None or not assumptions_still_valid():
                        return
                    dependencies = ()
                hook.attach_native_capsule(
                    code,
                    vm_cap,
                    fg,
                    fb,
                    arg_types=guard_types,
                    watched_global_keys=watched_globals,
                    watch_builtins=ir.uses_builtins,
                    elem_kinds=elem_kinds,
                    closure_func=funcobj if code.co_freevars else None,
                    dependencies=dependencies,
                )
                self._specialized_codes[id(code)] = code
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.telemetry.tier3_total_compile_ms += elapsed_ms
                self.telemetry.tier3_compilations.append(
                    CompilationRecord(
                        qualname=full_name,
                        filename=code.co_filename,
                        lineno=code.co_firstlineno,
                        tier="tier3-vm",
                        arg_types=arg_type_names,
                        compile_ms=elapsed_ms,
                        cache_hit=True,
                        optimizations=tuple(ir.optimizations_applied) + ("ir-vm",),
                        reason=self._vm_reason(evolved),
                    )
                )
                return

        if ir.virtual_objects:
            hook.reject_signature(code, sample_args)
            return

        if evolved:
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(CompilationRecord(
                qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
                tier="rejected", arg_types=arg_type_names,
                reason="[vm_unsupported] scalar evolution requires verified VM lowering",
            ))
            hook.reject_signature(code, sample_args)
            return

        # Profitability admission gate (active for production thresholds; explicit low-threshold
        # unit tests with hot_threshold < 16 bypass the minimum-work floor so small test kernels run).
        jit_reason = "Zig JIT selected under explicit configuration"
        if self.config.enable_profitability_model and self.config.hot_threshold >= 16:
            from epona.tier3.profitability import evaluate_profitability

            cs = hook.code_stats(code)
            cc = int(cs["call_count"]) if isinstance(cs, dict) else self.config.hot_threshold
            decision = evaluate_profitability(
                ir,
                sample_args,
                path="cold",
                call_count=cc,
                hot_threshold=self.config.hot_threshold,
            )
            if not decision.admit:
                self.telemetry.tier3_rejected += 1
                self.telemetry.tier3_compilations.append(
                    CompilationRecord(
                        qualname=full_name,
                        filename=code.co_filename,
                        lineno=code.co_firstlineno,
                        tier="rejected",
                        arg_types=arg_type_names,
                        compile_ms=(time.perf_counter() - t0) * 1000.0,
                        reason=f"[unprofitable] {decision.reason}",
                    )
                )
                hook.reject_signature(code, sample_args)
                return
            jit_reason = (f"Estimated saving {decision.saving_ns:.0f} ns/call across "
                          f"{decision.expected_calls} future calls; estimated net utility "
                          f"{decision.utility_ns / 1e6:.2f} ms after specialization")

        # Enforce per-process compilation count and cumulative compile-time budgets
        if (
            self._cold_compiles >= self.config.max_compiled_per_process
            or self.telemetry.tier3_total_compile_ms >= self.config.max_compile_time_ms
        ):
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    reason="[budget_exhausted] per-process compile count or time budget reached",
                )
            )
            hook.reject_signature(code, sample_args)
            return

        # Fast path 2: Standalone Zig codegen + content-addressed native `.so` cache!
        if not self.config.enable_zig_jit or not self.compiler.available:
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    reason="[missing_compiler] Zig JIT disabled or compiler unavailable",
                )
            )
            hook.blacklist_code(code)
            return

        from epona.tier3.codegen import generate_zig_source
        try:
            zig_src = generate_zig_source(ir, enable_gil_release=self.config.enable_gil_release,
                                          gil_release_min_work=self.config.gil_release_min_work)
            cres = self.compiler.compile_source(zig_src)
            if not cres.cache_hit:
                self._cold_compiles += 1
            # Revalidate ALL lift assumptions under the GIL after subprocess compilation,
            # even when manifest_path returned None!
            if not assumptions_still_valid():
                return
            if manifest is not None and manifest != self.compiler.manifest_path(
                    code, arg_type_names, f_globals, f_builtins):
                return
            attach(cres.so_path, watched_globals, ir.uses_builtins,
                   ir.optimizations_applied, cres.cache_hit, ir.dependencies, jit_reason)
            if not ir.dependencies:
                self.compiler.save_manifest(manifest, cres, watched_globals, ir.uses_builtins,
                                            ir.optimizations_applied)
        except Exception as err:
            self.telemetry.tier3_rejected += 1
            self.telemetry.tier3_compilations.append(
                CompilationRecord(
                    qualname=full_name,
                    filename=code.co_filename,
                    lineno=code.co_firstlineno,
                    tier="rejected",
                    arg_types=arg_type_names,
                    compile_ms=(time.perf_counter() - t0) * 1000,
                    reason=f"[transient_compile] codegen/compile error: {err}",
                )
            )
            hook.reject_signature(code, sample_args)

    def _audit_compile_trigger(self, code, *args):
        from weakref import ref

        records = self.telemetry.tier3_compilations
        before = len(records)
        try:
            self._on_compile_trigger(code, *args)
        finally:
            if len(records) > before:
                saved = self._admission_records.get(id(code))
                if saved is None or saved[0]() is not code:
                    saved = (ref(code), [])
                    self._admission_records[id(code)] = saved
                saved[1].extend(records[before:])

    def admission(self, code):
        """Read native admission marks and lift/selection decisions for one code object."""
        if self._admission_records is None or not self._installed or not hasattr(hook, "admission_status"):
            raise RuntimeError("admission requires an active runtime with admission_diagnostics=True")
        from epona.tier3.admission import report

        saved = self._admission_records.get(id(code))
        decisions = saved[1] if saved is not None and saved[0]() is code else ()
        return report(hook.admission_status(code), decisions)

    def _partial_enabled(self):
        return (self.config.enable_partial_execution and self.config.enable_ir_vm
                and not self.config.enable_zig_jit and sys.version_info[:2] == (3, 12)
                and hasattr(hook, "partial_stats"))

    def _attach_prefix(self, code, args, namespace, builtins, full_name):
        from epona.tier3.partial import prepare_prefix

        start = time.perf_counter()
        plan = prepare_prefix(code, args, self.config.hot_threshold)
        if plan is None:
            return False
        capsule, offset, outputs = plan
        hook.attach_native_capsule(code, capsule, namespace, builtins, arg_types=(float,) * len(args))
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - start) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-vm", arg_types=("f64",) * len(args), compile_ms=elapsed,
            optimizations=("partial:scalar_prefix",),
            reason=f"Resume at byte {offset} with {outputs} computed locals"))
        return True

    def _attach_range(self, code, args, namespace, builtin_namespace, full_name):
        from epona.tier3.reductions import match_range, range_runner

        started = time.perf_counter()
        match = match_range(code, args, namespace, builtin_namespace)
        if match is None:
            return False
        uses_sum = "sum" in code.co_names
        runner = range_runner(match, uses_sum)
        if runner is None:
            return False
        attach = hook.attach_callable if uses_sum else hook.attach_native_capsule
        attach(code, runner, namespace, builtin_namespace, arg_types=(int,) * len(args),
               watched_global_keys=code.co_names, watch_builtins=True)
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_kernel_matches += 1
        kernel = ("core." if uses_sum else "core.direct.") + match[0]
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=("i64",) * len(args), compile_ms=elapsed,
            optimizations=(f"kernel:{kernel}",), reason=_kernel_reason(kernel),
        ))
        return True

    def _attach_json(self, code, args, namespace, builtins, full_name):
        started = time.perf_counter()
        profile = mark = None
        profiles = self._json_admission_profiles
        if profiles is not None and len(profiles) < 128:
            phases = {}
            last = time.perf_counter_ns()

            def mark(phase):
                nonlocal last
                now = time.perf_counter_ns()
                phases[phase] = phases.get(phase, 0) + now - last
                last = now

            profile = {"qualname": full_name, "phases_ns": phases, "selected": False}
            profiles.append(profile)
        from epona.tier3.json_region import match
        if mark:
            mark("imports")
        selected = match(code, args, namespace, builtins, mark=mark)
        if mark:
            mark("match_tail")
        if not selected:
            return False
        runner, strategy = selected
        hook.attach_callable(code, runner, namespace, builtins, batch_guard=-6 if len(args)==1 else -7,
                             watched_global_keys=("json","sum"), watch_builtins=True)
        self._specialized_codes[id(code)] = code
        if mark:
            mark("attach")
            profile["selected"] = True
        elapsed = (time.perf_counter()-started)*1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=tuple(type(a).__name__ for a in args), compile_ms=elapsed,
            optimizations=[f"json:{strategy}"], reason="Complete JSON reduction"))
        return True

    def _attach_convolution(self, code, args, namespace, builtin_namespace, full_name):
        names = code.co_names
        if "range" not in names and "enumerate" not in names and "MPZ" not in names:
            return False
        if not hasattr(hook, "attach_native_capsule"):
            return False
        from epona.tier3.convolution import make_convolution_capsule, match_convolution

        started = time.perf_counter()
        plan = match_convolution(code, args, namespace, builtin_namespace,
                                 normalized=self.config.enable_normalized_convolution)
        if plan is None:
            return False
        cap = make_convolution_capsule(plan)
        hook.attach_native_capsule(
            code,
            cap,
            namespace,
            builtin_namespace,
            watched_global_keys=plan.watched_globals,
            watch_builtins=bool(plan.watched_globals),
        )
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_kernel_matches += 1
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=tuple(type(a).__name__ for a in args), compile_ms=elapsed,
            cache_hit=True, optimizations=(f"convolution:{plan.family}",),
            reason="Complete exact integer convolution/correlation kernel",
        ))
        return True

    def _attach_aggregate(self, code, args, namespace, builtin_namespace, full_name):
        import opcode

        if "sum" not in code.co_names and code.co_code[::2].count(opcode.opmap["FOR_ITER"]) != 2:
            return False
        from epona.tier3.aggregation import aggregate_runner, match_aggregate

        started = time.perf_counter()
        plan = match_aggregate(code, args, namespace, builtin_namespace)
        if plan is None:
            return False
        from epona.tier3.reductions import dependencies

        watched = dependencies(code)
        hook.attach_callable(code, aggregate_runner(plan), namespace, builtin_namespace,
                             batch_guard=plan.batch_guard,
                             watched_global_keys=watched, watch_builtins=bool(watched))
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=tuple(type(a).__name__ for a in args), compile_ms=elapsed,
            optimizations=(f"aggregation:{plan.strategy}",), reason="Complete factorized integer reduction",
        ))
        return True

    def _attach_scan_relational(self, code, args, namespace, builtin_namespace, full_name):
        if not hasattr(hook, "attach_native_capsule"):
            return False
        from epona.tier3.scan_relational import make_scan_relational_capsule, match_scan_relational

        started = time.perf_counter()
        plan = match_scan_relational(code, args, namespace, builtin_namespace)
        if plan is None:
            return False
        cap = make_scan_relational_capsule(plan)
        if cap is None:
            return False
        fg = namespace if isinstance(namespace, dict) else {}
        fb = builtin_namespace if isinstance(builtin_namespace, dict) else builtins.__dict__
        watched = plan.watched_globals or None
        hook.attach_native_capsule(
            code,
            cap,
            fg,
            fb,
            arg_types=plan.guard_types,
            watched_global_keys=watched,
            watch_builtins=bool(watched),
        )
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_kernel_matches += 1
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=tuple(type(a).__name__ for a in args), compile_ms=elapsed,
            cache_hit=True, optimizations=(f"scan_rel:{plan.strategy}",),
            reason="Complete structural scan/tree/relational kernel",
        ))
        return True

    def _attach_set_region(self, code, sample_args, namespace, builtin_namespace, full_name):
        from epona.tier3.prepared_sets import match_set_region, set_region_runner

        started = time.perf_counter()
        plan = match_set_region(code, sample_args, namespace, builtin_namespace)
        if plan is None:
            return False
        watches_len = plan[1] is not None
        run = set_region_runner(plan, namespace, builtin_namespace)
        hook.attach_callable(code, run, namespace, builtin_namespace, batch_guard=-1,
                             watched_global_keys=("len",) if watches_len else (), watch_builtins=watches_len)
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=("set rows", "index pairs"), compile_ms=elapsed,
            optimizations=("set:prepared-batch",), reason="Complete prepared set-algebra region",
        ))
        return True

    def _attach_semantic(self, code, sample_args, namespace, builtin_namespace, funcobj, full_name):
        if (self._cold_compiles >= self.config.max_compiled_per_process
                or self.telemetry.tier3_total_compile_ms >= self.config.max_compile_time_ms):
            return False
        if not self.config.enable_experimental_semantics and not _qualified_semantic(
                code, sample_args, namespace, builtin_namespace):
            return False
        started = time.perf_counter()
        fg = namespace if isinstance(namespace, dict) else {}
        fb = builtin_namespace if isinstance(builtin_namespace, dict) else builtins.__dict__
        self._cold_compiles += 1
        try:
            return self._compile_semantic(code, sample_args, fg, fb, funcobj, full_name, started)
        finally:
            # Charge rejected attempts too, including cold imports.
            self.telemetry.tier3_total_compile_ms += (time.perf_counter() - started) * 1000.0

    def _compile_semantic(self, code, sample_args, fg, fb, funcobj, full_name, started):
        from epona.tier3.semantic import optimize_semantic

        result = optimize_semantic(
            code,
            sample_args,
            fg,
            fb,
            funcobj=funcobj if type(funcobj) is types.FunctionType else None,
            enable_rewrites=self.config.enable_semantic_rewrites,
            enable_incremental=self.config.enable_incremental,
        )
        if result is None:
            return False
        sem_fn, plan = result
        if self.config.enable_profitability_model and plan.expected_speedup <= 1:
            return False
        if not plan.guards.is_valid():
            return False
        watched_globals = plan.guards.watched_global_keys_for(fg) or None
        watch_builtins = bool(plan.guards.builtin_names)
        watched_types = tuple(plan.guards.watched_types) if plan.guards.watched_types else None
        arg_types = plan.guards.arg_types or None
        if plan.is_capsule and hasattr(hook, "attach_native_capsule"):
            deps = plan.guards.to_c_dependencies(fg, fb) or None
            hook.attach_native_capsule(
                code,
                plan.runner,
                fg,
                fb,
                arg_types=arg_types,
                watched_global_keys=watched_globals,
                watch_builtins=watch_builtins,
                watched_types=watched_types,
                closure_func=funcobj if code.co_freevars else None,
                dependencies=deps,
            )
        else:
            hook.attach_callable(
                code,
                plan.runner,
                fg,
                fb,
                arg_types=arg_types,
                watched_global_keys=watched_globals,
                watch_builtins=watch_builtins,
                watched_types=watched_types,
                closure_func=funcobj if code.co_freevars else None,
            )
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000.0
        self.telemetry.tier3_kernel_matches += 1
        opts = [f"semantic:{plan.strategy}"]
        opts.extend(f"inline:{fn_name}" for fn_name in plan.inlined_functions)
        opts.extend(f"rewrite:{r}" for r in plan.rewrites_applied)
        self.telemetry.tier3_compilations.append(
            CompilationRecord(
                qualname=full_name,
                filename=code.co_filename,
                lineno=code.co_firstlineno,
                tier="tier3-semantic",
                arg_types=tuple(type(a).__name__ for a in sample_args),
                compile_ms=elapsed,
                cache_hit=True,
                optimizations=tuple(opts),
                reason=plan.reason,
            )
        )
        return True

    def _attach_record_loop(self, code, rows, namespace, builtins, full_name):
        started = time.perf_counter()
        from epona.tier3.record_loop import prepare

        capsule = prepare(code, rows[0], builtins, generator_fusion=self.config.enable_generator_fusion)
        if capsule is None:
            return False
        bindings = tuple(name for name in ("len", "sum") if name in code.co_names)
        hook.attach_native_capsule(code, capsule, namespace, builtins, arg_types=(type(rows),),
                                   watched_global_keys=bindings, watch_builtins=bool(bindings))
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_kernel_matches += 1
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=("records",), compile_ms=elapsed,
            optimizations=("kernel:core.record_loop",),
            reason="Guarded record projection with ordered scalar updates"))
        return True

    def _attach_object_vm(self, code, namespace, builtin_namespace, full_name, sample_args=None):
        if (self._cold_compiles >= self.config.max_compiled_per_process
                or self.telemetry.tier3_total_compile_ms >= self.config.max_compile_time_ms):
            return False
        started = time.perf_counter()
        from epona.tier3.object_vm import compile_object_vm

        gdict = namespace if isinstance(namespace, dict) else {}
        bdict = builtin_namespace if isinstance(builtin_namespace, dict) else builtins.__dict__
        capsule = compile_object_vm(code, gdict, bdict, sample_args=sample_args)
        if capsule is None:
            return False
        hook.attach_native_capsule(code, capsule, gdict, bdict)
        self._cold_compiles += 1
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_kernel_matches += 1
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-vm", arg_types=("object",), compile_ms=elapsed,
            optimizations=("vm:object_vm",),
            reason="Guarded polymorphic object-method register VM"))
        return True

    def _attach_guarded_lookup(self, code, args, namespace, builtin_namespace, full_name):
        from epona.tier3.lifter import lift_guarded_lookup

        start = time.perf_counter()
        ir = lift_guarded_lookup(code)
        if ir is None:
            return False
        entry = ir.blocks[ir.entry_block]
        if entry.term.op == "branch":
            cache_field = entry.insts[2].args[1]
            sentinel = entry.insts[3].args[2]
            tail = ir.blocks[entry.term.targets[1]]
        else:
            cache_field = sentinel = None
            tail = entry
        direct_field = next((ins.args[1] for ins in tail.insts if ins.op == "guarded_field"), None)
        classes = tuple(ins.args[1] for ins in tail.insts if ins.op == "guard_not_instance")
        capsule = hook._guarded_lookup_kernel(args[0], cache_field, direct_field, namespace,
                                              builtin_namespace, classes, sentinel)
        if capsule is None:
            return False
        hook.attach_native_capsule(code, capsule, namespace, builtin_namespace,
                                   arg_types=(type(args[0]), None),
                                   watched_global_keys=tuple(sorted(ir.watched_globals)),
                                   watch_builtins=ir.uses_builtins)
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - start) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-kernel", arg_types=("object", "object"), compile_ms=elapsed, cache_hit=True,
            optimizations=("kernel:hook.guarded_lookup",),
            reason="Guarded instance field and subscript return the original object",
        ))
        return True

    def _attach_prepared(self, code, sample_args, namespace, builtin_namespace, full_name):
        from epona.tier3.prepared import try_prepare

        started = time.perf_counter()
        plan = try_prepare(code, sample_args, namespace, builtin_namespace,
                           scalar_evolution=self.config.enable_scalar_evolution)
        if plan is None:
            return False
        run, ir, kind = plan
        sequence = kind.tup2_seq_type
        hook.attach_callable(
            code, run, namespace, builtin_namespace,
            arg_types=(types.FunctionType, sequence.py_guard_type),
            elem_kinds=(0, sequence.elem_guard_code),
        )
        self._specialized_codes[id(code)] = code
        elapsed = (time.perf_counter() - started) * 1000
        self.telemetry.tier3_total_compile_ms += elapsed
        self.telemetry.tier3_compilations.append(CompilationRecord(
            qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
            tier="tier3-vm", arg_types=("function", sequence.value), compile_ms=elapsed,
            cache_hit=True, optimizations=tuple(ir.optimizations_applied) + ("vm:prepared-sequence",),
            reason="Prepared sequence shares unboxing across independent rows",
        ))
        return True

    @staticmethod
    def _vm_reason(evolved):
        if evolved:
            return "Residual scalar evolution lowers to the checked VM after complete-kernel matching"
        return "Verified IR runs in the VM without runtime compilation"

    def install(self) -> bool:
        if self._installed or not HOOK_AVAILABLE:
            return False
        tlevel = 3 if self.config.measure_native_time else self.config.telemetry_level
        audited = self._admission_records is not None and hasattr(hook, "admission_status")
        callback = self._audit_compile_trigger if audited else self._on_compile_trigger
        hook.install(
            compile_callback=None if self.config.profile_only else callback,
            math_callback=lambda *args: callback(*args, True),
            profile_callback=self._on_profile_sample if self.config.profile_only else None,
            fallback_sentinel=GUARD_FALLBACK,
            hot_threshold=self.config.hot_threshold,
            loop_threshold=self.config.loop_threshold,
            profile_only=self.config.profile_only,
            measure_time=self.config.measure_native_time,
            telemetry_level=tlevel,
            excluded_prefixes=self.config.excluded_module_prefixes,
            compiler_free=not self.config.enable_zig_jit,
            prepared_sequences=(self.config.enable_prepared_sequences and self.config.enable_ir_vm
                                and sys.version_info[:2] == (3, 12)),
            **({"set_algebra": self.config.enable_set_algebra and sys.version_info >= (3, 12)}
               if hasattr(hook, "_set_provider") else {}),
            **({"guarded_objects": True}
               if self.config.enable_guarded_objects and hasattr(hook, "_guarded_lookup_candidate") else {}),
            **({"record_loops": True}
               if self.config.enable_record_loops and hasattr(hook, "_record_loop") else {}),
            **({"experimental_semantics": True} if self.config.enable_experimental_semantics else {}),
            **({"object_vm": True}
               if self.config.enable_object_vm and hasattr(hook, "_make_object_vm") else {}),
            **({"partial_execution": True} if self._partial_enabled() else {}),
            **({"admission_diagnostics": True} if audited else {}),
        )
        self._installed = True
        return True

    def uninstall(self) -> None:
        if not self._installed or not HOOK_AVAILABLE:
            return
        hook.uninstall()
        for code in list(self._specialized_codes.values()):
            try:
                hook.reset_code(code)
            except Exception:
                pass
        self._specialized_codes.clear()
        if self._admission_records is not None:
            self._admission_records.clear()
        self._installed = False

    def analyze_callable(
        self,
        fn: Callable[..., Any],
        sample_args: tuple[Any, ...],
        *, inspect_vm: bool = False,
    ) -> dict[str, Any]:
        """Static + type-observed eligibility report for a Python function without executing Zig."""
        from epona.tier3.lifter import LiftError, lift_code_to_ir
        from epona.tier3.optimizer import optimize_ir
        from epona.tier3.types import TypeKind, observe_value_type

        code = getattr(fn, "__code__", None)
        if code is None:
            return {"eligible": False, "reason": "not a Python function"}
        if self.config.enable_set_algebra and hasattr(hook, "_set_provider") and sys.version_info >= (3, 12):
            from epona.tier3.prepared_sets import describe_set_region, match_set_region

            plan = match_set_region(code, sample_args, fn.__globals__, fn.__builtins__) if type(fn) is types.FunctionType else None
            if plan is not None:
                return {"eligible": True, "qualname": code.co_qualname, **describe_set_region(plan, sample_args)}
        if type(fn) is types.FunctionType and len(sample_args) in (1, 2, 3):
            from epona.tier3.aggregation import describe_aggregate, match_aggregate

            plan = match_aggregate(code, sample_args, fn.__globals__, fn.__builtins__)
            if plan is not None:
                return {"eligible": True, "qualname": code.co_qualname, **describe_aggregate(plan, sample_args)}
        if type(fn) is types.FunctionType and code.co_names == ("sum", "range"):
            from epona.tier3.reductions import match_range

            match = match_range(code, sample_args, fn.__globals__, fn.__builtins__)
            if match:
                return {"eligible": True, "qualname": code.co_qualname,
                        "dispatch_mode": f"precompiled:core.{match[0]}", "reason": _kernel_reason(match[0])}
        if (self._partial_enabled() and hook._prefix_candidate(code)
                and all(type(a) is float for a in sample_args)):
            from epona.tier3.partial import prepare_prefix

            prefix = prepare_prefix(code, sample_args, self.config.hot_threshold)
            if prefix:
                _, offset, outputs = prefix
                return {"eligible": True, "qualname": code.co_qualname, "dispatch_mode": "ir-vm-prefix",
                        "resume_byte": offset, "materialized_locals": outputs,
                        "reason": "Scalar entry block with CPython call continuation"}
        observed = tuple(observe_value_type(a) for a in sample_args)

        def _try_semantic_report() -> dict | None:
            if not (self.config.enable_semantic_ir and type(fn) is types.FunctionType and len(sample_args) in (1, 2, 3)):
                return None
            if not self.config.enable_experimental_semantics and not _qualified_semantic(
                    code, sample_args, fn.__globals__, fn.__builtins__):
                return None
            from epona.tier3.semantic import optimize_semantic

            sem_res = optimize_semantic(
                code, sample_args, fn.__globals__, fn.__builtins__,
                funcobj=fn,
                enable_rewrites=self.config.enable_semantic_rewrites,
                enable_incremental=self.config.enable_incremental,
            )
            if sem_res is None:
                return None
            sem_fn, plan = sem_res
            return {
                "eligible": True,
                "qualname": code.co_qualname,
                "dispatch_mode": f"semantic:{plan.strategy}",
                "semantic": sem_fn.describe(),
                "plan": plan.describe(),
                "reason": plan.reason,
            }

        try:
            ir = lift_code_to_ir(
                code,
                observed,
                f_globals=getattr(fn, "__globals__", {}),
                f_builtins=getattr(fn, "__builtins__", builtins.__dict__),
                funcobj=fn if type(fn) is types.FunctionType else None,
            )
            optimize_ir(ir)
            matched = _select_precompiled(ir, allow_kernel=not code.co_freevars,
                                          try_evolution=self.config.enable_scalar_evolution and self.config.enable_ir_vm)
            evolved = any(opt.startswith("strength:") for opt in ir.optimizations_applied)
            vm = {} if inspect_vm else None
            if matched:
                backend = f"precompiled:{matched[0]}"
                reason = _kernel_reason(matched[0])
            else:
                if not self.config.enable_zig_jit:
                    sem_rep = _try_semantic_report()
                    if sem_rep is not None:
                        return sem_rep
                if self._can_try_vm(ir, evolved):
                    from epona.tier3.vm_compiler import compile_ir_to_vm_capsule

                    if compile_ir_to_vm_capsule(ir, inspection=vm) is not None:
                        backend, reason = "ir-vm", self._vm_reason(evolved)
                    elif self.config.enable_zig_jit and self.compiler.available and not evolved:
                        backend, reason = "zig-jit", "VM lowering unavailable; JIT admission is checked at runtime"
                    else:
                        backend, reason = "python", "VM verifier or lowering rejected the IR"
                elif self.config.enable_zig_jit and self.compiler.available and not evolved:
                    backend, reason = "zig-jit", "Eligible for JIT admission after runtime hotness and guard checks"
                else:
                    backend, reason = "python", "No eligible native backend under this configuration"
            return {
                "eligible": True,
                "qualname": ir.qualname,
                "arg_types": [t.value for t in observed],
                "return_type": ir.return_type.value,
                "dispatch_mode": backend,
                "reason": reason,
                **({"vm": vm} if vm else {}),
                "optimizations": list(ir.optimizations_applied),
                "watched_globals": sorted(ir.watched_globals),
                "uses_builtins": ir.uses_builtins,
                "gil_free": ir.can_release_gil,
                "ir": ir.dump(),
            }
        except LiftError as err:
            sem_rep = _try_semantic_report()
            if sem_rep is not None:
                return sem_rep
            return {
                "eligible": False,
                "qualname": getattr(code, "co_qualname", code.co_name),
                "arg_types": [t.value for t in observed],
                "reason": str(err),
            }
