"""The daily backups (bot/backup.py) and the rolls' index on an old database."""
import gzip
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy import create_engine

from bot import backup
from bot.db import _update_indexes
from bot.models import Base

DAY = date(2026, 12, 27)


class BackupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "bot.db"
        self.write("create table t (n)", "insert into t values (1)")

    def write(self, *statements):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            for statement in statements:
                conn.execute(statement)

    def restored(self, path):
        plain = self.database.with_name("restored.db")
        plain.write_bytes(gzip.decompress(path.read_bytes()))
        with closing(sqlite3.connect(plain)) as conn:
            return [n for (n,) in conn.execute("select n from t order by n")]

    def names(self):
        return sorted(p.name for p in (self.database.parent / "backups").iterdir())

    def test_restores(self):
        self.assertEqual(self.restored(backup.make_backup(self.database, DAY)), [1])

    def test_ignores_an_unfinished_write(self):
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("insert into t values (2)")
            path = backup.make_backup(self.database, DAY)
            writer.commit()
        self.assertEqual(self.restored(path), [1])

    def test_keeps_the_last_ones_and_other_files(self):
        (self.database.parent / "backups").mkdir()
        (self.database.parent / "backups" / "bot-perso.db.gz").write_text("mine")
        for n in range(backup.KEEP + 2):
            backup.make_backup(self.database, DAY + timedelta(days=n))
        self.assertEqual(
            self.names(),
            [f"bot-{DAY + timedelta(days=n)}.db.gz" for n in range(2, backup.KEEP + 2)] + ["bot-perso.db.gz"],
        )

    def test_failure_keeps_the_former_one(self):
        path = backup.make_backup(self.database, DAY)
        self.database.write_bytes(b"not a database" * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            backup.make_backup(self.database, DAY)
        self.assertEqual(self.names(), [path.name])
        self.assertEqual(self.restored(path), [1])

    async def test_once_a_day_and_never_raises(self):
        with mock.patch.object(backup, "database_file", return_value=self.database):
            await backup.backup_if_due()
            with mock.patch.object(backup, "make_backup") as again:
                await backup.backup_if_due()
                again.assert_not_called()
            for name in self.names():
                (self.database.parent / "backups" / name).unlink()
            with mock.patch.object(backup, "make_backup", side_effect=OSError("disk full")):
                with self.assertLogs("bot.backup", "ERROR"):
                    await backup.backup_if_due()


class IndexTests(unittest.TestCase):
    def test_old_database_gets_the_players_index(self):
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            conn.exec_driver_sql("DROP INDEX ix_rolls_player")
            conn.exec_driver_sql("CREATE INDEX ix_rolls_guild_id ON rolls (guild_id)")
            _update_indexes(conn)
            _update_indexes(conn)  # every start-up runs it
            names = {row[1] for row in conn.exec_driver_sql("PRAGMA index_list(rolls)")}
            plan = str(conn.exec_driver_sql(
                "EXPLAIN QUERY PLAN SELECT max(id) FROM rolls WHERE guild_id=1 AND user_id=2 AND rarity='dinosaur'"
            ).all())
        engine.dispose()
        self.assertEqual(names, {"ix_rolls_player"})
        self.assertIn("ix_rolls_player (guild_id=? AND user_id=?)", plan)


if __name__ == "__main__":
    unittest.main()
