from __future__ import annotations

import importlib
import sys
from types import ModuleType
from typing import Any, MutableMapping


def export_alias(module_name: str, target_module: str, namespace: MutableMapping[str, Any]) -> ModuleType:
    """Expose a legacy top-level module name as an alias to a blueprint module.

    The project mixes imports such as ``from common import ...`` with source files
    that now live under ``blueprints/``. This helper keeps those legacy imports
    working without copying the underlying implementation into multiple places.
    """
    module = importlib.import_module(target_module)
    sys.modules[module_name] = module
    namespace.update(module.__dict__)
    namespace.setdefault("__alias_target__", target_module)
    return module
