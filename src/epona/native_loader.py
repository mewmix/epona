"""Loader for compiled native extensions (_epona_core abi3 and optional _epona_hook)."""

import sys

core = None
hook = None
CORE_AVAILABLE = False
HOOK_AVAILABLE = False
GUARD_FALLBACK = object()


def _load_extensions() -> None:
    global core, hook, CORE_AVAILABLE, HOOK_AVAILABLE, GUARD_FALLBACK
    try:
        from epona import _epona_core as _core
        core = _core
        CORE_AVAILABLE = True
        GUARD_FALLBACK = core.GUARD_FALLBACK
    except ImportError:
        try:
            import importlib
            import os
            pkg_dir = os.path.dirname(os.path.abspath(__file__))
            if pkg_dir not in sys.path:
                sys.path.insert(0, pkg_dir)
            core = importlib.import_module("_epona_core")
            CORE_AVAILABLE = True
            GUARD_FALLBACK = core.GUARD_FALLBACK
        except ImportError:
            core = None
            CORE_AVAILABLE = False

    try:
        from epona import _epona_hook as _hook
        hook = _hook
        HOOK_AVAILABLE = True
    except ImportError:
        try:
            import importlib
            import os
            pkg_dir = os.path.dirname(os.path.abspath(__file__))
            if pkg_dir not in sys.path:
                sys.path.insert(0, pkg_dir)
            hook = importlib.import_module("_epona_hook")
            HOOK_AVAILABLE = True
        except ImportError:
            hook = None
            HOOK_AVAILABLE = False


_load_extensions()
BUILTIN_RANGE = getattr(core, "_RANGE_TYPE", None)
