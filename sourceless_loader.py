from __future__ import annotations

import glob
import importlib.machinery
import importlib.util
import os
from types import ModuleType
from typing import Any, MutableMapping


def bootstrap_sourceless(module_name: str, wrapper_file: str, namespace: MutableMapping[str, Any]) -> ModuleType:
    module_base = os.path.splitext(os.path.basename(wrapper_file))[0]
    backup_dir = os.path.join(os.path.dirname(wrapper_file), '.pyc_backup')
    pattern = os.path.join(backup_dir, f'{module_base}.cpython-*.pyc')
    matches = sorted(glob.glob(pattern))
    if not matches:
        raise ImportError(f'Compiled module not found for {module_name!r} at {pattern!r}')
    pyc_path = matches[-1]
    loader = importlib.machinery.SourcelessFileLoader(module_name, pyc_path)
    spec = importlib.util.spec_from_loader(module_name, loader, origin=pyc_path)
    if spec is None:
        raise ImportError(f'Unable to build spec for {module_name!r}')
    module = importlib.util.module_from_spec(spec)
    module.__file__ = pyc_path
    module.__cached__ = pyc_path
    loader.exec_module(module)
    namespace.update(module.__dict__)
    namespace['__file__'] = wrapper_file
    namespace['__loader__'] = loader
    namespace['__spec__'] = spec
    namespace['__pyc_origin__'] = pyc_path
    return module
