"""World 2's adventures (bot/adventures.py) and their pages in the menu."""
import asyncio
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import support
from sqlalchemy import func, select

from bot import adventures, teams, zones
from bot.bestiary import ENTRIES, HABITATS, seed_entry
from bot.cogs.adventure_pages import AdventurePages
from bot.cogs.camp import Camp, CampView
from bot.cogs.economy import Economy, shop_embed
from bot.cogs.fights import Fights
from bot.cogs.rolls import add_copies_field, format_number, reserve_pages
from bot.cogs.totems import Totems
from bot.cogs.trades import Trades
from bot.combat import BACK, FRONT
from bot.economy import APPEAL, TradeSide, execute_trade, get_status, reserve_income, reset_player
from bot.models import Adventure, Animal, PlayerState, PlayerWorld, Rescue, Wish, WorldScope
from bot.ranks import plan_rank
from bot.stats import MAX_RANK, RANK_COSTS, power

SCOPE, USER = -1, 1
KINDS = {e["name"]: e for e in ENTRIES}


def creature(name) -> Animal:
    return Animal(**seed_entry(KINDS[name]))


def of_land(land, rarity) -> str:
    """The name of a creature living there."""
    return next(e["name"] for e in ENTRIES
                if e["zone"] == HABITATS[land] and e["rarity"] == rarity and not e.get("boss"))


class RuleTests(unittest.TestCase):
    def test_income_by_world(self):
        for rarity, rate in adventures.RATES.items():
            for appeal, (_, multiplier) in APPEAL.items():
                first = adventures.hourly_income(Animal(rarity=rarity, world=1), appeal)
                second = adventures.hourly_income(Animal(rarity=rarity, world=2), appeal)
                self.assertEqual(first, reserve_income(rarity, appeal))
                self.assertLessEqual(abs(second - rate * multiplier), 0.5)
                # The bonuses of an adventure make up for lower rates.
                self.assertLess(second, first)

    def test_loot(self):
        home, away = creature(of_land(1, "common")), creature(of_land(0, "common"))
        copy = Rescue(appeal=1)
        rate = adventures.RATES["common"]
        self.assertEqual(adventures.loot([(copy, away)], 0, 12), rate * 12 * (100 + adventures.HOME_BONUS) // 100)
        self.assertEqual(adventures.loot([(copy, away)], 1, 12), rate * 12 * (100 + adventures.LAND_BONUS) // 100)
        both = adventures.loot([(copy, away), (copy, home)], 1, 12)
        self.assertAlmostEqual(both, rate * 12 * (2 + adventures.HOME_BONUS / 100) * (1 + adventures.LAND_BONUS / 100), delta=1)
        self.assertAlmostEqual(adventures.loot([(copy, home)] * 5, 1, 12, 50), 1.5 * adventures.loot([(copy, home)] * 5, 1, 12), delta=2)
        # Shorter trips pay more an hour, longer ones more in all.
        group = [(copy, home)] * 5
        loots = {h: adventures.loot(group, 1, h) for h in adventures.DURATIONS}
        self.assertEqual(sorted(loots, key=loots.get), sorted(loots))
        self.assertEqual(sorted(loots, key=lambda h: loots[h] / h), sorted(loots, reverse=True))

    def test_mastery(self):
        first, second, sign = creature(of_land(0, "common")), creature(of_land(1, "legendary")), creature("Leo")
        first.id, second.id, sign.id = 1, 2, 3
        costs = RANK_COSTS["common"]
        copies = [(Rescue(id=1, appeal=5, absorbed=0), first), (Rescue(id=2, appeal=1, absorbed=costs[0]), first),
                  (Rescue(id=3, appeal=3, absorbed=sum(RANK_COSTS["legendary"])), second), (Rescue(id=4, appeal=6, absorbed=0), sign)]
        self.assertEqual(adventures.mastery(copies), 1 + MAX_RANK - 1)  # a creature's best copy, no ranks for a sign
        self.assertEqual(adventures.mastery([]), 0)
        for r, _ in copies:
            r.team, r.in_reserve = 0, False
        plans = [plan_rank(a, [r for r, b in copies if b is a], set()) for a in (first, second)]
        self.assertEqual(sum(p.best - 1 for p in plans), adventures.mastery(copies))
        self.assertEqual([adventures.format_mastery(n) for n in (0, 1, 2, 13)], ["+0 %", "+0,5 %", "+1 %", "+6,5 %"])
        # On top of the milestones: a percentage of a percentage.
        group = copies[2:3] * 5
        plain = adventures.loot(group, 1, 12)
        self.assertAlmostEqual(adventures.loot(group, 1, 12, 100, 200), plain * 2 * (1 + 200 * adventures.MASTERY / 1000), delta=4)

    def test_chances(self):
        for land, advised in enumerate(adventures.ADVISED):
            self.assertEqual(adventures.chance(advised, land), adventures.EVEN_CHANCE)
            self.assertEqual(adventures.chance(1, land, -20), adventures.MIN_CHANCE)
            self.assertEqual(adventures.chance(advised * 9, land), adventures.MAX_CHANCE)
        self.assertEqual(list(adventures.ADVISED), sorted(adventures.ADVISED))
        # Neither choice is always right: the risk pays above even chances.
        self.assertEqual(adventures.SAFE_BONUS * 100, adventures.RISKY_BONUS * adventures.EVEN_CHANCE)

    def test_lands_open_with_the_zones(self):
        opened = [adventures.lands_open(won) for won in range(zones.LAST_LEVEL + 1)]
        self.assertEqual(opened[0], 1)
        self.assertEqual(opened[zones.FIGHTS_PER_ZONE - 1:zones.FIGHTS_PER_ZONE + 1], [1, 2])
        self.assertEqual(opened[-1], len(HABITATS))

    def test_tales_fit_their_buttons(self):
        texts = []
        for land, tales in adventures.TALES.items():
            self.assertGreaterEqual(len(tales), 3, land)
            for tale in tales:
                self.assertEqual(tale.text.count("{hero}"), 1, tale.text)
                self.assertLessEqual(max(len(tale.safe), len(tale.risky)), 80)
                texts += [tale.text, tale.won, tale.lost]
        self.assertEqual(len(texts), len(set(texts)))

    def test_best_group_and_land(self):
        copies = [(Rescue(id=i, appeal=3), creature(of_land(land, "rare"))) for i, land in enumerate((0, 0, 1, 1, 1))]
        self.assertEqual({r.id for r, _ in adventures.best_group(copies, 1, 3)}, {2, 3, 4})
        self.assertEqual(adventures.best_land(copies, 7, 3), 1)
        self.assertEqual(adventures.best_land(copies, 6, 3), 0)  # the second one isn't open

    def test_a_copy_away_is_never_sacrificed(self):
        animal = creature(of_land(0, "common"))
        now = int(time.time())
        copies = [Rescue(id=i, appeal=appeal, absorbed=0, team=0, in_reserve=False, away_until=until)
                  for i, appeal, until in ((1, 4, 0), (2, 1, now + 60), (3, 1, None), (4, 1, now - 60))]
        plan = plan_rank(animal, copies, set())
        self.assertEqual([r.id for r in plan.kept], [2])
        self.assertEqual({r.id for r in plan.spent}, {3, 4})


class AdventureTests(support.DatabaseFileTests):
    """A player with five copies (three of the first land, one of the second,
    one sign), three places, and the first zone won."""

    NAMES = (of_land(0, "legendary"), of_land(0, "common"), of_land(0, "rare"), of_land(1, "epic"), "Leo")

    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            session.add_all([
                WorldScope(id=1, guild_id=100, world=2), PlayerWorld(guild_id=100, user_id=USER, current=2, unlocked=2),
                PlayerWorld(guild_id=100, user_id=2, current=2, unlocked=2),
                PlayerState(guild_id=SCOPE, user_id=USER, reserve_slots=2, zone_level=7),
            ])
            pool = {n: Animal(**seed_entry(e)) for n, e in KINDS.items()}
            session.add_all(pool.values())
            await session.flush()
            copies = [Rescue(guild_id=SCOPE, user_id=USER, animal_id=pool[n].id, appeal=3) for n in self.NAMES]
            session.add_all(copies)
            await session.commit()
        self.pool, self.ids = pool, [r.id for r in copies]
        for module in ("camp", "adventure_pages", "fights", "trades", "totems", "economy", "rolls"):
            patcher = patch(f"bot.cogs.{module}.SessionLocal", self.sessions)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("bot.db.SessionLocal", self.sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.author = SimpleNamespace(id=USER, display_name="Kim", mention="<@1>", display_avatar=SimpleNamespace(url="https://a/b.png"))
        self.ctx = SimpleNamespace(author=self.author, guild=SimpleNamespace(id=100), send=AsyncMock(), defer=AsyncMock(), bot=None)

    async def depart(self, ids=None, land=0, hours=12, user=USER):
        async with self.sessions() as session:
            done = await adventures.depart(session, SCOPE, user, land, hours, self.ids[:3] if ids is None else ids)
            if done.failure is None:
                await session.commit()
            return done

    async def come_back(self):
        async with self.sessions() as session:
            self.assertTrue(await adventures.hurry(session, SCOPE, USER))
            await session.commit()

    async def settle(self, risky=False, number=1):
        async with self.sessions() as session:
            row = await adventures.settle(session, SCOPE, USER, number, risky)
            await session.commit()
            return row

    async def row(self) -> Adventure:
        async with self.sessions() as session:
            return await adventures.current(session, SCOPE, USER)

    async def points(self):
        async with self.sessions() as session:
            return await session.scalar(select(PlayerState.points).where(PlayerState.guild_id == SCOPE, PlayerState.user_id == USER))

    async def join_team(self, *ids):
        async with self.sessions() as session:
            for i in ids:
                (await session.get(Rescue, i)).team = FRONT
            await session.commit()

    async def meet(self, name, appeal=4):
        """The group is back, its event settled, having met that creature."""
        await self.depart()
        async with self.sessions() as session:
            row = await adventures.current(session, SCOPE, USER)
            row.encounter_id, row.encounter_appeal = self.pool[name].id, appeal
            await session.commit()
        await self.come_back()
        await self.settle()

    # ------------------------------------------------------------ rules

    async def test_a_departure_settles_everything(self):
        done = await self.depart()
        self.assertIsNone(done.failure)
        row = await self.row()
        self.assertEqual(row.ends_at - row.started_at, 12 * 3600)
        self.assertEqual(adventures.group_ids(row), self.ids[:3])
        self.assertIn(row.hero, self.NAMES[:3])
        async with self.sessions() as session:
            group = await adventures.copies_of(session, SCOPE, USER, self.ids[:3])
            self.assertEqual({r.away_until for r, _ in group}, {row.ends_at})
            self.assertEqual(row.pay, adventures.loot(group, 0, 12))
            self.assertEqual(row.power, sum(power(r, a) for r, a in group))
            self.assertFalse(any(adventures.is_away(r) for r, _ in await adventures.copies_of(session, SCOPE, USER, self.ids[3:])))

    async def test_refused_departures(self):
        for kwargs, failure in (
            ({"land": 2}, "land"), ({"land": -1}, "land"), ({"hours": 5}, "land"), ({"ids": []}, "gone"),
            ({"ids": [self.ids[0], 999]}, "gone"), ({"ids": self.ids[:4]}, "full"), ({"user": 2}, "gone"),
        ):
            self.assertEqual((await self.depart(**kwargs)).failure, failure, kwargs)
        self.assertIsNone(await self.row())
        await self.depart()
        self.assertEqual((await self.depart(ids=self.ids[3:4])).failure, "busy")
        await self.come_back()
        self.assertEqual((await self.depart()).failure, "busy")  # its event first
        await self.settle()
        self.assertIsNone((await self.depart()).failure)
        self.assertEqual((await self.row()).number, 2)

    async def test_a_double_click_leaves_once(self):
        results = await asyncio.gather(*(self.depart() for _ in range(4)))
        self.assertEqual(Counter(r.failure for r in results), {None: 1, "busy": 3})
        self.assertEqual((await self.row()).number, 1)

    async def test_the_loot_is_paid_once(self):
        await self.depart()
        self.assertIsNone(await self.settle())  # still away
        await self.come_back()
        rows = await asyncio.gather(*(self.settle(risky=bool(i % 2)) for i in range(4)))
        [row] = [r for r in rows if r]
        self.assertEqual(await self.points(), row.paid)
        self.assertGreaterEqual(row.paid, row.pay)

    async def test_what_the_event_brings(self):
        for draw, risky, choice, bonus in ((0.99, False, "safe", adventures.SAFE_BONUS), (0.0, True, "won", adventures.RISKY_BONUS),
                                           (0.99, True, "lost", 0)):
            done = await self.depart()
            await self.come_back()
            before = await self.points()
            with patch("bot.adventures.random.random", return_value=draw):
                row = await self.settle(risky, done.adventure.number)
            self.assertEqual((row.choice, row.paid), (choice, adventures.with_bonus(row.pay, bonus)))
            self.assertEqual(await self.points() - before, row.paid)

    async def test_recalled_with_nothing(self):
        await self.depart()
        for expected in (True, False):
            async with self.sessions() as session:
                self.assertEqual(await adventures.recall(session, SCOPE, USER, 1) is not None, expected)
                await session.commit()
        self.assertEqual(await self.points(), 0)
        self.assertIsNone(adventures.met(await self.row()))
        self.assertIsNone(await self.settle())
        self.assertIsNone((await self.depart()).failure)

    async def test_milestones_raise_the_loot(self):
        plain = (await self.depart()).adventure.pay
        async with self.sessions() as session:
            session.add_all(Rescue(guild_id=SCOPE, user_id=USER, animal_id=self.pool[e["name"]].id, appeal=1)
                            for e in ENTRIES if e["zone"] == HABITATS[1] and not e.get("boss"))
            await session.commit()
        await self.come_back()
        await self.settle()
        self.assertAlmostEqual((await self.depart()).adventure.pay, plain * 1.25, delta=1)

    async def test_ranks_raise_the_loot_wherever_they_are(self):
        plain = (await self.depart()).adventure.pay
        async with self.sessions() as session:  # a creature that stays home
            (await session.get(Rescue, self.ids[3])).absorbed = sum(RANK_COSTS["epic"])
            await session.commit()
        self.assertEqual((await self.row()).pay, plain)  # settled at the departure
        await self.come_back()
        await self.settle()
        view = self.camp()
        view.planning = True  # past the result, which stays if a creature was met
        embed = await view.render()
        self.assertIn(f"Maîtrise **{adventures.format_mastery(MAX_RANK - 1)}** ({MAX_RANK - 1} rangs gagnés)", embed.description)
        self.assertAlmostEqual((await self.depart()).adventure.pay, plain * (1 + (MAX_RANK - 1) * adventures.MASTERY / 1000), delta=1)
        # The screen foretells what is paid.
        async with self.sessions() as session:
            row = await adventures.current(session, SCOPE, USER)
            await adventures.recall(session, SCOPE, USER, row.number)
            await session.commit()
        view.group, view.land, view.hours, view.planning = self.ids[:3], 0, 12, True
        shown = next(f.value for f in (await view.render()).fields if f.name == "Au retour")
        self.assertIn(f"**{format_number(row.pay)}**", shown)

    async def test_encounters_live_there_and_are_rare(self):
        met = Counter()
        async with self.sessions() as session:
            status = await get_status(session, SCOPE, USER)
            pool = list(await session.scalars(select(Animal)))
        status.luck_level = 10
        for _ in range(3000):
            if found := adventures._encounter(pool, 1, 12, status):
                animal, appeal = found
                self.assertTrue(adventures.at_home(animal, 1))
                self.assertFalse(animal.boss)
                self.assertIn(animal.rarity, ("rare", "epic", "legendary", "mythic"))
                self.assertIn(appeal, APPEAL)
                met[animal.rarity] += 1
        self.assertAlmostEqual(sum(met.values()) / 3000, adventures.ENCOUNTERS[12] / 100, delta=0.05)
        self.assertGreater(met["rare"] + met["epic"], met["legendary"])

    # ------------------------------------------------------------ the copies away

    async def test_no_fight_while_a_team_member_is_away(self):
        await self.join_team(self.ids[0], self.ids[3])
        await self.depart()
        cog = Fights(None)
        with patch("bot.cogs.fights.zones.fight", AsyncMock()) as fight:
            await cog.fight.callback(cog, self.ctx)
            fight.assert_not_awaited()
        text = self.ctx.send.await_args.args[0]
        self.assertIn(self.NAMES[0], text)
        self.assertNotIn(self.NAMES[3], text)
        self.assertIn("<t:", text)
        view = self.camp()
        await view.open_fight(1)
        embed = await view.render()
        self.assertIn("Pas de combat", str(embed.to_dict()))
        self.assertIn("Combattre", self.buttons(view, disabled=True))
        with patch("bot.cogs.camp.zones.fight", AsyncMock()) as fight:
            await view.fight()  # an old screen, whose button worked
            fight.assert_not_awaited()
        self.assertIn("en aventure", view.notice)
        # The refusals let go of the database's lock.
        await asyncio.wait_for(self.join_team(self.ids[4]), 2)

    async def test_the_team_fights_again(self):
        await self.join_team(self.ids[0])
        cog = Fights(None)

        async def fights():
            with patch("bot.cogs.fights.show_fight", AsyncMock()) as shown:
                await cog.fight.callback(cog, self.ctx)
            return shown.await_count == 1

        self.assertTrue(await fights())
        await self.depart(ids=self.ids[1:3])
        self.assertTrue(await fights())  # the others are away, not the team
        await self.come_back()
        await self.settle()
        await self.depart()
        self.assertFalse(await fights())
        async with self.sessions() as session:  # out of the team, another in
            await teams.remove_from_team(session, SCOPE, USER, lambda a: True, copy_id=self.ids[0])
            await teams.add_to_team(session, SCOPE, USER, lambda a: True, BACK, copy_id=self.ids[3])
            await session.commit()
        self.assertTrue(await fights())
        await self.join_team(self.ids[0])
        self.assertFalse(await fights())
        await self.come_back()
        self.assertTrue(await fights())  # back, even with its event waiting

    async def test_a_copy_away_cannot_be_traded(self):
        await self.depart()
        async with self.sessions() as session:
            result = await execute_trade(session, SCOPE, TradeSide(USER, (self.ids[0],)), TradeSide(2, ()))
            self.assertEqual((result.failure, result.failed_user_id), ("away", USER))
        cog = Trades(None)
        offer = SimpleNamespace(gives=lambda: [self.NAMES[0]], wants=lambda: [])
        member = SimpleNamespace(id=2, bot=False, mention="<@2>")
        await cog.trade.callback(cog, self.ctx, member, offer=offer)
        self.assertIn("en aventure", self.ctx.send.await_args.args[0])
        interaction = SimpleNamespace(guild=SimpleNamespace(id=100), user=self.author, namespace=SimpleNamespace())
        offered = {c.value for c in await cog._give_choices(interaction, "", "give_animal")}
        self.assertEqual(offered, {f"#{i}" for i in self.ids[3:]})
        await self.come_back()
        async with self.sessions() as session:
            result = await execute_trade(session, SCOPE, TradeSide(USER, (self.ids[0],)), TradeSide(2, ()))
            self.assertIsNone(result.failure)

    async def test_reset_calls_it_off(self):
        await self.depart()
        async with self.sessions() as session:
            await reset_player(session, SCOPE, USER)
            await session.commit()
            self.assertEqual(await session.scalar(select(func.max(Rescue.away_until))), 0)
        self.assertIsNone(await self.row())

    # ------------------------------------------------------------ encounters

    async def test_the_creature_met_is_rescued_once(self):
        name = of_land(0, "epic")
        await self.meet(name)
        async with self.sessions() as session:
            session.add(Wish(guild_id=SCOPE, user_id=USER, animal_id=self.pool[name].id))
            await session.commit()
        views = [self.camp() for _ in range(3)]
        await asyncio.gather(*(v._save(1) for v in views))
        self.assertEqual(sum("rejoint ta réserve" in v.notice for v in views), 1)
        self.ctx.send.assert_awaited_once()
        text = self.ctx.send.await_args.args[0]
        self.assertIn(f"a sauvé **{name}**", text)
        self.assertIn("en aventure !", text)
        self.assertIn("Retiré de ta wishlist", text)
        async with self.sessions() as session:
            copies = list(await session.scalars(select(Rescue).where(Rescue.animal_id == self.pool[name].id)))
            self.assertEqual([(r.appeal, r.user_id, r.guild_id) for r in copies], [(4, USER, SCOPE)])
            self.assertEqual((await get_status(session, SCOPE, USER)).claims, 0)
        self.assertIsNone(adventures.met(await self.row()))

    async def test_it_waits_for_a_claim(self):
        await self.meet(of_land(0, "epic"))
        async with self.sessions() as session:  # the only claim is spent
            from bot.economy import consume_claim
            self.assertIsNotNone(await consume_claim(session, SCOPE, USER))
            await session.commit()
        view = self.camp()
        await view._save(1)
        self.assertIn("pas de claim", view.notice)
        self.ctx.send.assert_not_awaited()
        self.assertIsNotNone(adventures.met(await self.row()))  # still there
        embed = await view.render()
        self.assertIn("le prochain arrive dans", str(embed.to_dict()))
        self.assertIn("Sauver (1 claim)", self.buttons(view, disabled=True))
        self.assertIsNone((await self.depart()).failure)  # gone with the next one
        self.assertFalse((await self.row()).encounter_saved)

    async def test_nobody_met_before_the_event(self):
        await self.depart()
        async with self.sessions() as session:
            row = await adventures.current(session, SCOPE, USER)
            row.encounter_id = self.pool[of_land(0, "rare")].id
            await session.commit()
        self.assertIsNone(adventures.met(await self.row()))
        await self.come_back()
        self.assertIsNone(adventures.met(await self.row()))

    # ------------------------------------------------------------ the pages

    def camp(self, page="adventure") -> CampView:
        view = CampView(self.ctx, SCOPE, 2)
        view.page = page
        self.addCleanup(view.stop)
        return view

    def buttons(self, view, disabled=False):
        return [c.label for c in view.children if isinstance(c, discord.ui.Button) and c.disabled == disabled]

    async def click(self, view, label=None, values=None, row=None):
        """Press a button or pick in a menu, as Discord would; the new screen."""
        if label:
            item = next(c for c in view.children if getattr(c, "label", None) == label and not c.disabled)
        else:
            item = next(c for c in view.children if isinstance(c, discord.ui.Select) and c.row == row)
            item._values = [str(v) for v in values]
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=USER), guild_id=100, response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock())
        with patch.object(discord.ui.Select, "values", property(lambda s: s._values)):
            await item.callback(interaction)
        embed = interaction.edit_original_response.await_args.kwargs["embed"]
        self.fits(embed, view)
        return embed

    def picked(self, view, row):
        menu = next(c for c in view.children if isinstance(c, discord.ui.Select) and c.row == row)
        return {int(o.value) for o in menu.options if o.default}

    async def test_from_the_departure_to_the_next(self):
        view = self.camp("home")
        self.assertIn("personne en route", str((await view.render()).to_dict()))
        embed = await self.click(view, "Aventure")
        self.assertEqual(embed.title, "🧭 Partir en aventure")
        embed = await self.click(view, row=2, values=[1])
        self.assertIn("Pics Brisés", embed.description)
        self.assertEqual(self.picked(view, 2), {1})
        await self.click(view, "4 h")
        await self.click(view, row=3, values=self.ids[1:3])
        self.assertEqual(self.picked(view, 3), set(self.ids[1:3]))
        embed = await self.click(view, "Partir")
        self.assertIn("En aventure · ⛰️ Pics Brisés", embed.title)
        row = await self.row()
        self.assertEqual((row.land, row.hours, adventures.group_ids(row)), (HABITATS[1], 4, self.ids[1:3]))
        self.assertIn("retour", str((await self.click(view, "Camp")).to_dict()))
        await self.come_back()
        self.assertIn("revenu", str((await view.render()).to_dict()))
        embed = await self.click(view, "Aventure")
        self.assertIn("revenu", embed.title)
        self.assertIn(row.hero, embed.description)
        embed = await self.click(view, adventures.TALES[row.land][row.tale].safe)
        self.assertIn("Retour d'aventure", embed.title)
        self.assertEqual(await self.points(), adventures.with_bonus(row.pay, adventures.SAFE_BONUS))
        await self.click(view, "Renvoyer le même groupe")
        again = await self.row()
        self.assertEqual((again.number, again.land, again.hours, again.group), (2, row.land, row.hours, row.group))
        await self.click(view, "Rappeler le groupe")
        await self.click(view, "Non")
        await self.click(view, "Rappeler le groupe")
        embed = await self.click(view, "Oui, sans butin")
        self.assertEqual(embed.title, "🧭 Partir en aventure")

    async def test_a_result_is_shown_until_the_player_moves_on(self):
        await self.meet(of_land(0, "mythic"))
        view = self.camp()
        embed = await view.render()
        self.fits(embed, view)
        self.assertIn(of_land(0, "mythic"), str(embed.to_dict()))
        self.assertTrue(embed.image.url.startswith("attachment://"))
        embed = await self.click(view, "Nouvelle aventure")
        self.assertIn("elle s'en ira", str(embed.to_dict()))
        await self.click(view, "Camp")
        await self.click(view, "Aventure")
        embed = await self.click(view, "Sauver (1 claim)")
        self.assertIn("rejoint ta réserve", str(embed.to_dict()))
        self.assertNotIn("Sauver (1 claim)", self.buttons(view) + self.buttons(view, disabled=True))

    async def test_the_team_can_be_left_out(self):
        await self.join_team(*self.ids[:2])
        view = self.camp()
        embed = await view.render()
        self.assertIn("ne pourra pas combattre", str(embed.to_dict()))
        self.assertIn(self.ids[0], self.picked(view, 3))
        embed = await self.click(view, "Sans mon équipe")
        self.assertEqual(self.picked(view, 3), set(self.ids[2:]))
        self.assertNotIn("ne pourra pas combattre", str(embed.to_dict()))
        await self.click(view, "Meilleur groupe")
        self.assertIn(self.ids[0], self.picked(view, 3))

    async def test_many_creatures(self):
        async with self.sessions() as session:
            session.add_all(Rescue(guild_id=SCOPE, user_id=USER, animal_id=a.id, appeal=6) for a in self.pool.values() if not a.boss)
            state = await session.get(PlayerState, (SCOPE, USER))
            state.reserve_slots, state.zone_level = 4, zones.LAST_LEVEL
            await session.commit()
        view = self.camp()
        await view.render()
        first = self.picked(view, 3)
        self.assertEqual(len(first), 5)
        await self.click(view, "Créatures suivantes")
        self.assertEqual(self.picked(view, 3), set())
        menu = next(c for c in view.children if isinstance(c, discord.ui.Select) and c.row == 3)
        added = int(menu.options[0].value)
        embed = await self.click(view, row=3, values=[added])
        self.assertIn("5 places au plus", str(embed.to_dict()))
        self.assertEqual(len(view.group), 5)
        self.assertIn(added, view.group)
        embed = await self.click(view, row=3, values=[])
        self.assertEqual(len(view.group), 4)
        await self.click(view, "Créatures précédentes")
        embed = await self.click(view, row=3, values=[])
        self.assertIn("au moins une créature", str(embed.to_dict()))
        self.assertIn("Partir", self.buttons(view, disabled=True))
        for land in range(len(HABITATS)):
            await self.click(view, row=2, values=[land])

    async def test_every_event_has_its_screen(self):
        await self.depart()
        await self.come_back()
        for land, tales in adventures.TALES.items():
            for i in range(len(tales)):
                async with self.sessions() as session:
                    row = await adventures.current(session, SCOPE, USER)
                    row.land, row.tale = land, i
                    await session.commit()
                view = self.camp()
                self.fits(await view.render(), view)
                self.assertIn(tales[i].risky, self.buttons(view))

    async def test_nobody_to_send(self):
        self.author.id = 2
        view = self.camp()
        view.owner_id = 2
        self.assertIn("Sauve d'abord", (await view.render()).description)

    async def test_the_command(self):
        cog = Camp()
        await cog.adventure.callback(cog, self.ctx)
        sent = self.ctx.send.await_args.kwargs
        self.addCleanup(sent["view"].stop)
        self.assertEqual(sent["embed"].title, "🧭 Partir en aventure")
        self.assertTrue(cog.adventure.hidden)
        async with self.sessions() as session:  # silent in the first world
            (await session.get(PlayerWorld, (100, USER))).current = 1
            await session.commit()
        self.clear_caches()
        self.ctx.send.reset_mock()
        await cog.adventure.callback(cog, self.ctx)
        self.ctx.send.assert_not_awaited()

    async def test_other_screens(self):
        cog = Totems(None)
        for command, args in ((cog.totem, {}), (cog.totem_add, {"animal": self.NAMES[0]}), (cog.totem_remove, {"animal": "x"})):
            await command.callback(cog, self.ctx, **args)
            self.assertIn("adventure", self.ctx.send.await_args.args[0])
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count(Rescue.id)).where(Rescue.in_reserve)), 0)
            text = str(shop_embed(await get_status(session, SCOPE, USER)).to_dict())
        self.assertNotIn("totem", text)
        self.assertIn("en aventure", text)
        await self.depart()
        shop = Economy(None)
        await shop.balance.callback(shop, self.ctx)
        self.assertIn("Aventure : 🌿 Forêt Murmurante, retour <t:", self.ctx.send.await_args.args[0])
        self.assertNotIn("otem", self.ctx.send.await_args.args[0])
        async with self.sessions() as session:
            rows = [(a, r) for r, a in await adventures.copies_of(session, SCOPE, USER)]
        text = str(reserve_pages(rows, self.author)[0].to_dict())
        self.assertEqual(text.count("🧭"), 3)
        embed = discord.Embed()
        add_copies_field(embed, self.pool[self.NAMES[0]], [(3, True), (2, False)])
        self.assertIn("en aventure · 🧭 en route", embed.fields[0].value)
        self.assertNotIn("totem", embed.fields[0].value)

    def test_the_pages_belong_to_the_menu(self):
        self.assertTrue(issubclass(CampView, AdventurePages))


if __name__ == "__main__":
    unittest.main()
