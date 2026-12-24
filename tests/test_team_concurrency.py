"""Team and item changes made at the same time. `slow_reads` pauses every
change between what it reads and what it writes, so that they overlap every
time instead of when unlucky."""
import asyncio
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

from support import DatabaseFileTests  # first: it sets the environment

from sqlalchemy import func, select, update

from bot import raids, teams, worlds
from bot.cogs import raids as raids_cog
from bot.combat import BACK, FRONT, MAX_BACK
from bot.economy import _give_rescue, add_points
from bot.items import equip
from bot.models import Animal, Item, PlayerState, RaidBoss, Rescue
from bot.stats import give_stats

GUILD = 100


def slow_reads(pause: float = 0.05):
    real = teams.team_of

    async def team_of(session, scope, user_id):
        team = await real(session, scope, user_id)
        await asyncio.sleep(pause)
        return team

    return patch.object(teams, "team_of", team_of)


class TeamConcurrencyTests(DatabaseFileTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            self.scope = await worlds.scope_for_world(session, GUILD, 2)
            self.animals = [
                Animal(name=f"Animal {n}", scientific_name=f"Animal {n}", world=2, rarity="legendary") for n in range(8)
            ]
            self.boss = Animal(name="Boss", scientific_name="Boss", world=2, rarity="legendary", boss=True)
            session.add_all([*self.animals, self.boss])
            await session.commit()
        self.copies = [await self.copy(a) for a in self.animals]

    async def copy(self, animal, user: int = 1, team: int = 0) -> int:
        async with self.sessions() as session:
            rescue = Rescue(guild_id=self.scope, user_id=user, animal_id=animal.id, appeal=3, team=team)
            give_stats(rescue, animal)
            session.add(rescue)
            await session.commit()
            return rescue.id

    async def places(self, count: int, user: int = 1):
        async with self.sessions() as session:
            await add_points(session, self.scope, user, 0)
            await session.execute(
                update(PlayerState).where(PlayerState.guild_id == self.scope, PlayerState.user_id == user)
                .values(reserve_slots=count - 1)
            )
            await session.commit()

    async def give(self, kind: str, rescue_id: int | None = None) -> int:
        async with self.sessions() as session:
            item = Item(guild_id=self.scope, user_id=1, kind=kind, rarity="common", rescue_id=rescue_id)
            session.add(item)
            await session.commit()
            return item.id

    async def add(self, animal, row: int | None = None):
        async with self.sessions() as session:
            change = await teams.add_to_team(session, self.scope, 1, lambda a: a.id == animal.id, row)
            if change.failure is None:
                await session.commit()
            return change.failure

    async def remove(self, animal):
        async with self.sessions() as session:
            removed = await teams.remove_from_team(session, self.scope, 1, lambda a: a.id == animal.id)
            await session.commit()
            return removed

    async def trade(self, rescue_id: int, to: int = 2):
        async with self.sessions() as session:
            failure = await _give_rescue(session, self.scope, rescue_id, 1, to)
            await session.commit()
            return failure

    async def equip(self, item_id: int, rescue_id: int) -> bool:
        async with self.sessions() as session:
            done = await equip(session, self.scope, 1, item_id, rescue_id)
            await session.commit()
            return done

    async def rows(self, user: int = 1) -> Counter:
        """How many of the player's animals are in each row."""
        async with self.sessions() as session:
            return Counter(await session.scalars(
                select(Rescue.team).where(Rescue.user_id == user, Rescue.team > 0)
            ))

    # ------------------------------------------------------------ places

    async def test_never_more_animals_than_places(self):
        await self.places(4)
        with slow_reads():
            results = Counter(await asyncio.gather(*(self.add(a, FRONT) for a in self.animals)))
        self.assertEqual(results, {None: 4, "full": 4})
        self.assertEqual(await self.rows(), {FRONT: 4})

    async def test_never_more_than_the_back_row_holds(self):
        await self.places(8)
        with slow_reads():
            results = Counter(await asyncio.gather(*(self.add(a, BACK) for a in self.animals)))
        self.assertEqual(results, {None: MAX_BACK, "back_full": 8 - MAX_BACK})
        self.assertEqual(await self.rows(), {BACK: MAX_BACK})

    async def test_default_row_overflows_to_the_front(self):
        await self.places(8)
        with slow_reads():
            results = await asyncio.gather(*(self.add(a) for a in self.animals))
        self.assertEqual(results, [None] * 8)
        self.assertEqual(await self.rows(), {BACK: MAX_BACK, FRONT: 8 - MAX_BACK})

    async def test_a_giant_takes_two_places(self):
        await self.places(3)
        await self.give("carbonifere", self.copies[0])
        self.assertIsNone(await self.add(self.animals[0], FRONT))
        with slow_reads():
            results = Counter(await asyncio.gather(*(self.add(a, FRONT) for a in self.animals[1:5])))
        self.assertEqual(results, {None: 1, "full": 3})

    async def test_moving_and_adding_at_once_respect_the_back_row(self):
        await self.places(8)
        for animal, row in zip(self.animals, (BACK, BACK, FRONT, FRONT)):
            await self.add(animal, row)
        with slow_reads():
            results = Counter(await asyncio.gather(*(self.add(a, BACK) for a in self.animals[2:6])))
        self.assertEqual(results, {None: 1, "back_full": 3})
        self.assertEqual((await self.rows())[BACK], MAX_BACK)

    async def test_two_adds_of_one_species_take_two_copies(self):
        await self.places(8)
        await self.copy(self.animals[0])
        with slow_reads():
            results = await asyncio.gather(*(self.add(self.animals[0], FRONT) for _ in range(3)))
        self.assertEqual(Counter(results), {None: 2, "already": 1})
        self.assertEqual(await self.rows(), {FRONT: 2})

    async def test_two_removals_take_out_two_copies(self):
        for _ in range(3):
            await self.copy(self.animals[0], team=FRONT)
        with slow_reads():
            removed = await asyncio.gather(*(self.remove(self.animals[0]) for _ in range(2)))
        self.assertNotIn(None, removed)
        self.assertEqual(await self.rows(), {FRONT: 1})

    # ------------------------------------------------------------ trades

    async def test_a_traded_animal_never_joins_its_new_owners_team(self):
        await self.places(4)
        with slow_reads():
            adding = asyncio.create_task(self.add(self.animals[0], FRONT))
            await asyncio.sleep(0.02)  # it has read the team, not written yet
            self.assertIsNone(await self.trade(self.copies[0]))
            await adding
        self.assertEqual((await self.rows(1), await self.rows(2)), ({}, {}))

    async def test_trades_and_adds_in_any_order(self):
        await self.places(8)
        with slow_reads(0.01):
            await asyncio.gather(*(
                job for a, c in zip(self.animals, self.copies) for job in (self.trade(c), self.add(a, FRONT))
            ))
        self.assertEqual((await self.rows(1), await self.rows(2)), ({}, {}))

    async def test_items_never_follow_a_traded_copy(self):
        items = [await self.give("silex") for _ in self.copies]
        await asyncio.gather(*(
            job for i, c in zip(items, self.copies) for job in (self.equip(i, c), self.trade(c))
        ))
        async with self.sessions() as session:
            worn = await session.scalar(select(func.count()).select_from(Item).where(Item.rescue_id.is_not(None)))
        self.assertEqual(worn, 0)

    # ------------------------------------------------------------ items

    async def test_never_more_than_two_items(self):
        items = [await self.give(k) for k in ("silex", "duvet", "braise", "tendon")]
        done = await asyncio.gather(*(self.equip(i, self.copies[0]) for i in items))
        self.assertEqual(sum(done), 2)

    async def test_never_twice_the_same_item(self):
        items = [await self.give("silex") for _ in range(3)]
        done = await asyncio.gather(*(self.equip(i, self.copies[0]) for i in items))
        self.assertEqual(sum(done), 1)

    # ------------------------------------------------------------ raids

    async def test_the_team_attacking_is_the_one_at_that_moment(self):
        # Once the attack has read the team, a change waits for its end.
        await self.places(4)
        await self.add(self.animals[0], FRONT)
        async with self.sessions() as session:
            session.add(RaidBoss(
                guild_id=self.scope, day=raids.raid_day().toordinal(), animal_id=self.boss.id, max_hp=10**8
            ))
            await session.commit()
        async with self.sessions() as session:
            team = await teams.fighting_team(session, self.scope, 1)
            trading = asyncio.create_task(self.trade(self.copies[0]))
            adding = asyncio.create_task(self.add(self.animals[1], FRONT))
            await asyncio.sleep(0.05)
            self.assertFalse(trading.done() or adding.done())
            outcome = await raids.attack(session, self.scope, 1, team)
        self.assertEqual([f.name for f in outcome.result.team], ["Animal 0"])
        self.assertEqual(await asyncio.gather(trading, adding), [None, None])
        self.assertEqual(await self.rows(), {FRONT: 1})

    # ------------------------------------------------------------ commands

    async def test_no_command_holds_the_lock_while_answering(self):
        # Sending can take seconds: the rest of the bot must be able to write.
        await self.places(1)
        self.assertIsNone(await self.add(self.animals[0], FRONT))
        loose = await self.give("silex")
        for kind in ("duvet", "braise"):
            await self.give(kind, self.copies[0])
        sent = []

        async def send(content=None, **kwargs):
            async with self.sessions() as session:
                await add_points(session, self.scope, 9, 1)
                await asyncio.wait_for(session.commit(), 2)
            sent.append(content)

        ctx = SimpleNamespace(guild=SimpleNamespace(id=GUILD), send=send,
                              author=SimpleNamespace(id=1, display_name="Player"))
        async with self.sessions() as session:
            await worlds.move_to(session, GUILD, 1, 2)
        cog = raids_cog.Raids(None)
        with patch.object(raids_cog, "SessionLocal", self.sessions):
            for command, arguments, answer in (
                (cog.team_add, {"animal": "Animal 1"}, "est complète"),
                (cog.team_add, {"animal": "Animal 0"}, "déjà dans ton équipe"),
                (cog.team_add, {"animal": "Animal 0 arrière"}, "passe à l'arrière"),
                (cog.team_add, {"animal": "Nobody"}, "Tu n'as pas de"),
                (cog.team_remove, {"animal": "Animal 1"}, "Pas de"),
                (cog.items_equip, {"item": f"#{loose}", "animal": "Animal 0"}, "porte déjà 2 items"),
                (cog.items_remove, {"item": f"#{loose}"}, "Aucun item"),
                (cog.team_remove, {"animal": "Animal 0"}, "quitte l'équipe"),
                (cog.raid_attack, {}, "Ton équipe est vide"),
            ):
                await asyncio.wait_for(command.callback(cog, ctx, **arguments), 4)
                self.assertIn(answer, sent[-1])


if __name__ == "__main__":
    unittest.main()
