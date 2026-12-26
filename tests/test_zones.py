"""The zones (bot/zones.py): their list, the progress, the rewards, and
fights launched at the same time."""
import asyncio
import json
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from support import DatabaseFileTests  # first: it sets the environment

from sqlalchemy import func, select

import bot
from bot import teams, worlds, zones
from bot.cogs import fights as fights_cog
from bot.cogs.fight_display import STYLES, Scene
from bot.combat import FRONT, simulate, team_fighter
from bot.economy import get_status
from bot.models import Animal, Item, Rescue
from bot.stats import STAT_BASE, give_stats

GUILD = 100
POOL = {a["scientific_name"]: a for a in json.loads(Path(bot.__file__).with_name("data").joinpath("animals.json").read_text())
        if a.get("world") == 2}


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
        self.assertEqual(zones.enemies_text(15, animals), "Phacops ×3")
        self.assertIn("👑 Megatherium", zones.enemies_text(28, animals))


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
                give_stats(copy, mine)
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
            return (*await zones.progress(session, scope, user), (await get_status(session, scope, user)).points, items)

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

    async def test_losing_costs_nothing(self):
        await self.place(3)
        with settled(False):
            for level in (4, 2):
                outcome = await self.fight(level)
                self.assertEqual((outcome.result.won, outcome.berries, outcome.items, outcome.first), (False, 0, [], False))
        self.assertEqual(await self.state(), (3, 3, 0, 0))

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

        async def play(ctx, outcome, style=None):
            played.append((outcome, style))

        async with self.sessions() as session:
            await worlds.move_to(session, GUILD, 1, world)
        cog = fights_cog.Fights(None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=GUILD), send=send, author=SimpleNamespace(id=1, display_name="P"))
        with patch.object(fights_cog, "SessionLocal", self.sessions), patch.object(fights_cog, "play_fight", play):
            await getattr(cog, name).callback(cog, ctx, *arguments)
        return sent, played

    async def test_fight_command(self):
        await self.place(9)
        with settled(True):
            _, [(outcome, style)] = await self.command("fight")
            self.assertEqual((outcome.level, style), (10, None))
            _, [(outcome, style)] = await self.command("fight", "b", "1-3")
            self.assertEqual((outcome.level, style), (3, STYLES["b"]))
        for words, answer in ((("5-1",), "verrouillé"), (("9-9",), "Combats : de"), (("zzz",), "Animations")):
            [text], played = await self.command("fight", *words)
            self.assertIn(answer, text)
            self.assertEqual(played, [])

    async def test_one_fight_at_a_time(self):
        ctx = SimpleNamespace(guild=SimpleNamespace(id=GUILD), author=SimpleNamespace(id=1))
        with fights_cog.one_fight(ctx) as free:
            self.assertTrue(free)
            [text], played = await self.command("fight")
            self.assertIn("pas fini", text)
            self.assertEqual(played, [])
        _, played = await self.command("fight")
        self.assertEqual(len(played), 1)

    async def test_zones_command(self):
        await self.place(9)
        [embed], _ = await self.command("zones")
        self.assertIn("Zone 2/7", embed.title)
        self.assertEqual([embed.description.count(m) for m in ("✅", "⚔️", "🔒")], [2, 1, 4])
        [embed], _ = await self.command("zones", 5)
        self.assertIn("???", embed.title)
        [text], _ = await self.command("zones", 8)
        self.assertIn("7 zones", text)

    async def test_silent_in_the_first_world(self):
        for name, *arguments in (("zones",), ("fight",), ("fight", "9-9")):
            self.assertEqual(await self.command(name, *arguments, world=1), ([], []))


class DisplayTests(unittest.TestCase):
    """Every animation of every fight stays within Discord's limits."""

    def test_limits(self):
        animals = {n: Animal(name=a["name"], scientific_name=n, rarity="legendary", world=2, taxa="|Biota|")
                   for n, a in POOL.items()}
        for level in range(1, zones.LAST_LEVEL + 1):
            team = []
            for name in list(animals)[level * 5:level * 5 + 5]:
                copy = Rescue(appeal=6)
                give_stats(copy, animals[name])
                team.append(team_fighter(copy, animals[name], FRONT))
            result = simulate(team, zones.enemies_of(level, animals))
            for style in STYLES.values():
                scene = Scene("Combat", fights_cog.ZONE_COLOR, "Aucun", result.initial_team_hp,
                              [e.max_hp for e in result.enemies], "Début")
                last = result.rounds[-1]
                lines = fights_cog.result_lines(zones.FightOutcome(level, result, first=True))
                frames = [*style.frames(result, scene),
                          style.final(result, scene, last.team_hp, last.enemy_hp, lines, fights_cog.ZONE_COLOR)]
                for frame in frames:
                    with self.subTest(level=level, style=style.key):
                        self.assertLessEqual(len(frame), 6000)
                        self.assertLessEqual(len(frame.description or ""), 4096)
                        self.assertLessEqual(len(frame.fields), 25)
                        self.assertTrue(all(0 < len(f.value) <= 1024 for f in frame.fields))


if __name__ == "__main__":
    unittest.main()
