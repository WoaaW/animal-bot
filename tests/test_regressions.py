"""Regression tests; no Discord connection or production database required."""
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DISCORD_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot import dinosaurs, worlds
from bot.cogs.raids import _fitting
from bot.combat import BACK, MAX_BACK
from bot.economy import _give_rescue, hatch_fossils
from bot.items import equip
from bot.models import Animal, Base, Item, PlayerState, Rescue, WorldScope


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        worlds._scopes.clear()
        worlds._worlds.clear()
        worlds._current.clear()

    async def asyncTearDown(self):
        await self.engine.dispose()
        worlds._scopes.clear()
        worlds._worlds.clear()
        worlds._current.clear()

    async def animal(self, session, name, world=1, rarity="dinosaur"):
        animal = Animal(name=name, scientific_name=name, world=world, rarity=rarity)
        session.add(animal)
        await session.flush()
        return animal

    async def test_unlock_survives_trade_without_world_command(self):
        async with self.sessions() as session:
            rex = await self.animal(session, dinosaurs.TREX)
            rescue = Rescue(guild_id=100, user_id=1, animal_id=rex.id, appeal=3)
            session.add(rescue)
            await session.commit()
            self.assertIsNone(await _give_rescue(session, 100, rescue.id, 1, 2))
            await session.commit()
        async with self.sessions() as session:
            self.assertEqual(await worlds.unlocked_worlds(session, 100, 1), 2)
            self.assertEqual(await worlds.unlocked_worlds(session, 100, 2), 2)
            self.assertEqual(await worlds.unlocked_worlds(session, 101, 1), 1)

    async def test_key_unlock_is_transactional(self):
        async with self.sessions() as session:
            await worlds.record_key_acquisition(session, 100, 1, dinosaurs.TREX)
            await session.rollback()
            self.assertEqual(await worlds.unlocked_worlds(session, 100, 1), 1)

    async def test_equipment_cannot_target_another_owner_or_world(self):
        async with self.sessions() as session:
            animal = await self.animal(session, "Apatosaurus", world=2)
            own = Rescue(guild_id=-1, user_id=1, animal_id=animal.id, appeal=3)
            other = Rescue(guild_id=-1, user_id=2, animal_id=animal.id, appeal=3)
            foreign = Rescue(guild_id=-2, user_id=1, animal_id=animal.id, appeal=3)
            item = Item(guild_id=-1, user_id=1, kind="silex", rarity="common")
            session.add_all([own, other, foreign, item])
            await session.flush()
            self.assertFalse(await equip(session, -1, 1, item.id, other.id))
            self.assertFalse(await equip(session, -1, 1, item.id, foreign.id))
            self.assertFalse(await equip(session, -1, 1, item.id, 99999))
            self.assertTrue(await equip(session, -1, 1, item.id, own.id))
            await session.commit()
            await session.refresh(item)
            self.assertEqual(item.rescue_id, own.id)

    async def test_empty_fossil_pool_preserves_fragments(self):
        async with self.sessions() as session:
            session.add(WorldScope(id=1, guild_id=100, world=2))
            session.add(PlayerState(guild_id=-1, user_id=1, fossils=10))
            await self.animal(session, dinosaurs.DINO_GROUPS[0].species[0])
            await session.commit()
            self.assertIsNone(await hatch_fossils(session, -1, 1, None))
            await session.commit()
            self.assertEqual(await session.scalar(select(PlayerState.fossils)), 10)

    async def test_hunt_weights_on_fossil_hatch(self):
        async with self.sessions() as session:
            names = dinosaurs.DINO_GROUPS[0].species
            animals = [await self.animal(session, name) for name in names]
            session.add_all([Rescue(guild_id=100, user_id=1, animal_id=a.id, appeal=3)
                             for a in animals[:2]])
            session.add(PlayerState(guild_id=100, user_id=1, fossils=10,
                                    hunt_animal_id=animals[2].id))
            await session.commit()
            observed = []
            def choose(population, weights, k):
                observed.extend(zip([a.id for a in population], weights))
                return [animals[2]]
            with patch("bot.economy.random.choices", side_effect=choose):
                # Aura also uses random.choices; isolate it from the species draw.
                with patch("bot.economy.roll_appeal", return_value=3):
                    hatch = await hatch_fossils(session, 100, 1, None)
            self.assertEqual(hatch.rescue.animal.id, animals[2].id)
            self.assertEqual(dict(observed), {animals[0].id: 1, animals[1].id: 1,
                                             animals[2].id: dinosaurs.HUNT_WEIGHT})

    async def test_trade_delay_blocks_hunt_until_active(self):
        async with self.sessions() as session:
            a, b = [await self.animal(session, n) for n in dinosaurs.DINO_GROUPS[0].species[:2]]
            now = datetime.utcnow()
            session.add_all([Rescue(guild_id=100, user_id=1, animal_id=a.id, appeal=3),
                             Rescue(guild_id=100, user_id=1, animal_id=b.id, appeal=3,
                                    traded_at=now)])
            await session.flush()
            self.assertFalse((await dinosaurs.owned_dino_bonus(session, 100, 1, now)).hunt)
            self.assertTrue((await dinosaurs.owned_dino_bonus(
                session, 100, 1, now + timedelta(hours=24))).hunt)


class TeamTests(unittest.TestCase):
    def test_combat_enforces_rear_capacity(self):
        team = [(SimpleNamespace(id=i, team=BACK), None) for i in range(MAX_BACK + 2)]
        self.assertEqual(len(_fitting(team, {}, 20)), MAX_BACK)


if __name__ == "__main__":
    unittest.main()
