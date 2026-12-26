"""Create an atomic, verified SQLite snapshot from the running Compose volume."""

import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


def copy_files(db, source, target):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ids = []
    if "task_files" in tables:
        ids.extend(db.execute("SELECT id FROM task_files WHERE length(content)=0"))
    if "disk_id" in {col[1] for col in db.execute("PRAGMA table_info(task_entries)")}:
        ids.extend(db.execute("SELECT disk_id FROM task_entries WHERE disk_id IS NOT NULL"))
    target.mkdir(mode=0o700)
    previous = max(target.parent.parent.glob("team_space-*.db.files"), default=None)
    for (identifier,) in ids:
        name = UUID(identifier).hex
        original = source / name
        output = target / name
        size = original.stat().st_size
        if not size:
            raise RuntimeError(f"Empty attachment: {name}")
        # Files are immutable. Share copies between backups, never with the live volume.
        if previous and (previous / name).is_file() and (previous / name).stat().st_size == size:
            output.hardlink_to(previous / name)
        else:
            shutil.copyfile(original, output)
            output.chmod(0o600)
            if output.stat().st_size != size:
                raise RuntimeError(f"Incomplete attachment: {name}")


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
                files = Path(tmp) / "files"
                copy_files(copy, source.with_name(source.name + ".files"), files)
        staging.chmod(0o600)
        files.replace(destination.with_suffix(".db.files"))
        staging.replace(destination)

    print(f"Verified {destination}", flush=True)
    cutoff = (now - timedelta(days=30)).timestamp()
    for path in directory.glob("team_space-????????T????????????Z.db"):
        if path != destination and path.stat().st_mtime < cutoff:
            path.unlink()
            files = path.with_suffix(".db.files")
            if files.exists():
                shutil.rmtree(files)


if __name__ == "__main__":
    os.umask(0o077)
    volume = subprocess.check_output(
        ["docker", "volume", "inspect", "--format", "{{.Mountpoint}}", "dt46-space_sqlite_data"],
        text=True,
    ).strip()
    directory = Path("/var/backups/dt46-space")
    directory.mkdir(mode=0o700, exist_ok=True)
    snapshot(Path(volume) / "team_space.db", directory)
