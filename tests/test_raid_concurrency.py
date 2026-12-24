"""Raid attacks made at the same time, each on its own connection to a real
database file (an in-memory one would share a single connection, so nothing
would ever overlap). The real fight engine runs; only the timing is forced:
`together` holds every attack until all of them have read the boss, the worst
case, instead of hoping for an unlucky overlap."""
import asyncio
import os
import tempfile
import unittest
from collections import Counter
from unittest.mock import patch

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot import raids, worlds
from bot.combat import BACK, FRONT
from bot.economy import add_points
from bot.models import Animal, Base, Item, PlayerState, RaidAttack, RaidBoss, Rescue, WorldScope
from bot.stats import give_stats

GUILD = 100
PLAYERS = range(1, 9)
HUGE = 10**8  # a pool no attack can empty


def together(count: int):
    """todays_raid, but nobody gets its answer before `count` callers have it."""
    real, arrived, everyone = raids.todays_raid, 0, asyncio.Event()

    async def todays_raid(session, scope):
        nonlocal arrived
        found = await real(session, scope)
        arrived += 1
        if arrived >= count:
            everyone.set()
        await asyncio.wait_for(everyone.wait(), 10)
        return found

    return patch.object(raids, "todays_raid", todays_raid)


class RaidConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{self.folder.name}/raid.db")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.clear_caches()
        # The developer's own .env must not change the rules tested.
        for name, value in (("RAID_REPEAT", False), ("RAID_BOSS_RARITY", None)):
            patcher = patch.object(raids, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.sessions() as session:
            self.boss = Animal(name="Boss", scientific_name="Boss", world=2, rarity="legendary", boss=True)
            self.fighter = Animal(name="Fighter", scientific_name="Fighter", world=2, rarity="legendary")
            session.add_all([self.boss, self.fighter])
            await session.flush()
            self.scope = await self.new_scope(session, GUILD)
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.folder.cleanup()
        self.clear_caches()

    def clear_caches(self):
        for cache in (worlds._scopes, worlds._worlds, worlds._current):
            cache.clear()

    async def new_scope(self, session, guild: int) -> int:
        """A guild's second world, with every player and their team of three."""
        scope = await worlds.scope_for_world(session, guild, 2)
        for user in PLAYERS:
            await add_points(session, scope, user, 0)
            for row in (FRONT, FRONT, BACK):
                copy = Rescue(guild_id=scope, user_id=user, animal_id=self.fighter.id, appeal=3, team=row)
                give_stats(copy, self.fighter)
                session.add(copy)
        return scope

    async def raid(self, max_hp: int, scope: int | None = None) -> int:
        async with self.sessions() as session:
            raid = RaidBoss(
                guild_id=scope or self.scope, day=raids.raid_day().toordinal(), animal_id=self.boss.id, max_hp=max_hp
            )
            session.add(raid)
            await session.commit()
            return raid.id

    async def attack(self, user: int, scope: int | None = None):
        scope = scope or self.scope
        async with self.sessions() as session:
            rows = await session.execute(
                select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
                .where(Rescue.guild_id == scope, Rescue.user_id == user, Rescue.team > 0).order_by(Rescue.team)
            )
            return await raids.attack(session, scope, user, [(r, a, []) for r, a in rows])

    async def attack_together(self, users):
        users = list(users)
        with together(len(users)):
            return await asyncio.gather(*(self.attack(u) for u in users))

    async def state(self, raid_id: int, scope: int | None = None):
        """The raid, its attacks, and each player's item count and berries."""
        scope = scope or self.scope
        async with self.sessions() as session:
            raid = await session.get(RaidBoss, raid_id)
            attacks = {
                a.user_id: a for a in await session.scalars(select(RaidAttack).where(RaidAttack.raid_id == raid_id))
            }
            items = Counter(await session.scalars(select(Item.user_id).where(Item.guild_id == scope)))
            players = await session.execute(
                select(PlayerState.user_id, PlayerState.points).where(PlayerState.guild_id == scope)
            )
            berries = {user: points for user, points in players}
        return raid, attacks, items, berries

    async def typical_damage(self) -> int:
        """What one attack deals, to size a pool that several must empty."""
        await self.raid(HUGE)
        damage = (await self.attack(1)).result.damage
        async with self.sessions() as session:
            for table in (RaidAttack, RaidBoss, Item):
                await session.execute(table.__table__.delete())
            await session.execute(PlayerState.__table__.update().values(points=0))
            await session.commit()
        self.assertGreater(damage, 0)
        return damage

    async def test_no_damage_is_lost(self):
        raid_id = await self.raid(HUGE)
        outcomes = await self.attack_together(PLAYERS)
        raid, attacks, items, berries = await self.state(raid_id)

        self.assertEqual(raid.damage, sum(o.result.damage for o in outcomes))
        self.assertIsNone(raid.killed_at)
        for user, outcome in zip(PLAYERS, outcomes):
            self.assertEqual(attacks[user].damage, outcome.result.damage)
            self.assertFalse(attacks[user].bonus)
            self.assertEqual(items[user], 1)
            self.assertEqual(berries[user], outcome.berries)
        # What the players are shown follows on: each attack starts from the
        # hit points the previous one left.
        order = sorted(outcomes, key=lambda o: -o.hp_before)
        self.assertEqual(order[0].hp_before, HUGE)
        for previous, following in zip(order, order[1:]):
            self.assertEqual(following.hp_before, previous.hp_after)

    async def test_boss_falls_once_and_pays_everyone_once(self):
        max_hp = int(await self.typical_damage() * 3.5)
        raid_id = await self.raid(max_hp)
        outcomes = await self.attack_together(PLAYERS)
        raid, attacks, items, berries = await self.state(raid_id)

        self.assertEqual(raid.damage, max_hp)  # never past the pool
        self.assertIsNotNone(raid.killed_at)
        self.assertEqual(sum(o.killed for o in outcomes), 1)
        # Some came before the fall and some after: both cases are covered.
        self.assertTrue(any(o.hp_after for o in outcomes))
        self.assertTrue(any(o.hp_before == 0 for o in outcomes))
        bonus = raids.kill_berries(self.boss.rarity)
        for user, outcome in zip(PLAYERS, outcomes):
            # The whole attack counts for its author, even past the pool's end.
            self.assertEqual(attacks[user].damage, outcome.result.damage)
            self.assertTrue(attacks[user].bonus)
            self.assertEqual(items[user], 2)
            self.assertEqual(berries[user], outcome.berries + bonus)
        # Each player is told about the bonus once, by one attack only.
        told = Counter(u for o in outcomes for u in o.bonus_users)
        told.update(u for u, o in zip(PLAYERS, outcomes) if o.kill_berries)
        self.assertEqual(told, Counter(PLAYERS))

    async def test_a_player_attacks_only_once(self):
        raid_id = await self.raid(HUGE)
        outcomes = [o for o in await self.attack_together([1] * 8) if o is not None]
        raid, attacks, items, berries = await self.state(raid_id)

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(raid.damage, outcomes[0].result.damage)
        self.assertEqual(attacks[1].damage, outcomes[0].result.damage)
        self.assertEqual(items[1], 1)
        self.assertEqual(berries[1], outcomes[0].berries)

    async def test_repeated_attacks_get_the_bonus_once(self):
        # RAID_REPEAT, the test bot's setting.
        raid_id = await self.raid(int(await self.typical_damage() * 3.5))
        with patch.object(raids, "RAID_REPEAT", True):
            outcomes = await self.attack_together([1] * 8)
        raid, attacks, items, berries = await self.state(raid_id)

        self.assertEqual(raid.damage, raid.max_hp)
        self.assertEqual(attacks[1].damage, sum(o.result.damage for o in outcomes))
        self.assertEqual(items[1], 8 + 1)
        self.assertEqual(berries[1], sum(o.berries for o in outcomes) + raids.kill_berries(self.boss.rarity))

    async def test_first_look_creates_one_boss(self):
        async def look():
            async with self.sessions() as session:
                raid, _ = await raids.todays_raid(session, self.scope)
                return raid.id

        ids = await asyncio.gather(*(look() for _ in range(8)))
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(RaidBoss)), 1)
        self.assertEqual(len(set(ids)), 1)

    async def test_a_failed_attack_leaves_no_trace(self):
        # One crashes after the fight, while holding the lock: it must
        # neither count, nor cost its player the day, nor block the others.
        raid_id = await self.raid(HUGE)
        real = raids.give_item

        async def failing(session, scope, user_id, *args, **kwargs):
            if user_id == 1:
                raise RuntimeError("crash")
            return await real(session, scope, user_id, *args, **kwargs)

        with patch.object(raids, "give_item", failing), together(8):
            results = await asyncio.gather(*(self.attack(u) for u in PLAYERS), return_exceptions=True)
        self.assertIsInstance(results[0], RuntimeError)
        raid, attacks, items, berries = await self.state(raid_id)
        self.assertEqual(raid.damage, sum(o.result.damage for o in results[1:]))
        self.assertNotIn(1, attacks)
        self.assertEqual((items[1], berries[1]), (0, 0))
        self.assertIsNotNone(await self.attack(1))

    async def test_other_berries_earned_meanwhile_are_kept(self):
        await self.raid(HUGE)

        async def earn():
            async with self.sessions() as session:
                await add_points(session, self.scope, 1, 10)
                await session.commit()

        outcome, *_ = await asyncio.gather(self.attack(1), *(earn() for _ in range(10)))
        async with self.sessions() as session:
            points = await session.scalar(
                select(PlayerState.points).where(PlayerState.guild_id == self.scope, PlayerState.user_id == 1)
            )
        self.assertEqual(points, outcome.berries + 100)

    async def test_guilds_do_not_share_their_raid(self):
        async with self.sessions() as session:
            other = await self.new_scope(session, GUILD + 1)
            await session.commit()
        here, there = await self.raid(HUGE), await self.raid(HUGE, other)
        with together(8):
            outcomes = await asyncio.gather(
                *(self.attack(u, s) for s in (self.scope, other) for u in range(1, 5))
            )
        for raid_id, scope, own in ((here, self.scope, outcomes[:4]), (there, other, outcomes[4:])):
            raid, attacks, items, _ = await self.state(raid_id, scope)
            self.assertEqual(raid.damage, sum(o.result.damage for o in own))
            self.assertEqual((len(attacks), items.total()), (4, 4))


if __name__ == "__main__":
    unittest.main()
