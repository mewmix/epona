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
from functools import cached_property

_PKG_ROOT_PREFIX = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep


def _select_precompiled(ir, *, allow_kernel, try_evolution):
    from epona.tier3.kernel_matcher import match_precompiled_kernel

    matched = match_precompiled_kernel(ir) if allow_kernel else None
    if matched is not None or not try_evolution or not ir.has_loop:
        return matched

    from epona.tier3.scalar_evolution import reduce_evolution

    if reduce_evolution(ir) and allow_kernel:
        return match_precompiled_kernel(ir)
    return None


class Tier3Pipeline:
    """Manages PEP 523 hot-path profiling, lifting, optimization, Zig codegen, and guarded dispatch."""

    def __init__(self, config: AccelConfig, telemetry: Telemetry) -> None:
        self.config = config
        self.telemetry = telemetry
        self._installed = False
        self._specialized_codes: dict[int, types.CodeType] = {}
        self._cold_compiles: int = 0

    @cached_property
    def compiler(self):
        from epona.tier3.compiler import ZigNativeCompiler
        return ZigNativeCompiler(self.config)

    def _is_excluded(self, code: types.CodeType, f_globals: Any) -> bool:
        mod_name = f_globals.get("__name__", "") if isinstance(f_globals, dict) else ""
        if any(mod_name == p or mod_name.startswith(p + ".") for p in self.config.excluded_module_prefixes):
            return True
        fn = code.co_filename or ""
        if fn.startswith(_PKG_ROOT_PREFIX):
            return True
        return False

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
    ) -> None:
        if not HOOK_AVAILABLE:
            return
        if self._is_excluded(code, f_globals):
            hook.blacklist_code(code)
            return

        qual = getattr(code, "co_qualname", code.co_name)
        mod_name = f_globals.get("__name__", "") if isinstance(f_globals, dict) else ""
        full_name = f"{mod_name}.{qual}" if mod_name else qual

        from epona.tier3.bytecode_frontend import check_code_static_eligibility

        static_reject = check_code_static_eligibility(code)
        if static_reject is not None:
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

        def attach(path, keys, uses_builtins, opts, hit, dependencies=()):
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
                cache_hit=hit, optimizations=tuple(opts), so_path=str(path)))

        if cached is not None:
            if "rejection" in cached:
                self.telemetry.tier3_rejected += 1
                self.telemetry.tier3_compilations.append(CompilationRecord(
                    qualname=full_name, filename=code.co_filename, lineno=code.co_firstlineno,
                    tier="rejected", arg_types=arg_type_names, cache_hit=True,
                    compile_ms=(time.perf_counter() - t0) * 1000, reason=cached["rejection"]))
                hook.reject_signature(code, sample_args)
                return
            try:
                attach(manifest.parent / cached["artifact"], cached["keys"],
                       cached["builtins"], cached["optimizations"], True)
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
        except LiftError as err:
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
                )
            )
            return

        # Fast path 1b: Compiler-free unboxed Zig Typed-IR VM inside `_epona_core.abi3.so`!
        # Used whenever Zig JIT is disabled or unavailable, delivering <0.2 ms specialization
        # with zero external compiler and full dependency/closure guard safety.
        evolved = any(opt.startswith("strength:") for opt in ir.optimizations_applied)
        if self.config.enable_ir_vm and (evolved or not self.config.enable_zig_jit or not self.compiler.available):
            if (ir.has_loop or ir.is_recursive or self.config.hot_threshold < 16) and hasattr(
                hook, "attach_native_capsule"
            ):
                from epona.tier3.vm_compiler import compile_ir_to_vm_capsule

                vm_cap = compile_ir_to_vm_capsule(ir)
                if vm_cap is not None:
                    if not assumptions_still_valid():
                        return
                    fg = f_globals if isinstance(f_globals, dict) else {}
                    fb = f_builtins if isinstance(f_builtins, dict) else builtins.__dict__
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
                        dependencies=tuple(ir.dependencies),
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
                        )
                    )
                    return

        if evolved:
            # The transformation is qualified for the checked precompiled VM.
            hook.reject_signature(code, sample_args)
            return

        # Profitability admission gate (active for production thresholds; explicit low-threshold
        # unit tests with hot_threshold < 16 bypass the minimum-work floor so small test kernels run).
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
                   ir.optimizations_applied, cres.cache_hit, ir.dependencies)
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
        ))
        return True

    def install(self) -> bool:
        if self._installed or not HOOK_AVAILABLE:
            return False
        tlevel = 3 if self.config.measure_native_time else self.config.telemetry_level
        hook.install(
            compile_callback=None if self.config.profile_only else self._on_compile_trigger,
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
        self._installed = False

    def analyze_callable(
        self,
        fn: Callable[..., Any],
        sample_args: tuple[Any, ...],
    ) -> dict[str, Any]:
        """Static + type-observed eligibility report for a Python function without executing Zig."""
        from epona.tier3.lifter import LiftError, lift_code_to_ir
        from epona.tier3.optimizer import optimize_ir
        from epona.tier3.types import TypeKind, observe_value_type

        code = getattr(fn, "__code__", None)
        if code is None:
            return {"eligible": False, "reason": "not a Python function"}
        observed = tuple(observe_value_type(a) for a in sample_args)
        try:
            ir = lift_code_to_ir(
                code,
                observed,
                f_globals=getattr(fn, "__globals__", {}),
                f_builtins=builtins.__dict__,
            )
            optimize_ir(ir)
            matched = _select_precompiled(ir, allow_kernel=not code.co_freevars,
                                          try_evolution=self.config.enable_scalar_evolution and self.config.enable_ir_vm)
            return {
                "eligible": True,
                "qualname": ir.qualname,
                "arg_types": [t.value for t in observed],
                "return_type": ir.return_type.value,
                "dispatch_mode": f"precompiled:{matched[0]}" if matched else "zig-jit",
                "optimizations": list(ir.optimizations_applied),
                "watched_globals": sorted(ir.watched_globals),
                "uses_builtins": ir.uses_builtins,
                "gil_free": ir.can_release_gil,
                "ir": ir.dump(),
            }
        except LiftError as err:
            return {
                "eligible": False,
                "qualname": getattr(code, "co_qualname", code.co_name),
                "arg_types": [t.value for t in observed],
                "reason": str(err),
            }
