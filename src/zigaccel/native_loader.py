"""Loader for compiled native extensions (_zigaccel_core abi3 and optional _zigaccel_hook)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_PKG_DIR = Path(__file__).resolve().parent

core: Any = None
hook: Any = None
CORE_AVAILABLE = False
HOOK_AVAILABLE = False
GUARD_FALLBACK: Any = object()


def _load_extensions() -> None:
    global core, hook, CORE_AVAILABLE, HOOK_AVAILABLE, GUARD_FALLBACK
    if str(_PKG_DIR) not in sys.path:
        # Ensure package-local .so extensions are importable even in editable/source layouts
        pass
    try:
        core = importlib.import_module("zigaccel._zigaccel_core")
        CORE_AVAILABLE = True
        GUARD_FALLBACK = core.GUARD_FALLBACK
    except ImportError:
        try:
            if str(_PKG_DIR) not in sys.path:
                sys.path.insert(0, str(_PKG_DIR))
            core = importlib.import_module("_zigaccel_core")
            CORE_AVAILABLE = True
            GUARD_FALLBACK = core.GUARD_FALLBACK
        except ImportError:
            core = None
            CORE_AVAILABLE = False

    try:
        hook = importlib.import_module("zigaccel._zigaccel_hook")
        HOOK_AVAILABLE = True
    except ImportError:
        try:
            if str(_PKG_DIR) not in sys.path:
                sys.path.insert(0, str(_PKG_DIR))
            hook = importlib.import_module("_zigaccel_hook")
            HOOK_AVAILABLE = True
        except ImportError:
            hook = None
            HOOK_AVAILABLE = False


_load_extensions()
