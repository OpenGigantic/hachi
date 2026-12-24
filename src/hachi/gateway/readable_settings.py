"""Refuse a request about the settings while their file can't be read.

``load_effective_config`` goes on with the defaults then, and a page would show a provider and
caps that nobody chose (BB-639).
"""

from __future__ import annotations

from hachi.core.config import get_hachi_paths, load_saved_settings


def require_readable_settings() -> None:
    """Check the settings file, as a dependency of the routes that show or change it.

    Raises:
        SettingsFileError: If the file can't be parsed or holds a value that Hachi can't use.
            The gateway answers ``invalid_settings`` with the file and the reason.
    """
    load_saved_settings(get_hachi_paths())
