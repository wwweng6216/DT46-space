"""Create an atomic, verified SQLite snapshot from the running Compose volume."""

import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


def snapshot(source: Path, directory: Path) -> None:
    now = datetime.now(timezone.utc)
    destination = directory / now.strftime("team_space-%Y%m%dT%H%M%S%fZ.db")
    with TemporaryDirectory(dir=directory) as tmp:
        staging = Path(tmp) / "snapshot.db"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(staging)) as copy:
                src.backup(copy, pages=256)
                copy.execute("PRAGMA journal_mode=DELETE")
                if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise RuntimeError("SQLite integrity check failed")
                if copy.execute("PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("SQLite foreign key check failed")
                for table in ("users", "directory_members", "tasks", "task_assignments"):
                    copy.execute(f"SELECT 1 FROM {table} LIMIT 1")
        staging.chmod(0o600)
        staging.replace(destination)

    print(f"Verified {destination}", flush=True)
    cutoff = (now - timedelta(days=30)).timestamp()
    for path in directory.glob("team_space-????????T????????????Z.db"):
        if path != destination and path.stat().st_mtime < cutoff:
            path.unlink()


if __name__ == "__main__":
    os.umask(0o077)
    volume = subprocess.check_output(
        ["docker", "volume", "inspect", "--format", "{{.Mountpoint}}", "dt46-space_sqlite_data"],
        text=True,
    ).strip()
    directory = Path("/var/backups/dt46-space")
    directory.mkdir(mode=0o700, exist_ok=True)
    snapshot(Path(volume) / "team_space.db", directory)
