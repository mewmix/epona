"""Generalized Tier 1 native kernel substitution registry, import hooks, and composition."""

from __future__ import annotations

import functools
import importlib
import importlib.machinery
import sys

from epona.native_loader import GUARD_FALLBACK
from epona.telemetry import Telemetry


class KernelSpec:
    """Describes a guarded native kernel replacement for a Python callable."""

    __slots__ = (
        "name",
        "module_name",
        "attr_path",
        "native_fn",
        "package_name",
        "version_spec",
        "py_version_spec",
        "guard_fn",
        "arity",
        "input_kind",
        "output_kind",
        "tags",
    )

    def __init__(
        self,
        name: str,
        module_name: str,
        attr_path: str,
        native_fn: Callable[..., Any],
        package_name: str | None = None,
        version_spec: str | None = None,
        py_version_spec: str | None = None,
        guard_fn: Callable[..., bool] | None = None,
        arity: int | None = None,
        input_kind: str = "any",
        output_kind: str = "any",
        tags: tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.module_name = module_name
        self.attr_path = attr_path
        self.native_fn = native_fn
        self.package_name = package_name
        self.version_spec = version_spec
        self.py_version_spec = py_version_spec
        self.guard_fn = guard_fn
        self.arity = arity
        self.input_kind = input_kind
        self.output_kind = output_kind
        self.tags = tags


class _PatchedTarget:
    __slots__ = ("spec", "owner", "attr", "original", "wrapper")

    def __init__(self, spec: KernelSpec, owner: Any, attr: str, original: Any, wrapper: Any) -> None:
        self.spec = spec
        self.owner = owner
        self.attr = attr
        self.original = original
        self.wrapper = wrapper


class ComposedKernel:
    """Composes adjacent native kernels into a single fused native call when registered."""

    def __init__(
        self,
        name: str,
        stages: tuple[KernelSpec, ...],
        fused_fn: Callable[..., Any],
        fallback_fn: Callable[..., Any],
        telemetry: Telemetry | None = None,
    ) -> None:
        self.name = name
        self.stages = stages
        self._fused = fused_fn
        self._fallback = fallback_fn
        self._telemetry = telemetry

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if not kwargs:
            res = self._fused(*args)
            if res is not GUARD_FALLBACK:
                if self._telemetry is not None:
                    self._telemetry.tier1_hits[f"composed:{self.name}"] += 1
                return res
        if self._telemetry is not None:
            self._telemetry.tier1_fallbacks[f"composed:{self.name}"] += 1
        return self._fallback(*args, **kwargs)


class _ImportInterceptor:
    """Post-import hook that automatically activates Tier 1 kernels when target modules load."""

    def __init__(self, registry: KernelRegistry) -> None:
        self._registry = registry
        self._in_progress: set[str] = set()

    def find_spec(
        self,
        fullname: str,
        path: Any,
        target: Any = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname in self._in_progress or not self._registry.has_pending_module(fullname):
            return None
        self._in_progress.add(fullname)
        try:
            for finder in sys.meta_path:
                if finder is self:
                    continue
                if hasattr(finder, "find_spec"):
                    spec = finder.find_spec(fullname, path, target)
                    if spec is not None and spec.loader is not None:
                        spec.loader = _WrappingLoader(spec.loader, self._registry, fullname)
                        return spec
            return None
        finally:
            self._in_progress.discard(fullname)


class _WrappingLoader:
    def __init__(self, inner: Any, registry: KernelRegistry, fullname: str) -> None:
        self._inner = inner
        self._registry = registry
        self._fullname = fullname

    def create_module(self, spec: Any) -> Any:
        if hasattr(self._inner, "create_module"):
            return self._inner.create_module(spec)
        return None

    def exec_module(self, module: Any) -> None:
        if module.__spec__.loader is self:
            module.__spec__.loader = self._inner
        if module.__loader__ is self:
            module.__loader__ = self._inner
        self._inner.exec_module(module)
        if self._registry._installed:
            self._registry.activate_for_module(self._fullname, module)


def _check_version_compatible(spec: KernelSpec) -> bool:
    if not spec.py_version_spec and not (spec.package_name and spec.version_spec):
        return True
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    if spec.py_version_spec:
        py_ver = Version(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
        if py_ver not in SpecifierSet(spec.py_version_spec):
            return False
    if spec.package_name and spec.version_spec:
        from importlib import metadata
        try:
            installed = Version(metadata.version(spec.package_name))
        except metadata.PackageNotFoundError:
            return False
        if installed not in SpecifierSet(spec.version_spec):
            return False
    return True


def _resolve_owner_attr(module: Any, attr_path: str) -> tuple[Any, str] | None:
    parts = attr_path.split(".")
    owner = module
    for part in parts[:-1]:
        owner = getattr(owner, part, None)
        if owner is None:
            return None
    if not hasattr(owner, parts[-1]):
        return None
    return owner, parts[-1]


class KernelRegistry:
    """Generalized Tier 1 registry supporting discovery, version guards, import hooks, and composition."""

    def __init__(self, telemetry: Telemetry | None = None) -> None:
        self._telemetry = telemetry or Telemetry()
        self._specs: dict[str, KernelSpec] = {}
        self._by_module: dict[str, list[KernelSpec]] = {}
        self._module_callbacks: dict[str, list[Callable[[Any], Any]]] = {}
        self._uninstall_callbacks: list[Callable[[], None]] = []
        self._by_original: dict[int, KernelSpec] = {}
        self._patched: dict[str, _PatchedTarget] = {}
        self._compositions: dict[tuple[str, ...], Callable[..., Any]] = {}
        self._meta_finder: _ImportInterceptor | None = None
        self._installed = False

    def register_module_hook(self, module_name: str, callback: Callable[[Any], Any]) -> None:
        callbacks = self._module_callbacks.setdefault(module_name, [])
        if callback not in callbacks:
            callbacks.append(callback)
        if self._installed and module_name in sys.modules:
            callback(sys.modules[module_name])

    def register_uninstall_hook(self, callback: Callable[[], None]) -> None:
        if callback not in self._uninstall_callbacks:
            self._uninstall_callbacks.append(callback)

    def register(self, spec: KernelSpec) -> None:
        self._specs[spec.name] = spec
        self._by_module.setdefault(spec.module_name, [])
        if spec not in self._by_module[spec.module_name]:
            self._by_module[spec.module_name].append(spec)
        if self._installed and spec.module_name in sys.modules:
            self.activate_for_module(spec.module_name, sys.modules[spec.module_name])

    def register_composition(
        self,
        stage_names: tuple[str, ...],
        fused_fn: Callable[..., Any],
    ) -> None:
        self._compositions[stage_names] = fused_fn

    def compose(self, *stage_names: str, fallback_fn: Callable[..., Any]) -> ComposedKernel | None:
        fused = self._compositions.get(stage_names)
        if fused is None:
            return None
        stages = tuple(self._specs[n] for n in stage_names if n in self._specs)
        return ComposedKernel(
            name="+".join(stage_names),
            stages=stages,
            fused_fn=fused,
            fallback_fn=fallback_fn,
            telemetry=self._telemetry,
        )

    def has_pending_module(self, fullname: str) -> bool:
        return fullname in self._by_module or fullname in self._module_callbacks

    def identify_callable(self, fn: Any) -> KernelSpec | None:
        return self._by_original.get(id(fn))

    def list_specs(self) -> list[KernelSpec]:
        return list(self._specs.values())

    def active_kernels(self) -> list[str]:
        return list(self._patched.keys())

    def _make_wrapper(self, spec: KernelSpec, original: Any) -> Callable[..., Any]:
        native_fn = spec.native_fn
        guard_fn = spec.guard_fn
        arity = spec.arity
        telemetry = self._telemetry
        kname = spec.name

        @functools.wraps(original)
        def _guarded(*args: Any, **kwargs: Any) -> Any:
            if not kwargs and (arity is None or len(args) == arity):
                if guard_fn is None or guard_fn(*args):
                    res = native_fn(*args)
                    if res is not GUARD_FALLBACK:
                        telemetry.tier1_hits[kname] += 1
                        return res
            telemetry.tier1_fallbacks[kname] += 1
            return original(*args, **kwargs)

        setattr(_guarded, "__epona_original__", original)
        setattr(_guarded, "__epona_kernel__", kname)
        return _guarded

    def activate_for_module(self, module_name: str, module: Any) -> int:
        activated = 0
        for cb in self._module_callbacks.get(module_name, ()):
            cb(module)
        for spec in self._by_module.get(module_name, ()):
            if spec.name in self._patched:
                continue
            if not _check_version_compatible(spec):
                continue
            resolved = _resolve_owner_attr(module, spec.attr_path)
            if resolved is None:
                continue
            owner, attr = resolved
            original = getattr(owner, attr)
            if getattr(original, "__epona_kernel__", None) == spec.name:
                continue
            wrapper = self._make_wrapper(spec, original)
            try:
                setattr(owner, attr, wrapper)
            except (AttributeError, TypeError):
                continue
            self._patched[spec.name] = _PatchedTarget(
                spec=spec, owner=owner, attr=attr, original=original, wrapper=wrapper
            )
            self._by_original[id(original)] = spec
            activated += 1
        return activated

    def install(self) -> int:
        if self._installed:
            return len(self._patched)
        self._installed = True
        count = 0
        seen_mods: set[str] = set()
        for mod_name in (*self._by_module.keys(), *self._module_callbacks.keys()):
            if mod_name in seen_mods:
                continue
            seen_mods.add(mod_name)
            mod = sys.modules.get(mod_name)
            if mod is not None:
                count += self.activate_for_module(mod_name, mod)
        if self._meta_finder is None:
            self._meta_finder = _ImportInterceptor(self)
            sys.meta_path.insert(0, self._meta_finder)
        return count

    def uninstall(self) -> None:
        if self._meta_finder is not None:
            try:
                sys.meta_path.remove(self._meta_finder)
            except ValueError:
                pass
            self._meta_finder = None
        for cb in list(self._uninstall_callbacks):
            try:
                cb()
            except Exception:
                pass
        for target in list(self._patched.values()):
            try:
                if getattr(target.owner, target.attr, None) is target.wrapper:
                    setattr(target.owner, target.attr, target.original)
            except (AttributeError, TypeError):
                pass
        self._patched.clear()
        self._by_original.clear()
        self._installed = False
