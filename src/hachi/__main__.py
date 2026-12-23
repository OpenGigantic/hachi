"""Entry point for ``python -m hachi``, which the background service uses."""

from __future__ import annotations

from hachi.cli.main import app

if __name__ == "__main__":
    app()
