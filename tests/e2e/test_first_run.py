"""Clean-home first-run behavior through the real CLI process.

Ensures the first commands in an empty home stay local, show no traceback or
skill collision, and refuse to download the optional semantic memory model.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_HOME_ENV_VARS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
)

_CREDENTIAL_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "GROQ_API_KEY",
    "TOGETHER_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "TAVILY_API_KEY",
    "OLLAMA_HOST",
)


def _clean_environment(home: Path) -> dict[str, str]:
    """Return a clean Hachi environment pointed at ``home``."""
    directories = {
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_STATE_HOME": home / ".local" / "state",
        "APPDATA": home / "AppData" / "Roaming",
        "LOCALAPPDATA": home / "AppData" / "Local",
    }
    for directory in directories.values():
        directory.mkdir(parents=True, exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("HACHI_")
        and key not in _CREDENTIAL_ENV_VARS
        and key not in _HOME_ENV_VARS
    }
    env.update({key: str(value) for key, value in directories.items()})
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "HACHI_DISABLE_DOTENV_AUTOLOAD": "1",
            "HACHI_SECRET_STORE": "",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "PYTHONUTF8": "1",
        }
    )
    return env


def _run(home: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    """Run one CLI command from the clean home."""
    return subprocess.run(
        [sys.executable, "-m", "hachi.cli.main", *args],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _combined(result: subprocess.CompletedProcess[str]) -> str:
    """Return stdout and stderr together for error-message checks."""
    return result.stdout + result.stderr


def test_clean_home_first_run_stays_local_and_readable(tmp_path: Path) -> None:
    """The first commands in an empty home avoid tracebacks, collisions, and downloads."""
    home = tmp_path / "home"
    home.mkdir()
    env = _clean_environment(home)

    version = _run(home, env, "--version")
    assert version.returncode == 0, version.stderr
    assert version.stdout.startswith("hachi ")

    config = _run(home, env, "config")
    assert config.returncode == 0, config.stderr

    models = _run(home, env, "models")
    assert models.returncode == 0, models.stderr
    assert "ANTHROPIC_API_KEY" in _combined(models)
    assert "Traceback" not in _combined(models)

    doctor = _run(home, env, "doctor", "--json")
    assert doctor.returncode == 0, doctor.stderr
    health = json.loads(doctor.stdout)
    assert health["onboarding_needs_setup"] is True
    assert health["memory_backend"] == "sqlite"
    assert "collision" not in _combined(doctor).lower()
    assert "Traceback" not in _combined(doctor)

    search = _run(home, env, "memory", "search", "test", "--json")
    assert search.returncode == 0, search.stderr
    assert json.loads(search.stdout)["results"] == []
    assert "hachi memory download-model" in _combined(search)
    assert "Traceback" not in _combined(search)
    assert not list(home.rglob("model.onnx"))
