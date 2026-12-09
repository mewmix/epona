"""Loader for compiled native extensions (_epona_core abi3 and optional _epona_hook)."""

from __future__ import annotations

import importlib
import os
import sys

_PKG_DIR = os.path.dirname(os.path.abspath(__file__))

core: Any = None
hook: Any = None
CORE_AVAILABLE = False
HOOK_AVAILABLE = False
GUARD_FALLBACK: Any = object()


def _load_extensions() -> None:
    global core, hook, CORE_AVAILABLE, HOOK_AVAILABLE, GUARD_FALLBACK
    try:
        core = importlib.import_module("epona._epona_core")
        CORE_AVAILABLE = True
        GUARD_FALLBACK = core.GUARD_FALLBACK
    except ImportError:
        try:
            if _PKG_DIR not in sys.path:
                sys.path.insert(0, _PKG_DIR)
            core = importlib.import_module("_epona_core")
            CORE_AVAILABLE = True
            GUARD_FALLBACK = core.GUARD_FALLBACK
        except ImportError:
            core = None
            CORE_AVAILABLE = False

    try:
        hook = importlib.import_module("epona._epona_hook")
        HOOK_AVAILABLE = True
    except ImportError:
        try:
            if _PKG_DIR not in sys.path:
                sys.path.insert(0, _PKG_DIR)
            hook = importlib.import_module("_epona_hook")
            HOOK_AVAILABLE = True
        except ImportError:
            hook = None
            HOOK_AVAILABLE = False


_load_extensions()
BUILTIN_RANGE = getattr(core, "_RANGE_TYPE", None)
