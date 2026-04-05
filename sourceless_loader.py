from __future__ import annotations

import glob
import importlib.machinery
import importlib.util
import os
from types import ModuleType
from typing import Any, MutableMapping


def _candidate_patterns(wrapper_file: str) -> list[str]:
    module_base = os.path.splitext(os.path.basename(wrapper_file))[0]
    root_dir = os.path.dirname(wrapper_file)
    return [
        os.path.join(root_dir, '.pyc_backup', f'{module_base}.cpython-*.pyc'),
        os.path.join(root_dir, '__pycache__', f'{module_base}.cpython-*.pyc'),
    ]


def bootstrap_sourceless(module_name: str, wrapper_file: str, namespace: MutableMapping[str, Any]) -> ModuleType:
    matches: list[str] = []
    for pattern in _candidate_patterns(wrapper_file):
        matches.extend(sorted(glob.glob(pattern)))
    if not matches:
        raise ImportError(
            f'Compiled module not found for {module_name!r}; searched patterns: {_candidate_patterns(wrapper_file)!r}'
        )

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
    namespace['__cached__'] = pyc_path
    namespace['__loader__'] = loader
    namespace['__spec__'] = spec
    namespace['__pyc_origin__'] = pyc_path
    return module
