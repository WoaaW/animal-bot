"""Camp UI regressions: render Discord views without a live connection."""
import dataclasses
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import support
from sqlalchemy import func, select

from bot import raids
from bot.cogs.camp import Camp, CampView, animal_card, page_slice
from bot.cogs.raid_display import STYLES
from bot.cogs.raids import play_fight
from bot.cogs.detail_view import DetailView
from bot.combat import FRONT
from bot.models import Animal, Item, PlayerWorld, RaidAttack, RaidBoss, Rescue, WorldScope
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
            edit_original_response=AsyncMock(),
        )
        action = AsyncMock()
        await self.view.run(interaction, self.view.revision - 1, action)
        action.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    def click(self, **edit):
        return SimpleNamespace(
            user=SimpleNamespace(id=1), guild_id=100,
            response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            edit_original_response=AsyncMock(**edit),
        )

    async def test_a_lost_update_does_not_block_the_menu(self):
        await self.view.render()
        shown = self.view.revision
        action = AsyncMock()
        with patch("bot.cogs.camp.worlds.scope", AsyncMock(return_value=-1)):
            with self.assertRaises(ConnectionError):
                await self.view.run(self.click(side_effect=ConnectionError), shown, action)
            # The player still sees the old buttons: one click redraws the
            # screen without repeating the action, and the new ones work.
            click = self.click()
            await self.view.run(click, shown, action)
            action.assert_awaited_once()
            click.edit_original_response.assert_awaited_once()
            await self.view.run(self.click(), self.view.revision, action)
            self.assertEqual(action.await_count, 2)

    async def test_an_old_search_button_redraws_too(self):
        self.view.page = "items"
        await self.view.render()
        old = next(c for c in self.view.children if getattr(c, "label", None) == "Rechercher")
        await self.view.render()
        click = self.click()
        await old.callback(click)
        click.response.send_modal.assert_not_awaited()
        click.edit_original_response.assert_awaited_once()

    async def add_boss(self):
        async with self.sessions() as session:
            session.add(Animal(name="Smilodon", scientific_name="Smilodon", rarity="common", world=2, boss=True))
            await session.commit()

    def labels(self, disabled=False):
        return [c.label for c in self.view.children if isinstance(c, discord.ui.Button) and c.disabled == disabled]

    async def test_raid_screen(self):
        await self.add_boss()
        await self.view.go("raid")
        embed = await self.view.render()
        self.assertIn("Smilodon", embed.title)
        self.assertIn("Attaquer", self.labels(disabled=True))  # no team
        self.assertNotIn("Butin", [f.name for f in embed.fields])
        await self.view.toggle_details()
        loot = next(f.value for f in (await self.view.render()).fields if f.name == "Butin")
        self.assertRegex(loot, r"\d,\d %|\d\d %")
        self.assertNotRegex(loot, r"\d\.\d")

    async def test_attack_plays_the_fight_once(self):
        await self.add_boss()
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        await self.view.go("raid")
        with patch("bot.cogs.camp.play_fight", AsyncMock()) as fight, \
                patch.object(raids, "RAID_REPEAT", False), patch("bot.cogs.camp.RAID_REPEAT", False), \
                patch.object(raids, "RAID_BOSS_RARITY", None):
            await self.view.render()
            self.assertIn("Attaquer", self.labels())
            await self.view.attack()
            self.assertIn("dégâts", self.view.notice)
            await self.view.render()
            self.assertIn("Attaquer", self.labels(disabled=True))
            await self.view.attack()
            self.assertIn("déjà attaqué", self.view.notice)
        fight.assert_awaited_once()
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count(RaidAttack.id))), 1)

    async def test_result_kept_when_the_fight_cannot_be_shown(self):
        await self.add_boss()
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        refused = discord.Forbidden(MagicMock(status=403), "no")
        with patch("bot.cogs.camp.play_fight", AsyncMock(side_effect=refused)):
            await self.view.attack()
        self.assertIn("🎁", self.view.notice)

    async def test_play_fight_ends_on_the_result(self):
        await self.add_boss()
        async with self.sessions() as session:
            rows = [(self.copies[0], self.animal, [])]
            self.copies[0].team = FRONT
            outcome = await raids.attack(session, -1, 1, rows)
        message = SimpleNamespace(edit=AsyncMock())
        ctx = SimpleNamespace(author=self.ctx.author, send=AsyncMock(return_value=message))
        await play_fight(ctx, outcome, dataclasses.replace(STYLES["a"], seconds=0))
        ctx.send.assert_awaited_once()
        final = message.edit.await_args.kwargs
        self.assertIsNone(final["view"])
        self.assertIn("Butin", str(final["embed"].to_dict()))

    async def test_items_screens(self):
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        await self.view.go("items")
        embed = await self.view.render()
        self.assertIn("1 objets", embed.title)
        self.assertIn("Silex", embed.description)
        await self.view.open_item(self.item_id)
        embed = await self.view.render()
        self.assertIn("Silex", embed.title)
        self.assertNotIn("Retirer l'objet", self.labels())
        await self.view.pick_holder()
        self.assertIn("Iguanodon", (await self.view.render()).description)
        await self.view.equip_item(self.copies[0].id)
        embed = await self.view.render()
        self.assertEqual(embed.fields[0].value, "Iguanodon")
        await self.view.remove_item()
        self.assertEqual((await self.view.render()).fields[0].value, "Personne")

    def test_command_names(self):
        # Not "play": music bots use it.
        self.assertEqual((Camp.camp.name, Camp.camp.aliases, Camp.camp.hidden), ("camp", ["campement"], True))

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
