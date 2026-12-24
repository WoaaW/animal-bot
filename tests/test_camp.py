"""Camp UI regressions: render Discord views without a live connection."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import support
from sqlalchemy import select

from bot.cogs.camp import CampView, animal_card, page_slice
from bot.cogs.detail_view import DetailView
from bot.combat import FRONT
from bot.models import Animal, Item, PlayerWorld, RaidBoss, Rescue, WorldScope
from bot.stats import STATS, give_stats
import discord


class PaginationTests(unittest.TestCase):
    def test_empty_and_out_of_range(self):
        self.assertEqual(page_slice([], 4), ([], 0, 1))
        self.assertEqual(page_slice(list(range(9)), 7), ([8], 1, 2))
        self.assertEqual(page_slice(list(range(9)), -2), (list(range(8)), 0, 2))


class CampTests(support.DatabaseFileTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            session.add_all([
                WorldScope(id=1, guild_id=100, world=2),
                PlayerWorld(guild_id=100, user_id=1, current=2, unlocked=2),
            ])
            animal = Animal(name="Iguanodon", scientific_name="Iguanodon", rarity="common", world=2)
            session.add(animal)
            await session.flush()
            copies = [Rescue(guild_id=-1, user_id=1, animal_id=animal.id, appeal=3) for _ in range(2)]
            for copy in copies:
                give_stats(copy, animal)
                session.add(copy)
            item = Item(guild_id=-1, user_id=1, kind="silex", rarity="common")
            session.add(item)
            await session.commit()
            self.animal, self.copies, self.item_id = animal, copies, item.id
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=1, display_name="Test"), guild=SimpleNamespace(id=100))
        self.view = CampView(self.ctx, -1, 2)
        self.sessions_patch = patch("bot.cogs.camp.SessionLocal", self.sessions)
        self.sessions_patch.start()
        self.addCleanup(self.sessions_patch.stop)

    async def asyncTearDown(self):
        self.view.stop()
        await super().asyncTearDown()

    async def test_home_does_not_create_raid_and_has_controls(self):
        embed = await self.view.render()
        self.assertIn("Campement", embed.title)
        self.assertIn("Roll ×1", [getattr(child, "label", None) for child in self.view.children])
        async with self.sessions() as session:
            self.assertIsNone(await session.scalar(select(RaidBoss)))

    async def test_stats_hidden_by_default(self):
        basic = animal_card(self.copies[0], self.animal, [])
        detail = animal_card(self.copies[0], self.animal, [], expanded=True)
        for stat in STATS:
            label = f"{stat.emoji} {stat.label}"
            self.assertNotIn(label, [f.name for f in basic.fields])
            self.assertIn(label, [f.name for f in detail.fields])
        self.assertLess(len(basic), len(detail))

    async def test_exact_copy_can_join_and_leave_team(self):
        self.view.page = "collection"
        await self.view.open_animal(self.copies[1].id)
        await self.view.change_team(FRONT)
        async with self.sessions() as session:
            first = await session.get(Rescue, self.copies[0].id)
            second = await session.get(Rescue, self.copies[1].id)
            self.assertEqual(first.team, 0)
            self.assertEqual(second.team, FRONT)
        await self.view.remove_animal()
        async with self.sessions() as session:
            self.assertEqual((await session.get(Rescue, self.copies[1].id)).team, 0)

    async def test_equip_requires_current_team_member(self):
        self.view.page, self.view.selected = "equip", self.item_id
        await self.view.equip_item(self.copies[0].id)
        async with self.sessions() as session:
            self.assertIsNone((await session.get(Item, self.item_id)).rescue_id)
        self.view.selected = self.copies[1].id
        await self.view.change_team(FRONT)
        self.view.selected = self.item_id
        await self.view.equip_item(self.copies[1].id)
        async with self.sessions() as session:
            self.assertEqual((await session.get(Item, self.item_id)).rescue_id, self.copies[1].id)

    async def test_collection_filter_and_return(self):
        await self.view.go("collection")
        self.view.query = "Iguanodon"
        embed = await self.view.render()
        self.assertIn("2 exemplaires", embed.title)
        await self.view.open_animal(self.copies[0].id)
        embed = await self.view.render()
        self.assertEqual(embed.title, "Iguanodon")
        await self.view.back_to_origin()
        self.assertEqual(self.view.query, "Iguanodon")
        self.view.query = "un animal absent"
        self.assertIn("Aucun animal", (await self.view.render()).description)

    async def test_stale_buttons_cannot_repeat_an_action(self):
        await self.view.render()
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=1), guild_id=100,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        action = AsyncMock()
        await self.view.run(interaction, self.view.revision - 1, action)
        action.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    async def test_foreign_player_cannot_use_controls(self):
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=2), guild_id=100,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        self.assertFalse(await self.view.interaction_check(interaction))
        detail = DetailView(1, -1, discord.Embed(title="Simple"), discord.Embed(title="Détails"))
        try:
            self.assertFalse(await detail.interaction_check(interaction))
        finally:
            detail.stop()
