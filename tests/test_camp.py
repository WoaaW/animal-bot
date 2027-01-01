"""Camp UI regressions: render Discord views without a live connection."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import support
from sqlalchemy import select

from bot import emojis, teams, zones
from bot.bestiary import ENGRAVABLE, ENTRIES, seed_entry
from bot.cogs.camp import Camp, CampView, animal_card, page_slice
from bot.cogs.fights import show_fight
from bot.cogs.detail_view import DetailView
from bot.combat import BACK, FRONT, MAX_BACK, simulate
from bot.items import ITEM, ITEMS
from bot.models import Animal, Item, PlayerState, PlayerWorld, Rescue, WorldScope
from bot.stats import STATS, power, profile_of, stat_of
import discord


def won_fight(team, enemies, rng=None):
    """The real fight, against enemies about to fall."""
    for e in enemies:
        e.hp = e.max_hp = 1
        e.dodge = 0
        e.damage_mult = 0.01  # a lone animal must survive to the end
    return simulate(team, enemies, rng)


def lost_fight(team, enemies, rng=None):
    """The real fight, against enemies that can't fall."""
    for e in enemies:
        e.hp = e.max_hp = 10**9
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
        self.assertIn("Aucune créature", (await self.view.render()).description)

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
        with patch("bot.cogs.camp.show_fight", AsyncMock(return_value=None)) as fight:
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

    async def test_the_menu_waits_for_the_end_of_the_gif(self):
        await self.add_enemies()
        await self.make_team()
        self.view.message = SimpleNamespace(edit=AsyncMock())
        for leaves in (False, True):
            over = asyncio.get_running_loop().create_future()
            self.view.notice = ""  # as each click does
            await self.view.open_fight(1)
            with patch("bot.cogs.camp.show_fight", AsyncMock(return_value=over)), patch.object(zones, "simulate", won_fight):
                await self.view.fight()
            shown = str((await self.view.render()).to_dict())
            self.assertNotRegex(shown, "Victoire|🎁|essai")
            self.assertNotIn("Combat 1-2", self.labels())
            self.view.message.edit.assert_not_awaited()
            if leaves:
                await self.view.go("home")
                await self.view.render()
            over.set_result(None)
            await self.view.revealing
            if leaves:  # their menu isn't touched
                self.view.message.edit.assert_not_awaited()
                self.assertEqual(self.view.page, "home")
            else:
                embed = self.view.message.edit.await_args.kwargs["embed"]
                self.assertIn("Victoire", self.field(embed, "Dernière action"))
                self.assertIn("Combat 1-2", self.labels())
                self.view.message.edit.reset_mock()

    async def test_a_fight_closes_after_the_days_tries(self):
        await self.add_enemies()
        await self.make_team()
        await self.view.open_fight(1)
        with patch("bot.cogs.camp.show_fight", AsyncMock(return_value=None)) as fight, patch.object(zones, "simulate", lost_fight):
            for left in reversed(range(zones.DAILY_TRIES)):
                embed = await self.view.render()
                self.assertIn("Combattre", self.labels())
                self.assertIn(f"{left + 1}/{zones.DAILY_TRIES} essai", self.field(embed, "Essais"))
                await self.view.fight()
                self.assertIn("Défaite", self.view.notice)
            embed = await self.view.render()
            self.assertIn("Combattre", self.labels(disabled=True))
            self.assertIn("rouvre <t:", self.field(embed, "Essais"))
            await self.view.fight()  # a click from a screen drawn before
            self.assertIn("rouvre <t:", self.view.notice)
        self.assertEqual(fight.await_count, zones.DAILY_TRIES)
        await self.view.go("home")
        self.assertIn("rouvre <t:", self.field(await self.view.render(), "Tes activités"))
        await self.view.go("zones")
        self.assertIn("⏳", (await self.view.render()).description)
        with patch.object(zones, "today", return_value=zones.today() + 1):
            await self.view.open_fight(1)
            await self.view.render()
            self.assertIn("Combattre", self.labels())

    def field(self, embed, name):
        return next(f.value for f in embed.fields if name in f.name)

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
            for page, label, icon in (("items", "Silex de Flinthare", 1234567890123456789), ("team", "Spiralback", 1234567890123456780),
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
                session.add(copy)
                await session.flush()
                pairs.append((copy, animal))
            await session.commit()
            return pairs

    async def menu(self, page="collection"):
        """Value → option of the page's first select menu."""
        await self.view.go(page)
        self.fits(await self.view.render(), self.view)
        return {int(o.value): o for o in self.select(2).options}

    def select(self, row):
        return next(c for c in self.view.children if isinstance(c, discord.ui.Select) and c.row == row)

    def ticked(self, row):
        return {int(o.value) for o in self.select(row).options if o.default}

    async def pick(self, row, *values):
        """Validate a menu with these ticked, as its owner does; the new screen."""
        menu, click = self.select(row), self.click()
        offered = {int(o.value) for o in menu.options}
        self.assertLessEqual(set(values), offered)
        self.assertLessEqual(len(values), menu.max_values)
        with patch("bot.cogs.camp.worlds.scope", AsyncMock(return_value=-1)), \
                patch.object(discord.ui.Select, "values", [str(v) for v in values]):
            await menu.callback(click)
        embed = click.edit_original_response.await_args.kwargs["embed"]
        self.fits(embed, self.view)
        return embed

    async def places(self, slots):
        """The player with this many places."""
        async with self.sessions() as session:
            session.add(PlayerState(guild_id=-1, user_id=1, reserve_slots=slots - 1))
            await session.commit()

    async def rows(self):
        """Copy id → row of the team."""
        async with self.sessions() as session:
            return dict((await session.execute(select(Rescue.id, Rescue.team).where(Rescue.team > 0))).tuples().all())

    async def test_the_team_from_its_menu(self):
        await self.places(5)
        pairs = await self.add_species("Carbuncle", "Kitsune", "Yeti", "Mobun", "Fetero")
        ids = [c.id for c, _ in pairs]
        await self.menu("collection")
        await self.view.go("team")
        self.assertIn("vide", (await self.view.render()).description)
        embed = await self.pick(3, *ids[:2])
        self.assertIn("2/5 places", embed.title)
        self.assertEqual(self.ticked(3), set(ids[:2]))
        self.assertEqual({int(o.value) for o in self.select(2).options}, set(ids[:2]))
        # Those who stay keep their row, whatever their profile.
        self.view.selected = ids[0]
        await self.view.change_team(FRONT if (await self.rows())[ids[0]] == BACK else BACK)
        moved = (await self.rows())[ids[0]]
        await self.view.render()
        await self.pick(3, *ids)
        rows = await self.rows()
        self.assertEqual((set(rows), rows[ids[0]]), (set(ids), moved))
        self.assertLessEqual(list(rows.values()).count(BACK), MAX_BACK)
        await self.pick(3, ids[4])
        self.assertEqual(set(await self.rows()), {ids[4]})
        self.assertIn("vidée", str((await self.pick(3)).to_dict()))
        self.assertEqual(await self.rows(), {})

    async def test_tanks_and_the_sturdiest_in_front(self):
        await self.places(5)
        pairs = await self.add_species("Kitsune", "Carbuncle", "Fetero", "Alicorn")
        self.assertFalse(any(profile_of(a).key in teams.TANKS for _, a in pairs))
        async with self.sessions() as session:
            self.assertIsNone(await teams.set_team(session, -1, 1, [self.copies[0].id, *(c.id for c, _ in pairs)]))
            await session.commit()
        rows = await self.rows()
        self.assertEqual(rows[self.copies[0].id], FRONT)  # a tank
        sturdiest = max(pairs, key=lambda ra: stat_of(*ra, "hp"))[0].id
        self.assertEqual({i for i, row in rows.items() if row == FRONT}, {self.copies[0].id, sturdiest})

    async def test_the_team_stays_ticked_on_every_page(self):
        await self.places(3)
        names = [e["name"] for e in ENTRIES if not e.get("boss") and e["name"] != "Spiralback"][:60]
        ids = [c.id for c, _ in await self.add_species(*names)]
        await self.view.go("team")
        await self.view.render()
        first = [int(o.value) for o in self.select(3).options]
        await self.pick(3, *first[:3])
        await self.press_on("Créatures suivantes")
        page = [int(o.value) for o in self.select(3).options]
        self.assertEqual(set(page) & set(first), set(first[:3]))
        self.assertEqual(self.ticked(3), set(first[:3]))
        await self.pick(3, first[0], page[-1])  # from another page, in one go
        self.assertEqual(set(await self.rows()), {first[0], page[-1]})
        # Every creature is on one page or another.
        seen = set()
        await self.view.go("team")
        for self.view.index in range(9):
            await self.view.render()
            seen |= {int(o.value) for o in self.select(3).options}
        self.assertLessEqual(set(ids), seen)

    async def press_on(self, label):
        with patch("bot.cogs.camp.worlds.scope", AsyncMock(return_value=-1)):
            await self.press(label)

    async def test_the_team_menu_groups_and_searches(self):
        await self.places(3)
        [(kitsune, _)] = await self.add_species("Kitsune")
        await self.view.go("team")
        await self.view.render()
        labels = [o.label for o in self.select(3).options]
        self.assertEqual(len(labels), 2)
        self.assertTrue(any(o.startswith("Spiralback") and o.endswith("×2") for o in labels))
        await self.pick(3, self.copies[0].id)  # its twin then shows up
        self.assertEqual({int(o.value) for o in self.select(3).options}, {kitsune.id, *(c.id for c in self.copies)})
        self.view.query = "kitsune"
        await self.view.render()
        self.assertEqual({int(o.value) for o in self.select(3).options}, {kitsune.id, self.copies[0].id})
        await self.pick(3, self.copies[0].id, kitsune.id)
        self.assertEqual(set(await self.rows()), {self.copies[0].id, kitsune.id})

    async def test_a_giant_takes_two_places(self):
        await self.places(2)
        async with self.sessions() as session:
            session.add(Item(guild_id=-1, user_id=1, kind="carbonifere", rarity="mythic", rescue_id=self.copies[0].id))
            await session.commit()
        await self.view.go("team")
        await self.view.render()
        embed = await self.pick(3, *(c.id for c in self.copies))
        self.assertIn("deux places", str(embed.to_dict()))
        self.assertEqual(await self.rows(), {})
        self.assertIn("2/2 places", (await self.pick(3, self.copies[0].id)).title)

    async def test_nothing_happens_with_a_copy_gone(self):
        await self.places(3)
        async with self.sessions() as session:
            (await session.get(Rescue, self.copies[1].id)).user_id = 2
            await session.commit()
        await self.view.compose_team([c.id for c in self.copies])
        self.assertIn("plus dans ta réserve", self.view.notice)
        self.assertEqual(await self.rows(), {})
        async with self.sessions() as session:
            item = await session.get(Item, self.item_id)
            self.assertEqual(await teams.set_items(session, -1, 1, self.copies[1].id, [item.id]), "unknown")
            self.assertEqual(await teams.set_items(session, -1, 2, self.copies[1].id, [item.id]), "unknown")
            self.assertEqual(await teams.set_items(session, -1, 1, self.copies[0].id, [item.id, 999]), "unknown")

    async def worn(self, copy):
        async with self.sessions() as session:
            return set(await session.scalars(select(Item.id).where(Item.rescue_id == copy.id)))

    async def give_items(self, *kinds, **more):
        async with self.sessions() as session:
            items = [Item(guild_id=-1, user_id=1, kind=k, rarity=ITEM[k].rarity, **more) for k in kinds]
            session.add_all(items)
            await session.commit()
            return [i.id for i in items]

    async def test_items_from_the_animal(self):
        ids = await self.give_items("silex", "os_moelle", "duvet")
        for origin in ("collection", "team"):
            await self.view.go(origin)
            await self.view.render()
            await self.view.open_animal(self.copies[0].id)
            await self.view.render()
            embed = await self.pick(2, self.item_id, ids[1])
            self.assertEqual(await self.worn(self.copies[0]), {self.item_id, ids[1]})
            self.assertEqual(self.ticked(2), {self.item_id, ids[1]})
            self.assertIn("Gelée de slime", str(embed.to_dict()))
            await self.pick(2, ids[1], ids[2])  # one swapped for another
            self.assertEqual(await self.worn(self.copies[0]), {ids[1], ids[2]})
            self.assertIn("dans le sac", str((await self.pick(2)).to_dict()))
            self.assertEqual(await self.worn(self.copies[0]), set())
            await self.view.back_to_origin()
            self.assertEqual(self.view.page, origin)

    async def test_an_item_taken_from_another(self):
        [held] = await self.give_items("os_moelle", rescue_id=self.copies[1].id)
        await self.view.open_animal(self.copies[0].id)
        await self.view.render()
        option = next(o for o in self.select(2).options if int(o.value) == held)
        self.assertTrue(option.description.startswith("Porté par Spiralback"))
        await self.pick(2, held)
        self.assertEqual((await self.worn(self.copies[0]), await self.worn(self.copies[1])), ({held}, set()))

    async def test_never_two_of_a_kind(self):
        first, second = [n for n in ENGRAVABLE][:2]
        ids = await self.give_items("silex", "silex")
        engraved = [(await self.give_items("os_grave", ability=n))[0] for n in (first, second)]
        await self.view.open_animal(self.copies[0].id)
        await self.view.render()
        options = {int(o.value): o.label for o in self.select(2).options}
        self.assertEqual(sum(label.startswith("Silex de Flinthare") for label in options.values()), 1)
        self.assertTrue(options[self.item_id].endswith("×3"))
        self.assertLessEqual(set(engraved), set(options))
        self.assertIn("deux fois", str((await self.pick(2, *engraved)).to_dict()))
        self.assertEqual(await self.worn(self.copies[0]), set())
        async with self.sessions() as session:
            self.assertEqual(await teams.set_items(session, -1, 1, self.copies[0].id, ids), "twice")
            self.assertEqual(await teams.set_items(session, -1, 1, self.copies[0].id, [self.item_id, *engraved]), "full")

    async def test_every_item_fits_the_menu(self):
        ids = await self.give_items(*(k.key for k in ITEMS if k.key != "silex"))
        await self.places(5)
        self.view.selected = self.copies[0].id
        await self.view.change_team(FRONT)
        await self.view.go("team")
        self.view.index = 0
        await self.view.open_animal(self.copies[0].id)
        await self.view.render()
        await self.pick(2, *[int(o.value) for o in self.select(2).options][:2])
        worn, seen = await self.worn(self.copies[0]), set()
        for page in range(3):
            self.fits(await self.view.render(), self.view)
            self.assertEqual(self.ticked(2), worn)
            # The closed menu looks the same on every page: the buttons tell.
            self.assertIn(f"Menu : page {page + 1}/3", [b.label for b in self.view.children if getattr(b, "label", None)])
            seen |= {int(o.value) for o in self.select(2).options}
            if page < 2:
                await self.press_on("Items suivants")
        self.assertEqual(seen, {self.item_id, *ids})

    async def test_menus_validated_at_the_same_time(self):
        await self.places(2)
        ids = [c.id for c, _ in await self.add_species("Kitsune", "Yeti", "Mobun")]
        views = [CampView(self.ctx, -1, 2) for _ in range(6)]
        await asyncio.gather(*(v.compose_team(ids[i % 2:i % 2 + 2]) for i, v in enumerate(views)))
        self.assertIn(set(await self.rows()), (set(ids[:2]), set(ids[1:])))
        for view, copy in zip(views, self.copies * 3):
            view.selected = copy.id
        await asyncio.gather(*(v.dress([self.item_id]) for v in views))
        self.assertEqual(len(await self.worn(self.copies[0]) | await self.worn(self.copies[1])), 1)
        for view in views:
            view.stop()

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

    async def test_a_better_aura_or_rank_comes_first(self):
        async with self.sessions() as session:
            for copy, appeal, absorbed in zip(self.copies, (2, 3), (0, 2)):
                rescue = await session.get(Rescue, copy.id)
                rescue.appeal, rescue.absorbed = appeal, absorbed
            session.add(Rescue(guild_id=-1, user_id=1, animal_id=self.animal.id, appeal=3))
            await session.commit()
            rows = await self.view.owned(session)
        self.assertEqual([(r.appeal, r.absorbed) for r, _ in rows], [(3, 2), (3, 0), (2, 0)])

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
        self.assertIn("✅ 🪨 **Silex de Flinthare**", first.description)
        self.assertIn("Retour au sac", self.labels())
        self.view.index = 99  # an old "Suivant"
        self.assertIn("Mythique", (await self.view.render()).description)
        await self.view.go("items")
        self.assertIn("Ton inventaire", (await self.view.render()).title)

    async def give_copies(self, count, **more):
        async with self.sessions() as session:
            for _ in range(count):
                copy = Rescue(guild_id=-1, user_id=1, animal_id=self.animal.id, **{"appeal": 1, **more})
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
        embed = await self.view.render()
        self.assertIn("1 prêt à", embed.title)
        self.assertIn("**+0 %** de butin d'aventure", embed.fields[0].value)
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
        self.assertIn("Silex de Flinthare", embed.description)
        await self.view.open_item(self.item_id)
        embed = await self.view.render()
        self.assertIn("Silex de Flinthare", embed.title)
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
