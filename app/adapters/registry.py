"""Adapter registry: provider_type -> adapter class, auto-discovered.

To add a provider: drop a module into app/adapters/ with a BaseProvider
subclass that has a non-empty `type`; it is picked up automatically.
"""

import importlib
import pkgutil
from pathlib import Path

import app.adapters as adapters_pkg
from app.adapters.base import BaseProvider

_registry: dict[str, type[BaseProvider]] | None = None


def _discover() -> dict[str, type[BaseProvider]]:
    registry: dict[str, type[BaseProvider]] = {}
    adapters_dir = Path(adapters_pkg.__file__).resolve().parent

    for module_info in pkgutil.iter_modules([str(adapters_dir)]):
        module = importlib.import_module(f"{adapters_pkg.__name__}.{module_info.name}")
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and issubclass(obj, BaseProvider)
                and obj is not BaseProvider
                and obj.__module__ == module.__name__
                and obj.type
            ):
                registry[obj.type] = obj

    return registry


def get_adapter_class(provider_type: str) -> type[BaseProvider] | None:
    global _registry
    if _registry is None:
        _registry = _discover()
    return _registry.get(provider_type)
