"""Camp UI regressions: render Discord views without a live connection."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import support
from sqlalchemy import select

from bot import emojis, zones
from bot.bestiary import ENTRIES, seed_entry
from bot.cogs.camp import Camp, CampView, animal_card, page_slice
from bot.cogs.fights import show_fight
from bot.cogs.detail_view import DetailView
from bot.combat import FRONT, simulate
from bot.models import Animal, Item, PlayerState, PlayerWorld, Rescue, WorldScope
from bot.stats import STATS, give_stats, power, profile_of
import discord


def won_fight(team, enemies, rng=None):
    """The real fight, against enemies about to fall."""
    for e in enemies:
        e.hp = e.max_hp = 1
        e.dodge = 0
        e.damage_mult = 0.01  # a lone animal must survive to the end
    return simulate(team, enemies, rng)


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
            animal = Animal(name="Spiralback", scientific_name="Spiralback", rarity="common", world=2,
                            taxa="|montagne|duvet|armored|")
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

    async def test_home_has_controls_and_the_next_fight(self):
        embed = await self.view.render()
        self.assertIn("Campement", embed.title)
        self.assertIn("Roll ×1", self.labels())
        self.assertIn("forme ton équipe", str(embed.to_dict()))
        await self.make_team()
        self.assertIn("prochain **1-1**", str((await self.view.render()).to_dict()))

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
        self.view.query = "Spiralback"
        embed = await self.view.render()
        self.assertIn("2 exemplaires", embed.title)
        await self.view.open_animal(self.copies[0].id)
        embed = await self.view.render()
        self.assertEqual(embed.title, "Spiralback")
        await self.view.back_to_origin()
        self.assertEqual(self.view.query, "Spiralback")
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

    async def add_enemies(self, won=0):
        async with self.sessions() as session:
            for name in {n for z in zones.ZONES for f in z.fights for n in f.enemies} - {"Spiralback"}:
                session.add(Animal(name=name, scientific_name=name, rarity="common", world=2))
            await zones.set_progress(session, -1, 1, won)
            await session.commit()

    async def make_team(self):
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)

    def labels(self, disabled=False):
        return [c.label for c in self.view.children if isinstance(c, discord.ui.Button) and c.disabled == disabled]

    def options(self):
        return [o.label for c in self.view.children if isinstance(c, discord.ui.Select) for o in c.options]

    async def test_zone_screens(self):
        await self.add_enemies(won=8)
        await self.view.go("zones")
        embed = await self.view.render()  # the player's zone
        self.assertIn("Zone 2/7", embed.title)
        self.assertIn("Combat 2-2", self.labels())
        self.assertEqual([o.split(" ·")[0] for o in self.options()], ["2-1", "2-2"])
        self.view.zone = 1
        await self.view.render()
        self.assertEqual(len(self.options()), 7)
        self.view.zone = 3  # still hidden
        embed = await self.view.render()
        self.assertIn("???", embed.title)
        self.assertEqual(self.options(), [])

    async def test_every_fight_has_its_screen(self):
        await self.add_enemies(won=zones.LAST_LEVEL)
        await self.make_team()
        for zone in range(1, len(zones.ZONES) + 1):
            await self.view.go("zones")
            self.view.zone = zone
            await self.view.render()
            self.assertEqual(len(self.options()), 7)
        for level in range(1, zones.LAST_LEVEL + 1):
            await self.view.open_fight(level)
            embed = await self.view.render()
            self.assertIn(zones.code(level), embed.title)
            self.assertIn("Combattre", self.labels())
            self.assertEqual(embed.description.count("PV"), len(zones.fight_of(level).enemies))

    async def test_a_fight_is_played_and_told(self):
        await self.add_enemies()
        await self.view.open_fight(1)
        await self.view.render()
        self.assertIn("Combattre", self.labels(disabled=True))  # no team
        await self.make_team()
        await self.view.open_fight(1)
        with patch("bot.cogs.camp.show_fight", AsyncMock()) as fight:
            await self.view.render()
            self.assertIn("Combattre", self.labels())
            with patch.object(zones, "simulate", won_fight):
                await self.view.fight()
            self.assertIn("Victoire", self.view.notice)
            self.assertIn("🎁", self.view.notice)
            await self.view.render()
            self.assertIn("Combat 1-2", self.labels())
            await self.view.open_fight(3)
            await self.view.fight()
            self.assertIn("verrouillé", self.view.notice)
        fight.assert_awaited_once()
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(PlayerState.zone_level)), 1)

    async def test_result_kept_when_the_fight_cannot_be_shown(self):
        await self.add_enemies()
        await self.make_team()
        await self.view.open_fight(1)
        refused = discord.Forbidden(MagicMock(status=403), "no")
        with patch("bot.cogs.camp.show_fight", AsyncMock(side_effect=refused)), patch.object(zones, "simulate", won_fight):
            await self.view.fight()
        self.assertIn("🎁", self.view.notice)

    async def test_a_fight_is_posted_at_once(self):
        await self.add_enemies(won=6)
        self.copies[0].team = FRONT
        async with self.sessions() as session:
            outcome = await zones.fight(session, -1, 1, [(self.copies[0], self.animal, [])], 7)
        ctx = SimpleNamespace(author=self.ctx.author, send=AsyncMock())
        await show_fight(ctx, outcome)
        ctx.send.assert_awaited_once()
        sent = ctx.send.await_args.kwargs
        self.addCleanup(sent["view"].stop)
        self.assertIn("Victoire" if outcome.result.won else "Défaite", sent["embed"].description)
        self.assertIn("Tour 1", sent["embed"].description)

    async def test_menus_show_custom_emojis_as_icons(self):
        custom = {"item_silex": "<:item_silex_abcdef:1234567890123456789>", "profile_armored": "<:profile_armored_abcdef:1234567890123456780>"}
        await self.make_team()
        with patch.dict(emojis._custom, custom, clear=True):
            for page, label, icon in (("items", "Pierre tranchante", 1234567890123456789), ("team", "Spiralback", 1234567890123456780),
                                      ("collection", "Spiralback", 1234567890123456780)):
                await self.view.go(page)
                await self.view.render()
                option = next(o for c in self.view.children if isinstance(c, discord.ui.Select) for o in c.options)
                self.assertTrue(option.label.startswith(label))
                self.assertNotIn("<:", option.label)
                self.assertEqual(option.emoji.id, icon)
            # The search reads the names, not the emojis' code.
            await self.view.go("items")
            self.view.query = "abcdef"
            self.assertIn("Aucun objet", (await self.view.render()).description)

    async def add_species(self, *names):
        """One copy of each of these creatures: their (copy, animal) pairs."""
        async with self.sessions() as session:
            pairs = []
            for name in names:
                animal = Animal(**seed_entry(next(e for e in ENTRIES if e["name"] == name)))
                session.add(animal)
                await session.flush()
                copy = Rescue(guild_id=-1, user_id=1, animal_id=animal.id, appeal=3)
                give_stats(copy, animal)
                session.add(copy)
                await session.flush()
                pairs.append((copy, animal))
            await session.commit()
            return pairs

    async def menu(self, page="collection"):
        """Value → option of the page's select menu."""
        await self.view.go(page)
        await self.view.render()
        return {int(o.value): o for c in self.view.children if isinstance(c, discord.ui.Select) for o in c.options}

    async def test_menus_tell_the_abilities(self):
        [(copy, animal)] = await self.add_species("Carbuncle")
        option = (await self.menu())[copy.id]
        self.assertEqual(str(option.emoji), profile_of(animal).emoji)
        self.assertEqual(option.description, "Rubis vivant · Agile · légendaire")
        self.assertEqual(option.label, f"Carbuncle · 💪 {power(copy, animal)}")
        self.assertIn("✨ Rubis vivant", (await self.view.render()).description)
        self.view.selected = copy.id
        await self.view.change_team(FRONT)
        self.assertTrue((await self.menu("team"))[copy.id].description.startswith("Rubis vivant · "))
        self.assertIn("Rubis vivant", (await self.view.render()).description)

    async def test_animals_strongest_first(self):
        await self.add_species("Yeti", "Mobun", "Kitsune")
        async with self.sessions() as session:
            powers = [power(*row) for row in await self.view.owned(session)]
        self.assertEqual(len(powers), 5)
        self.assertEqual(powers, sorted(powers, reverse=True))

    async def test_twins_strongest_first(self):
        async with self.sessions() as session:
            for copy, attack in zip(self.copies, (1, 9)):
                rescue = await session.get(Rescue, copy.id)
                for stat in STATS:  # the others equal: only the attack tells them apart
                    setattr(rescue, stat.key, 10)
                rescue.attack = attack
            await session.commit()
            rows = await self.view.owned(session)
        self.assertEqual([r.attack for r, _ in rows], [9, 1])
        self.assertGreater(power(*rows[0]), power(*rows[1]))

    async def test_search_by_ability_and_family(self):
        await self.add_species("Fetero", "Mobun")
        await self.view.go("collection")
        for query, found in (("pétrifiant", "Fetero"), ("PETRIFIANT", "Fetero"), ("ailes", "Fetero"), ("sieste", "Mobun")):
            self.view.query = query
            embed = await self.view.render()
            self.assertIn("1 exemplaires", embed.title, query)
            self.assertIn(found, embed.description)

    async def test_every_item_from_the_bag(self):
        await self.view.go("items")
        await self.view.render()
        self.assertIn("Tous les items", self.labels())
        await self.view.go("catalogue")
        first = await self.view.render()
        self.assertIn("✅ 🪨 **Pierre tranchante**", first.description)
        self.assertIn("Retour au sac", self.labels())
        self.view.index = 99  # an old "Suivant"
        self.assertIn("Mythique", (await self.view.render()).description)
        await self.view.go("items")
        self.assertIn("Ton inventaire", (await self.view.render()).title)

    async def give_copies(self, count, **more):
        async with self.sessions() as session:
            for _ in range(count):
                copy = Rescue(guild_id=-1, user_id=1, animal_id=self.animal.id, **{"appeal": 1, **more})
                give_stats(copy, self.animal)
                session.add(copy)
            await session.commit()

    async def press(self, label):
        """The button as the owner clicks it."""
        await next(b for b in self.view.children if getattr(b, "label", None) == label).callback(SimpleNamespace(
            user=SimpleNamespace(id=1), guild_id=100, response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock()))

    async def test_a_rank_from_the_animal(self):
        await self.give_copies(1)
        await self.view.go("collection")
        await self.view.render()
        await self.view.open_animal(self.copies[0].id)
        self.assertIn("Rang 1 · 2/2", str((await self.view.render()).to_dict()))
        with patch("bot.cogs.camp.worlds.scope", AsyncMock(return_value=-1)):
            await self.press("Rang 2 · 2/2")
            self.assertEqual(self.view.page, "rank")
            await self.press("Monter au rang 2")
            self.assertIn("passe au rang 2", self.view.notice)
            self.assertIn("rang 2 → 3", (await self.view.render()).title)
            await self.press("Retour")
        self.assertEqual(self.view.page, "animal")
        async with self.sessions() as session:
            [kept] = (await session.scalars(select(Rescue))).all()
        self.assertEqual((kept.id, kept.absorbed), (self.copies[0].id, 2))

    async def test_the_list_of_ranks(self):
        await self.view.go("ranks")
        self.assertIn("1/2", (await self.view.render()).description)
        await self.give_copies(1)
        await self.view.go("collection")
        await self.view.render()
        self.assertIn("Rangs", self.labels())
        await self.view.go("ranks")
        self.assertIn("1 prêt à", (await self.view.render()).title)
        [menu] = [c for c in self.view.children if isinstance(c, discord.ui.Select)]
        self.assertEqual([o.label for o in menu.options], ["Spiralback"])

    async def test_a_full_team_member_page_keeps_its_buttons(self):
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        self.view.page, self.view.origin = "animal", "team"
        await self.view.render()  # five buttons on a row at most, or this raises
        self.assertIn("Rang 2 · 1/2", self.labels())

    async def test_items_screens(self):
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        await self.view.go("items")
        embed = await self.view.render()
        self.assertIn("1 objets", embed.title)
        self.assertIn("Pierre tranchante", embed.description)
        await self.view.open_item(self.item_id)
        embed = await self.view.render()
        self.assertIn("Pierre tranchante", embed.title)
        self.assertNotIn("Retirer l'objet", self.labels())
        await self.view.pick_holder()
        self.assertIn("Spiralback", (await self.view.render()).description)
        await self.view.equip_item(self.copies[0].id)
        embed = await self.view.render()
        self.assertEqual(embed.fields[0].value, "Spiralback")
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
