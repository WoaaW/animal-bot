"""The zones (bot/zones.py): their list, the progress, the rewards, and
fights launched at the same time."""
import asyncio
import unittest
from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from support import DatabaseFileTests  # first: it sets the environment

from sqlalchemy import func, select

from bot import teams, worlds, zones
from bot.bestiary import ENTRIES, HABITATS
from bot.cogs import fights as fights_cog
from bot.cogs.fight_display import Scene, round_pages, summary_embed
from bot.combat import BACK, FRONT, MAX_ENEMY_ROW, simulate, team_fighter
from bot.economy import get_status
from bot.models import Animal, Item, Rescue
from bot.stats import STAT_BASE

GUILD = 100
POOL = {e["name"]: e for e in ENTRIES}


def settled(won):
    """The real fight, its end decided beforehand."""
    def play(team, enemies, rng=None):
        for e in enemies:
            e.hp = e.max_hp = 1 if won else 10**9
            e.dodge = 0
            e.damage_mult = 0.01  # a lone animal must survive to the end
        return simulate(team, enemies, rng)

    return patch.object(zones, "simulate", play)


class ListTests(unittest.TestCase):
    def test_the_animals(self):
        bosses = [z.boss for z in zones.ZONES]
        self.assertEqual(len(set(bosses)), 7)
        for level in range(1, zones.LAST_LEVEL + 1):
            for name in zones.fight_of(level).enemies:
                self.assertIn(name, POOL, zones.code(level))
                if not zones.is_boss(level):
                    self.assertFalse(POOL[name].get("boss"), f"{zones.code(level)}: {name} can't be rolled")
            if zones.is_boss(level):
                self.assertTrue(POOL[zones.zone_of(level).boss].get("boss"))
        # Each zone is one of the creatures', with only its own inside.
        for zone, key in zip(zones.ZONES, HABITATS, strict=True):
            self.assertEqual({POOL[n]["zone"] for f in zone.fights for n in f.enemies}, {key}, zone.name)
        # No boss comes back in another fight.
        used = Counter(n for z in zones.ZONES for f in z.fights for n in f.enemies if POOL[n].get("boss"))
        self.assertEqual(set(used.values()), {1})

    def test_the_numbers_of_levels(self):
        self.assertEqual(zones.LAST_LEVEL, 49)
        for level in range(1, 50):
            self.assertEqual(zones.level_of(*zones.place(level)), level)
            self.assertEqual(zones.parse_level(zones.code(level)), level)
        self.assertEqual((zones.code(1), zones.code(7), zones.code(8), zones.code(49)), ("1-1", "1-7", "2-1", "7-7"))
        self.assertEqual([zones.parse_level(t) for t in ("3.2", "3 2", "8-1", "1-8", "0-1", "1-0", "3", "", "1-2-3")],
                         [16, 16] + [None] * 7)

    def test_enemies(self):
        animals = {n: Animal(name=n, scientific_name=n, rarity=a.get("rarity"), world=2, taxa="|Biota|")
                   for n, a in POOL.items()}
        for a in animals.values():
            a.rarity = a.rarity if a.rarity in STAT_BASE else "common"
        for level in range(1, 50):
            made = zones.enemies_of(level, animals)
            self.assertEqual(len({e.name for e in made}), len(made))
            self.assertEqual([e.boss for e in made].count(True), zones.is_boss(level))
            own = zones.fight_of(level)
            self.assertEqual([e.row for e in made], [FRONT] * len(own.front) + [BACK] * len(own.back))
            self.assertLessEqual(max(len(own.front), len(own.back)), MAX_ENEMY_ROW)
        self.assertEqual(zones.enemies_text(15, animals), "Pinchling ×3")
        self.assertEqual(zones.enemies_text(28, animals), "Sickle Mantis, derrière : 👑 Tremorak")


class ProgressTests(DatabaseFileTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            self.scope = await worlds.scope_for_world(session, GUILD, 2)
            self.other = await worlds.scope_for_world(session, GUILD + 1, 2)
            names = {n for z in zones.ZONES for f in z.fights for n in f.enemies}
            session.add_all(Animal(name=n, scientific_name=n, world=2, rarity="common") for n in names)
            mine = Animal(name="Mine", scientific_name="Mine", world=2, rarity="common")
            session.add(mine)
            await session.flush()
            for scope, user in ((self.scope, 1), (self.scope, 2), (self.other, 1)):
                copy = Rescue(guild_id=scope, user_id=user, animal_id=mine.id, appeal=3, team=FRONT)
                session.add(copy)
            await session.commit()

    async def fight(self, level, user=1):
        async with self.sessions() as session:
            team = await teams.fighting_team(session, self.scope, user)
            return await zones.fight(session, self.scope, user, team, level)

    async def state(self, user=1, scope=None):
        async with self.sessions() as session:
            scope = scope or self.scope
            items = await session.scalar(select(func.count(Item.id)).where(Item.guild_id == scope, Item.user_id == user))
            won, replays, _ = await zones.progress(session, scope, user)
            return won, replays, (await get_status(session, scope, user)).points, items

    async def tries(self, user=1):
        async with self.sessions() as session:
            return (await zones.progress(session, self.scope, user)).tries

    async def place(self, won):
        async with self.sessions() as session:
            await zones.set_progress(session, self.scope, 1, won)
            await session.commit()

    async def test_first_wins_then_replays(self):
        pay = zones.ZONES[0].berries
        with settled(True):
            outcome = await self.fight(1)
            self.assertEqual((outcome.first, outcome.berries, len(outcome.items)), (True, pay, 1))
            self.assertEqual(await self.state(), (1, 3, pay, 1))
            for left in (2, 1, 0):
                outcome = await self.fight(1)
                self.assertEqual((outcome.first, outcome.berries, len(outcome.items), outcome.replays_left),
                                 (False, pay // 2, 1, left))
            outcome = await self.fight(1)  # won, but nothing more today
            self.assertEqual((outcome.result.won, outcome.berries, outcome.items), (True, 0, []))
            # A new level still pays.
            self.assertTrue((await self.fight(2)).items)
            self.assertEqual(await self.state(), (2, 0, pay * 2 + 3 * (pay // 2), 5))
            with patch.object(zones, "today", return_value=zones.today() + 1):
                self.assertEqual((await self.state())[1], 3)
                self.assertEqual((await self.fight(1)).replays_left, 2)

    async def test_losing_only_costs_a_try(self):
        await self.place(3)
        with settled(False):
            for level, left in ((4, zones.DAILY_TRIES - 1), (2, None)):
                outcome = await self.fight(level)
                self.assertEqual((outcome.result.won, outcome.berries, outcome.items, outcome.first, outcome.tries_left),
                                 (False, 0, [], False, left))
        self.assertEqual(await self.state(), (3, 3, 0, 0))
        self.assertEqual(await self.tries(), zones.DAILY_TRIES - 1)  # none for the level already won

    async def test_the_next_level_closes_until_tomorrow(self):
        await self.place(3)
        with settled(False):
            self.assertEqual([(await self.fight(4)).tries_left for _ in range(zones.DAILY_TRIES)],
                             list(reversed(range(zones.DAILY_TRIES))))
            self.assertIsNone(await self.fight(4))
            self.assertIsNotNone(await self.fight(3))  # the others stay open, and lost as often as wanted
            self.assertEqual((await self.tries(), await self.tries(user=2)), (0, zones.DAILY_TRIES))
        with settled(True):
            self.assertIsNone(await self.fight(4))
            self.assertEqual(len((await self.fight(3)).items), 1)
            self.assertEqual((await self.state())[0], 3)
            with patch.object(zones, "today", return_value=zones.today() + 1):
                self.assertEqual(await self.tries(), zones.DAILY_TRIES)
                self.assertTrue((await self.fight(4)).first)

    async def test_yesterdays_defeats_are_forgotten(self):
        with settled(False):
            await self.fight(1)
            await self.fight(1)
            with patch.object(zones, "today", return_value=zones.today() + 1):
                self.assertEqual((await self.fight(1)).tries_left, zones.DAILY_TRIES - 1)

    async def test_a_win_opens_the_next_level_with_all_its_tries(self):
        with settled(False):
            for _ in range(zones.DAILY_TRIES - 1):
                await self.fight(1)
        with settled(True):
            outcome = await self.fight(1)
            self.assertEqual((outcome.first, outcome.tries_left), (True, None))
            self.assertEqual(await self.tries(), zones.DAILY_TRIES)
        with settled(False):
            self.assertEqual((await self.fight(2)).tries_left, zones.DAILY_TRIES - 1)
        with settled(True):  # winning again an old one doesn't
            await self.fight(1)
        self.assertEqual(await self.tries(), zones.DAILY_TRIES - 1)
        await self.place(1)  # /admin zone does
        self.assertEqual(await self.tries(), zones.DAILY_TRIES)

    async def test_simultaneous_defeats_stop_at_the_limit(self):
        with settled(False):
            outcomes = await asyncio.gather(*(self.fight(1) for _ in range(zones.DAILY_TRIES + 3)))
        played = [o.tries_left for o in outcomes if o]
        self.assertEqual(sorted(played), list(range(zones.DAILY_TRIES)))
        self.assertEqual(await self.tries(), 0)

    def test_tomorrow_is_midnight_in_belgium(self):
        for now, midnight in (((2027, 1, 1, 23, 59), (2027, 1, 2)), ((2027, 1, 2, 0, 0), (2027, 1, 3)),
                              ((2027, 3, 28, 1, 30), (2027, 3, 29)), ((2027, 10, 31, 12, 0), (2027, 11, 1))):  # clock changes
            with patch.object(zones, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(*now, tzinfo=zones.SPECIAL_ROLL_TZ)
                clock.combine = datetime.combine
                self.assertEqual(datetime.fromtimestamp(zones.tomorrow(), zones.SPECIAL_ROLL_TZ).replace(tzinfo=None), datetime(*midnight))

    async def test_only_up_to_the_next_level(self):
        with settled(True):
            for level in (0, 2, 7, 49, 50):
                self.assertIsNone(await self.fight(level))
            self.assertEqual(await self.state(), (0, 3, 0, 0))
            await self.place(48)
            outcome = await self.fight(49)
            self.assertTrue(outcome.first)
            self.assertIsNone(await self.fight(50))
            self.assertFalse((await self.fight(49)).first)

    async def test_a_boss_pays_more(self):
        await self.place(6)
        with settled(True):
            outcome = await self.fight(7)
        self.assertEqual((outcome.berries, len(outcome.items)), (2 * zones.ZONES[0].berries, 2))

    async def test_players_and_servers_apart(self):
        with settled(True):
            await self.fight(1)
        self.assertEqual((await self.state(user=2))[0], 0)
        self.assertEqual((await self.state(scope=self.other))[0], 0)

    async def test_items_come_from_the_zones_rarities(self):
        for number, zone in enumerate(zones.ZONES):
            self.assertLessEqual({zones.drop_rarity(zone) for _ in range(300)}, set(zone.drops))
            self.assertEqual("mythic" in zone.drops, number >= 5)

    # ------------------------------------------------------------ at the same time

    async def test_the_same_first_win_is_paid_once(self):
        with settled(True):
            outcomes = await asyncio.gather(*(self.fight(1) for _ in range(6)))
        self.assertEqual(sum(o.first for o in outcomes), 1)
        self.assertEqual(sum(bool(o.items) for o in outcomes), 1 + zones.REPLAY_WINS)
        pay = zones.ZONES[0].berries
        self.assertEqual(await self.state(), (1, 0, pay + 3 * (pay // 2), 4))

    async def test_two_players_do_not_disturb_each_other(self):
        with settled(True):
            await asyncio.gather(*(self.fight(1, user=u) for u in (1, 2)))
        self.assertEqual([(await self.state(user=u))[0] for u in (1, 2)], [1, 1])

    # ------------------------------------------------------------ commands

    async def command(self, name, *arguments, world=2):
        sent, played = [], []

        async def send(content=None, embed=None, **kwargs):
            sent.append(embed or content)

        async def play(ctx, outcome):
            played.append(outcome)

        async with self.sessions() as session:
            await worlds.move_to(session, GUILD, 1, world)
        cog = fights_cog.Fights(None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=GUILD), send=send, author=SimpleNamespace(id=1, display_name="P"))
        with patch.object(fights_cog, "SessionLocal", self.sessions), patch.object(fights_cog, "show_fight", play):
            await getattr(cog, name).callback(cog, ctx, **({"target": arguments[0]} if name == "fight" and arguments else {"number": arguments[0]} if arguments else {}))
        return sent, played

    async def test_fight_command(self):
        await self.place(9)
        with settled(True):
            for words, level in (((), 10), (("1-3",), 3), (("2 1",), 8)):
                _, [outcome] = await self.command("fight", *words)
                self.assertEqual(outcome.level, level)
        for word, answer in (("5-1", "verrouillé"), ("9-9", "Combats : de"), ("zzz", "Combats : de")):
            [text], played = await self.command("fight", word)
            self.assertIn(answer, text)
            self.assertEqual(played, [])

    async def test_a_closed_fight_is_explained(self):
        await self.place(9)
        with settled(False):
            outcomes = [(await self.command("fight"))[1][0] for _ in range(zones.DAILY_TRIES)]
            told = [fights_cog.result_lines(o)[1] for o in outcomes]
            self.assertIn("**2 essais**", told[0])
            self.assertIn("**1 essai**", told[1])
            self.assertIn("dernier essai", told[2])
            for words in ((), ("2-3",)):
                [text], played = await self.command("fight", *words)
                self.assertEqual(played, [])
                self.assertIn("essais du jour sur le combat 2-3", text)
                self.assertRegex(text, r"<t:\d+:R>")
            [text], _ = await self.command("fight", "2-4")
            self.assertIn("verrouillé", text)
            _, [outcome] = await self.command("fight", "1-1")
            self.assertIn("ne coûte rien", fights_cog.result_lines(outcome)[1])
        [embed], _ = await self.command("zones")
        self.assertEqual([embed.description.count(m) for m in ("✅", "⚔️", "⏳", "🔒")], [2, 0, 1, 4])
        self.assertRegex(embed.description, r"rouvre <t:\d+:R>")

    async def test_zones_command(self):
        await self.place(9)
        [embed], _ = await self.command("zones")
        self.assertIn("Zone 2/7", embed.title)
        self.assertEqual([embed.description.count(m) for m in ("✅", "⚔️", "🔒", "3/3 essais")], [2, 1, 4, 1])
        [embed], _ = await self.command("zones", 5)
        self.assertIn("???", embed.title)
        [text], _ = await self.command("zones", 8)
        self.assertIn("7 zones", text)

    async def test_silent_in_the_first_world(self):
        for name, *arguments in (("zones",), ("fight",), ("fight", "9-9")):
            self.assertEqual(await self.command(name, *arguments, world=1), ([], []))


class DisplayTests(unittest.TestCase):
    """The account of every fight stays within Discord's limits."""

    def test_limits(self):
        animals = {n: Animal(name=a["name"], scientific_name=n, rarity="legendary", world=2, taxa="|Biota|")
                   for n, a in POOL.items()}
        for level in range(1, zones.LAST_LEVEL + 1):
            team = []
            for name in list(animals)[level * 5:level * 5 + 5]:
                copy = Rescue(appeal=6)
                team.append(team_fighter(copy, animals[name], FRONT))
            result = simulate(team, zones.enemies_of(level, animals))
            scene = Scene("Combat", fights_cog.ZONE_COLOR, "Aucun",
                          fights_cog.result_lines(zones.FightOutcome(level, result, first=True)))
            for page in [*round_pages(result, scene), summary_embed(result, scene)]:
                with self.subTest(level=level, page=page.title):
                    self.assertLessEqual(len(page), 6000)
                    self.assertLessEqual(len(page.description), 4096)
                    self.assertLessEqual(len(page.fields), 25)
                    self.assertTrue(all(0 < len(f.value) <= 1024 for f in page.fields))


if __name__ == "__main__":
    unittest.main()
