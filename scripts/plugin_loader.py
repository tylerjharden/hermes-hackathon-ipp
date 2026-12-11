"""Load a hyphenated plugin directory as a package."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path


def load_package(root: Path, name: str):
    root = root.resolve()
    spec = importlib.util.spec_from_file_location(
        name,
        root / "__init__.py",
        submodule_search_locations=[str(root)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {root}")
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [str(root)]
    module.__package__ = name
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def install_profile_storage(home: str | Path, monkeypatch=None) -> None:
    """Harness-only stand-in for ``plugins.plugin_storage``.

    Demos and tests run outside a Hermes process. The plugin itself must not
    catch a ``plugin_data_dir`` failure and fall back to ``HERMES_HOME``.
    """
    plugins = sys.modules.get("plugins")
    if plugins is None:
        plugins = types.ModuleType("plugins")
        if monkeypatch is not None:
            monkeypatch.setitem(sys.modules, "plugins", plugins)
        else:
            sys.modules["plugins"] = plugins
    storage = types.ModuleType("plugins.plugin_storage")

    def plugin_data_dir(plugin_id: str) -> str:
        path = Path(home) / "plugin-data" / plugin_id
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    storage.plugin_data_dir = plugin_data_dir
    if monkeypatch is not None:
        monkeypatch.setitem(sys.modules, "plugins.plugin_storage", storage)
        monkeypatch.setattr(plugins, "plugin_storage", storage, raising=False)
    else:
        sys.modules["plugins.plugin_storage"] = storage
        plugins.plugin_storage = storage
