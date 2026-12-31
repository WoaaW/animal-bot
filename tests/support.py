"""Shared by the concurrency tests: a real database file, so that sessions
opened at the same time have their own connections and really overlap (an
in-memory database would share a single one)."""
import json
import os
import tempfile
import unittest

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot import worlds
from bot.models import Base


class DatabaseFileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.folder.name}/test.db")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.clear_caches()

    def fits(self, embed, view):
        """A screen within Discord's limits."""
        self.assertLessEqual(len(embed), 6000)
        self.assertLessEqual(len(embed.description or ""), 4096)
        self.assertTrue(all(len(f.value) <= 1024 and f.value for f in embed.fields))
        payload = view.to_components()
        self.assertLessEqual(len(payload), 5)
        for line in payload:
            self.assertLessEqual(len(line["components"]), 5)
            for part in line["components"]:
                self.assertLessEqual(len(part.get("label") or ""), 80)
                options = part.get("options", [])
                self.assertLessEqual(len(options), 25)
                self.assertLessEqual(sum(o.get("default", False) for o in options), part.get("max_values", 1))
                self.assertTrue(all(len(o["label"]) <= 100 and len(o.get("description") or "") <= 100 for o in options))
        json.dumps(payload)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.folder.cleanup()
        self.clear_caches()

    def clear_caches(self):
        for cache in (worlds._scopes, worlds._worlds, worlds._current):
            cache.clear()
