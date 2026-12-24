"""Shared by the concurrency tests: a real database file, so that sessions
opened at the same time have their own connections and really overlap (an
in-memory database would share a single one)."""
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

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.folder.cleanup()
        self.clear_caches()

    def clear_caches(self):
        for cache in (worlds._scopes, worlds._worlds, worlds._current):
            cache.clear()
