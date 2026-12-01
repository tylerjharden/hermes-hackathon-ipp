"""Profile data directory. Never write into the plugin install tree.

``plugin_data_dir`` raises on purpose for a deleted or renamed profile. Do not
catch that and fall back to ``HERMES_HOME``: that variable is the launch
profile, so the write would land in the wrong folder.
"""

from __future__ import annotations

from pathlib import Path


def data_dir(plugin_id: str) -> Path:
    from plugins.plugin_storage import plugin_data_dir

    path = Path(plugin_data_dir(plugin_id))
    path.mkdir(parents=True, exist_ok=True)
    return path
