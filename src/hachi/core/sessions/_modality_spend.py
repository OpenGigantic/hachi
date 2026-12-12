"""Per-modality daily spend persistence helpers for SessionStore."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3


def ensure_modality_spend_table(conn: sqlite3.Connection) -> None:
    """Create the daily_spend_by_modality table if it does not exist."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_spend_by_modality (
            date            TEXT NOT NULL,
            modality        TEXT NOT NULL,
            total_cost_usd  REAL NOT NULL DEFAULT 0.0,
            updated_at      REAL NOT NULL,
            PRIMARY KEY (date, modality)
        )
        """
    )


def record_modality_cost(
    conn: sqlite3.Connection,
    date_str: str,
    modality: str,
    delta_usd: float,
) -> None:
    """Atomically add *delta_usd* to *modality* spend for *date_str*.

    Caller must hold the store write lock.
    """
    if delta_usd <= 0 or not modality:
        return
    now_ts = time.time()
    conn.execute(
        "INSERT OR IGNORE INTO daily_spend_by_modality "
        "(date, modality, total_cost_usd, updated_at) VALUES (?, ?, 0.0, ?)",
        (date_str, modality, now_ts),
    )
    conn.execute(
        "UPDATE daily_spend_by_modality "
        "SET total_cost_usd = total_cost_usd + ?, updated_at = ? "
        "WHERE date = ? AND modality = ?",
        (delta_usd, now_ts, date_str, modality),
    )
    conn.commit()


def get_daily_modality_spend(conn: sqlite3.Connection, date_str: str) -> dict[str, float]:
    """Return accumulated spend by modality in USD for *date_str*.

    Caller must hold the store lock.
    """
    rows = conn.execute(
        "SELECT modality, total_cost_usd FROM daily_spend_by_modality WHERE date = ?",
        (date_str,),
    ).fetchall()
    return {
        str(row["modality"]): float(row["total_cost_usd"] or 0.0)
        for row in rows
        if float(row["total_cost_usd"] or 0.0) > 0.0
    }


def prune_modality_spend(conn: sqlite3.Connection, cutoff: str) -> None:
    """Delete modality spend rows older than *cutoff* (caller holds lock)."""
    conn.execute("DELETE FROM daily_spend_by_modality WHERE date < ?", (cutoff,))
