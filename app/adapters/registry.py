"""Adapter registry: provider_type -> adapter class, auto-discovered.

To add a provider: drop a module into app/adapters/ with a BaseProvider
(web search) or BaseExtractor (content extraction) subclass that has a
non-empty `type`; it is picked up automatically.
"""

import importlib
import pkgutil
from pathlib import Path

import app.adapters as adapters_pkg
from app.adapters.base import BaseExtractor, BaseProvider

_search_registry: dict[str, type[BaseProvider]] | None = None
_extract_registry: dict[str, type[BaseExtractor]] | None = None


def _discover() -> None:
    global _search_registry, _extract_registry
    search: dict[str, type[BaseProvider]] = {}
    extract: dict[str, type[BaseExtractor]] = {}
    adapters_dir = Path(adapters_pkg.__file__).resolve().parent

    for module_info in pkgutil.iter_modules([str(adapters_dir)]):
        module = importlib.import_module(f"{adapters_pkg.__name__}.{module_info.name}")
        for obj in vars(module).values():
            if (
                isinstance(obj, type)
                and obj.__module__ == module.__name__
                and getattr(obj, "type", "")
            ):
                if issubclass(obj, BaseProvider) and obj is not BaseProvider:
                    search[obj.type] = obj
                elif issubclass(obj, BaseExtractor) and obj is not BaseExtractor:
                    extract[obj.type] = obj

    _search_registry = search
    _extract_registry = extract


def get_adapter_class(provider_type: str) -> type[BaseProvider] | None:
    if _search_registry is None:
        _discover()
    assert _search_registry is not None
    return _search_registry.get(provider_type)


def get_extractor_class(provider_type: str) -> type[BaseExtractor] | None:
    if _extract_registry is None:
        _discover()
    assert _extract_registry is not None
    return _extract_registry.get(provider_type)
