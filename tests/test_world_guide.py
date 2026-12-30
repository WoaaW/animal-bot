"""The guide shown on a player's first visit to the second world."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import support
from sqlalchemy import create_engine, inspect, text

from bot import db, worlds
from bot.cogs.camp import CampView
from bot.cogs.world_guide import guide_embed
from bot.cogs.worlds import Worlds
from bot.models import PlayerWorld


class GuideTests(support.DatabaseFileTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            session.add(PlayerWorld(guild_id=100, user_id=1, current=1, unlocked=2))
            await session.commit()
        for target in ("bot.db.SessionLocal", "bot.cogs.worlds.SessionLocal", "bot.cogs.camp.SessionLocal"):
            patcher = patch(target, self.sessions)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def enter(self, number, user=1):
        ctx = SimpleNamespace(guild=SimpleNamespace(id=100), send=AsyncMock(),
                              author=SimpleNamespace(id=user, mention=f"<@{user}>", send=AsyncMock()))
        await Worlds.world.callback(Worlds(None), ctx, number)
        return ctx.send

    async def test_only_on_the_first_visit(self):
        embed = (await self.enter(2)).await_args.kwargs["embed"]
        self.assertIn("Les Sept Contrées", embed.title)
        self.assertIn("camp", str(embed.to_dict()))
        # Back and forth, even after a restart: never again.
        self.assertIsNone((await self.enter(1)).await_args.kwargs["embed"])
        self.clear_caches()
        self.assertIsNone((await self.enter(2)).await_args.kwargs["embed"])

    async def test_nothing_without_the_second_world(self):
        (await self.enter(2, user=9)).assert_not_awaited()

    async def test_read_again_from_the_camp(self):
        async with self.sessions() as session:
            scope = await worlds.scope_for_world(session, 100, 2)
        view = CampView(SimpleNamespace(author=SimpleNamespace(id=1, display_name="T"), guild=SimpleNamespace(id=100)), scope, 2)
        self.addCleanup(view.stop)
        await view.render()
        self.assertIn("Guide", [getattr(c, "label", None) for c in view.children])
        await view.go("guide")
        self.assertEqual((await view.render()).title, guide_embed(2).title)

    def test_size(self):
        embed = guide_embed(2)
        self.assertLess(len(embed), 2000)  # quick to read
        self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))
        self.assertIsNone(guide_embed(1))

    def test_existing_databases_get_the_column(self):
        engine = create_engine("sqlite://")
        with engine.begin() as conn:
            db.Base.metadata.create_all(conn)
            conn.execute(text("ALTER TABLE player_worlds DROP COLUMN visited"))
            conn.execute(text("INSERT INTO player_worlds (guild_id, user_id, current, unlocked) VALUES (1, 1, 2, 2)"))
            db._add_missing_columns(conn)
            self.assertIn("visited", [c["name"] for c in inspect(conn).get_columns("player_worlds")])
            self.assertEqual(conn.execute(text("SELECT visited FROM player_worlds")).scalar(), 1)


if __name__ == "__main__":
    unittest.main()
