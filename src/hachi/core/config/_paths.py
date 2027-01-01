from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from platformdirs import PlatformDirs

APP_NAME = "hachi"


@dataclass(slots=True)
class HachiPaths:
    """Hachi's folders, and the files and folders inside them.

    Attributes:
        config_dir: Settings, permissions, and credentials.
        data_dir: What Hachi keeps for you, such as the memory files and skills.
        cache_dir: What Hachi can download or build again, such as embedding models.
        state_dir: Databases and state, such as sessions and indexes.
    """

    config_dir: Path
    data_dir: Path
    cache_dir: Path
    state_dir: Path

    @property
    def global_config_toml(self) -> Path:
        return self.config_dir / "settings.toml"

    @property
    def permissions_file(self) -> Path:
        return self.config_dir / "device-permissions.og"

    @property
    def trusted_folders_file(self) -> Path:
        """The projects whose ``.env`` file Hachi may use."""
        return self.config_dir / "trusted-folders.json"

    @property
    def onboarding_state_file(self) -> Path:
        return self.state_dir / "onboarding_state.json"

    @property
    def skills_dir(self) -> Path:
        return self.data_dir / "skills"

    @property
    def brain_file(self) -> Path:
        return self.config_dir / "brain.og"

    @property
    def sessions_db(self) -> Path:
        return self.state_dir / "sessions.db"

    @property
    def tui_state_db(self) -> Path:
        return self.state_dir / "tui_state.db"

    @property
    def channels_db(self) -> Path:
        """The ids of the chat messages that Hachi accepted."""
        return self.state_dir / "channels.db"

    @property
    def schedules_file(self) -> Path:
        return self.state_dir / "schedules.json"

    @property
    def tool_servers_dir(self) -> Path:
        """Where local tool servers start, unless their settings name another folder."""
        return self.state_dir / "tool-servers"

    @property
    def checkpoints_dir(self) -> Path:
        return self.state_dir / "checkpoints"

    @property
    def secrets_fallback_file(self) -> Path:
        return self.state_dir / "secrets.enc"

    @property
    def secrets_metadata_file(self) -> Path:
        return self.state_dir / "secrets_metadata.json"

    @property
    def skill_usage_json(self) -> Path:
        return self.state_dir / "skill_usage.json"

    @property
    def user_roles_dir(self) -> Path:
        return self.data_dir / "skills" / "roles"

    @property
    def memory_dir(self) -> Path:
        """Root of the OG memory graph (profile.og, agent.og, projects/, people/, journal/)."""
        return self.data_dir / "memory"

    @property
    def memory_index_db(self) -> Path:
        """SQLite FTS5 index for the OG memory graph."""
        return self.state_dir / "memory_index.db"

    @property
    def memory_records_db(self) -> Path:
        """SQLite records kept outside the memory files, such as the blocked writes."""
        return self.state_dir / "memory_records.db"

    @property
    def blobs_dir(self) -> Path:
        """Root directory for raw file blobs used by file attachments."""
        return self.data_dir / "blobs"

    @property
    def files_db(self) -> Path:
        """SQLite database for file attachment metadata."""
        return self.state_dir / "files.db"

    @property
    def jobs_db(self) -> Path:
        """SQLite database for the durable background job queue."""
        return self.state_dir / "jobs.db"

    @property
    def runs_db(self) -> Path:
        """SQLite database for durable run state."""
        return self.data_dir / "runs.db"

    def legacy_jobs_db_candidates(self) -> tuple[Path, ...]:
        """Return pre-unification ``jobs.db`` locations that differ from ``jobs_db``.

        Before ``jobs.db`` moved onto ``HachiPaths.jobs_db``, ``SQLiteJobQueue``
        and ``damaged_databases`` resolved it via
        ``PlatformDirs("hachi", "opengigantic").user_state_dir`` (which adds an
        ``opengigantic`` folder on Windows). The global ``PlatformDirs``
        candidates are included only when ``state_dir`` matches the real OS
        default, so tests using temporary directories never touch the host
        user's files.
        """
        candidates: list[Path] = []
        default_state = Path(
            PlatformDirs(appname=APP_NAME, appauthor=False, ensure_exists=False).user_state_path
        )
        if self.state_dir == default_state:
            legacy_dirs = PlatformDirs(
                appname=APP_NAME,
                appauthor="opengigantic",
                ensure_exists=False,
            )
            for folder in (legacy_dirs.user_state_path, legacy_dirs.user_data_path):
                candidate = Path(folder) / "jobs.db"
                if candidate != self.jobs_db and candidate not in candidates:
                    candidates.append(candidate)

        data_candidate = self.data_dir / "jobs.db"
        if data_candidate != self.jobs_db and data_candidate not in candidates:
            candidates.append(data_candidate)
        return tuple(candidates)

    def journal_shard_path(self, device_id: str | None = None) -> Path:
        """Per-device journal file path for conflict-free git sync.

        Uses socket.gethostname() as the default device identifier.

        Args:
            device_id: Optional explicit device identifier. Defaults to the
                system hostname. Any characters outside ``[a-zA-Z0-9_-]`` are
                replaced with ``-`` and the result is capped at 32 characters
                so the filename is safe on all filesystems.

        Returns:
            A :class:`~pathlib.Path` inside ``memory_dir`` of the form
            ``journal-<safe-device-id>.og``.
        """
        import socket

        _device = device_id or socket.gethostname()
        safe = re.sub(r"[^a-zA-Z0-9_-]", "-", _device)[:32]
        return self.memory_dir / f"journal-{safe}.og"


def get_hachi_paths() -> HachiPaths:
    """Return Hachi's folders in the OS's standard places for the current user."""
    dirs = PlatformDirs(appname=APP_NAME, appauthor=False, ensure_exists=False)
    return HachiPaths(
        config_dir=Path(dirs.user_config_path),
        data_dir=Path(dirs.user_data_path),
        cache_dir=Path(dirs.user_cache_path),
        state_dir=Path(dirs.user_state_path),
    )


def ensure_directories(paths: HachiPaths) -> None:
    """Create Hachi's folders and the skills folder, if they don't exist."""
    for directory in (
        paths.config_dir,
        paths.data_dir,
        paths.cache_dir,
        paths.state_dir,
        paths.skills_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def outside_start_folder(program: str | None) -> str | None:
    """Return the path of a program that ``shutil.which`` found, unless the start folder has it.

    An empty or relative entry of PATH means the folder that Hachi was started in, and Windows
    looks there first. That folder can be a project that somebody else wrote (BB-1082).

    Args:
        program: What ``shutil.which`` returned. Only a full path is outside for certain.
    """
    return program if program is not None and Path(program).is_absolute() else None
