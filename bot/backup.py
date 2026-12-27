"""Daily copies of the database, in case it gets damaged or a change goes
wrong. The running bot makes them (`daily`, started in bot/__main__.py), so
there's nothing to install; `python -m bot.backup` makes one right away, to
run before a risky update.

They go in `backups/` next to the database, one compressed file per day
(`bot-2026-12-27.db.gz`), the last KEEP kept. To restore one: stop the bot,
then `gunzip -c backups/bot-….db.gz > bot.db`.

They're on the same SD card as the database: scripts/copy_backups.sh brings
them to another computer.
"""
import asyncio
import gzip
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from sqlalchemy.engine import make_url

from .config import DATABASE_URL

KEEP = 7
CHECK_SECONDS = 3600
log = logging.getLogger("bot.backup")


def database_file() -> Path | None:
    """The database's file, None if it isn't one (tests in memory)."""
    name = make_url(DATABASE_URL).database
    return Path(name) if name and name != ":memory:" else None


def backup_path(database: Path, day: date) -> Path:
    return database.parent / "backups" / f"{database.stem}-{day.isoformat()}.db.gz"


def _prune(database: Path) -> None:
    # Only files named like ours: anything else put in the folder is left alone.
    ours = re.compile(re.escape(database.stem) + r"-\d{4}-\d{2}-\d{2}\.db\.gz")
    folder = database.parent / "backups"
    copies = sorted(p for p in folder.iterdir() if ours.fullmatch(p.name))
    for old in copies[:-KEEP]:
        old.unlink()


def make_backup(database: Path, day: date) -> Path:
    """Copy, check and compress the database into `day`'s backup, replacing it
    if there is one. Blocking: run it in a thread from the bot. It only shows
    up under its final name once complete, and older ones are only deleted
    after that."""
    target = backup_path(database, day)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    plain = target.with_suffix(".tmp")
    packed = target.with_suffix(".gz.tmp")
    try:
        plain.unlink(missing_ok=True)
        # SQLite's own backup: consistent even while the bot writes. mode=ro
        # so that a wrong path fails instead of creating an empty database.
        uri = f"{database.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(plain)) as copy:
            copy.execute("PRAGMA synchronous=OFF")  # the bot's writes wait meanwhile: be quick
            source.backup(copy)
            result = copy.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(f"damaged copy: {result}")
        with open(plain, "rb") as source_file, open(packed, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6) as zipped:
                shutil.copyfileobj(source_file, zipped)
            raw.flush()
            os.fsync(raw.fileno())
        packed.replace(target)
    finally:
        plain.unlink(missing_ok=True)
        packed.unlink(missing_ok=True)
    _prune(database)
    return target


async def backup_if_due() -> None:
    """Make today's backup unless it exists. Never raises: a full disk mustn't
    stop the bot."""
    database = database_file()
    try:
        if database is None or not database.exists() or backup_path(database, date.today()).exists():
            return
        path = await asyncio.to_thread(make_backup, database, date.today())
        log.info("Sauvegarde de la base : %s", path)
    except Exception:
        log.exception("Échec de la sauvegarde de la base")


async def daily() -> None:
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        await backup_if_due()


if __name__ == "__main__":
    file = database_file()
    if file is None:
        raise SystemExit("The database isn't a file, nothing to back up.")
    made = make_backup(file, date.today())
    print(f"{made} ({made.stat().st_size / 1e6:.1f} MB)")
