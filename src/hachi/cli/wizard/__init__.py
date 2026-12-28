"""The guided setup that ``hachi quickstart``, ``hachi init``, and a first ``hachi`` run.

- On an interactive terminal, one step at a time on its own screen, with arrow-key
  menus (``termios`` on POSIX, ``msvcrt`` on Windows). Elsewhere, numbered prompts.
- The key is entered hidden, checked with the provider, and only then stored in the
  OS keyring, or in a ``0600`` ``.env`` file when there is no keyring.
- A failed check offers a retry or another provider before the first chat.
- ``settings.toml`` and ``device-permissions.og`` are written together at the end.
"""

from __future__ import annotations

from hachi.cli.wizard._guided import WizardResult, run_guided_setup, run_setup_before_start
from hachi.cli.wizard._menu import SelectOption, select_option
from hachi.cli.wizard._providers import (
    CUSTOM_ENDPOINT_KIND,
    PROVIDER_CATALOG,
    ProviderSpec,
    normalize_base_url,
)

__all__ = [
    "CUSTOM_ENDPOINT_KIND",
    "PROVIDER_CATALOG",
    "ProviderSpec",
    "SelectOption",
    "WizardResult",
    "normalize_base_url",
    "run_guided_setup",
    "run_setup_before_start",
    "select_option",
]
