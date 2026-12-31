"""Ranks (bot/ranks.py): the rules, what a copy may absorb, the sacrifice
itself (nothing lost, nothing done twice), the abilities' growth and the
screens."""
import asyncio
import random
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import support
from sqlalchemy import select

from bot import teams, worlds
from bot.abilities import GROWTH, POWERS
from bot.bestiary import ENTRIES, seed_entry
from bot.cogs import ranks as cog
from bot.cogs.rolls import RolledAnimal, multi_roll_embed, reserve_pages, roll_embed
from bot.cogs.totems import _label
from bot.cogs.trades import _pick_copy
from bot.combat import FRONT, _Fight, enemy_fighter, simulate, team_fighter, working_abilities
from bot.economy import TradeSide, animal_score, execute_trade
from bot.models import Animal, Item, Rescue
from bot.ranks import plan_rank, progress_text, raise_rank, rank_plans
from bot.stats import (
    MAX_RANK, RANK_ABILITY, RANK_BONUS, RANK_COSTS, ability_level, power, rank_costs, rank_of,
    rank_progress, stat_of,
)
from test_abilities import boss, fighter, play

BESTIARY = {e["name"]: e for e in ENTRIES}
RANKED = [n for n in POWERS if BESTIARY[n]["rarity"] in RANK_COSTS and not BESTIARY[n].get("boss")]
SCOPE, USER = -1, 1


def animal(name):
    return Animal(id=list(BESTIARY).index(name) + 1, **seed_entry(BESTIARY[name]))


def copy(who, number=1, appeal=3, absorbed=0, **more):
    rescue = Rescue(id=number, appeal=appeal, absorbed=absorbed, absorbed_score=0,
                    **{"team": 0, "in_reserve": False, **more})
    return rescue


class RuleTests(unittest.TestCase):
    def test_ranks_come_at_their_cost(self):
        for name in ("Kawabun", "Kitsune"):
            who = animal(name)
            costs, total = rank_costs(who), 0
            self.assertEqual(rank_of(copy(who), who), 1)
            for rank, cost in enumerate(costs, 2):
                self.assertEqual(rank_progress(copy(who, absorbed=total + cost - 1), who), (rank - 1, cost - 1))
                total += cost
                self.assertEqual(rank_progress(copy(who, absorbed=total), who), (rank, 0))
            self.assertEqual(rank, MAX_RANK)
            self.assertEqual(rank_of(copy(who, absorbed=total + 50), who), MAX_RANK)

    def test_no_ranks_for_the_signs_nor_the_first_world(self):
        leo = animal("Leo")
        self.assertEqual(rank_of(copy(leo, absorbed=99), leo), 1)
        self.assertIsNone(plan_rank(leo, [copy(leo, 1), copy(leo, 2)], set()))
        lion = Animal(id=1, name="Lion", world=1, rarity="rare", taxa="")
        self.assertEqual(rank_costs(lion), ())

    def test_a_copy_not_saved_yet_is_at_rank_one(self):
        who = animal("Kitsune")
        fresh = Rescue(appeal=3)  # the default only comes with the flush
        self.assertEqual(rank_of(fresh, who), 1)
        self.assertEqual(team_fighter(fresh, who, FRONT).max_hp, stat_of(fresh, who, "hp"))

    def test_what_a_rank_gives(self):
        who = animal("Kitsune")
        base, top = copy(who), None
        for rank in range(1, MAX_RANK + 1):
            ranked = copy(who, absorbed=sum(rank_costs(who)[:rank - 1]))
            hero = team_fighter(ranked, who, FRONT)
            bonus = 1 + float(RANK_BONUS) * (rank - 1)
            for key, value in (("hp", hero.max_hp), ("attack", hero.attack), ("defense", hero.defense)):
                self.assertAlmostEqual(value, stat_of(base, who, key) * bonus, delta=1)
                self.assertEqual(value, stat_of(base, who, key, rank))
            self.assertEqual((hero.dodge, hero.crit, hero.speed), tuple(stat_of(base, who, k) for k in ("dodge", "crit", "attack_speed")))
            self.assertEqual(hero.level, RANK_ABILITY[rank - 1])
            self.assertEqual(ability_level(ranked, who), hero.level)
            self.assertGreater(power(ranked, who), top or 0)
            top = power(ranked, who)
            self.assertAlmostEqual(top, power(base, who) * bonus, delta=1.5)


class PlanTests(unittest.TestCase):
    who = animal("Kitsune")  # 1, 2, 3 then 4 copies

    def plan(self, *copies, equipped=(), target=None, who=None):
        return plan_rank(who or self.who, copies, set(equipped), target)

    def ids(self, plan):
        return [r.id for r in plan.spent]

    def test_the_best_aura_goes_up_and_the_weakest_go(self):
        common = animal("Kawabun")  # 2 copies for rank 2
        plan = self.plan(copy(common, 1, 2), copy(common, 2, 5), copy(common, 3, 1), copy(common, 4, 3), who=common)
        self.assertEqual((plan.target.id, plan.rank, plan.have, plan.need), (2, 1, 3, 2))
        self.assertEqual(self.ids(plan), [3, 1])
        self.assertTrue(plan.ready)

    def test_not_enough(self):
        plan = self.plan(copy(self.who, 1, absorbed=1), copy(self.who, 2, 1))
        self.assertEqual((plan.rank, plan.have, plan.need, plan.ready), (2, 1, 2, False))
        self.assertFalse(self.plan(copy(self.who)).ready)

    def test_protected_copies_stay(self):
        plan = self.plan(copy(self.who, 1, 5), copy(self.who, 2, 1, in_reserve=True), copy(self.who, 3, 1, team=1),
                         copy(self.who, 4, 1), equipped=[4])
        self.assertEqual((plan.have, plan.ready, {r.id for r in plan.kept}), (0, False, {2, 3, 4}))

    def test_among_equals_the_one_in_use_goes_up(self):
        for more, equipped in (({"team": 1}, ()), ({"in_reserve": True}, ()), ({}, (2,)), ({"absorbed": 1}, ())):
            self.assertEqual(self.plan(copy(self.who, 1), copy(self.who, 2, **more), equipped=equipped).target.id, 2, more)

    def test_a_ranked_copy_hands_its_ranks_over(self):
        plan = self.plan(copy(self.who, 1, 5), copy(self.who, 2, 2, absorbed=6), copy(self.who, 3, 1))
        self.assertEqual((plan.target.id, plan.have, self.ids(plan)), (1, 8, [2]))

    def test_but_not_if_that_wastes_it(self):
        plan = self.plan(copy(self.who, 1, 5, absorbed=9), copy(self.who, 2, 2, absorbed=6), copy(self.who, 3, 1))
        self.assertEqual((plan.rank, plan.have, plan.need), (4, 11, 4))
        self.assertEqual(self.ids(plan), [3])

    def test_a_better_aura_is_never_sacrificed(self):
        plan = self.plan(copy(self.who, 1, 2), copy(self.who, 2, 5), target=1)
        self.assertEqual((plan.have, plan.ready, [r.id for r in plan.better]), (0, False, [2]))

    def test_the_top(self):
        plan = self.plan(copy(self.who, 1, 5, absorbed=10), copy(self.who, 2, 1))
        self.assertEqual((plan.rank, plan.need, plan.ready), (MAX_RANK, 0, False))
        self.assertIn("maximum", progress_text(plan))

    def test_a_missing_copy(self):
        self.assertIsNone(self.plan(copy(self.who, 1), target=9))
        self.assertIsNone(self.plan())


class GrowthTests(unittest.TestCase):
    def test_every_ability_grows_and_says_so(self):
        for name in RANKED:
            cls = POWERS[name]
            texts = [cls.effect(step) for step in range(len(GROWTH))]
            self.assertEqual(len(set(texts)), len(GROWTH), name)
            for step, text in enumerate(texts):
                self.assertNotRegex(text, r"[{}]|\d\.\d|(?<![\d,])0 (%|points)", name)
                self.assertLessEqual(len(text), 260, name)
                if step:
                    self.assertTrue(cls.progress(step - 1, step), name)
                    self.assertNotRegex(cls.progress(step - 1, step), r"[{}]|\d\.\d", name)
            self.assertEqual(cls.progress(1, 1), "")

    def test_numbers_only_get_better(self):
        for name in RANKED:
            cls = POWERS[name]
            steps = [{**{k: getattr(cls, k) for k in cls.growth(1)}, **cls.growth(s)} for s in range(len(GROWTH))]
            for key in steps[1]:
                values = [s[key] for s in steps]
                self.assertEqual(sorted(values, reverse=key == "cap"), values, (name, key))
                self.assertNotEqual(values[0], values[-1], (name, key))
                if key in ("less", "chance"):
                    self.assertLessEqual(values[-1], 1, name)
                self.assertNotIn(key, cls.fixed, name)

    def test_only_its_own_ability_grows_and_the_most_grown_copy_uses_it(self):
        self.assertEqual(working_abilities([("A",), ("A", "B"), ("A",)], [0, 2, 1]), [(), ("A", "B"), ()])
        self.assertEqual(working_abilities([("A",), ("A",)], [1, 1]), [("A",), ()])
        who, enemy = animal("Bristletusk"), animal("Jubokko")
        top = copy(who, absorbed=sum(rank_costs(who)))
        hero = team_fighter(top, who, FRONT, [("os_grave", "Breezy")])
        fight = _Fight([hero], [enemy_fighter(enemy)], None, 1)
        own, engraved = fight.powers
        self.assertEqual(own.atk, POWERS["Bristletusk"].growth(2)["atk"])
        self.assertGreater(own.atk, POWERS["Bristletusk"].atk)
        self.assertEqual(engraved.dodge, POWERS["Breezy"].dodge)

    def test_grown_abilities_hold_in_fights(self):
        rng = random.Random(5)
        for name in RANKED:
            who = animal(name)
            others = [animal(n) for n in rng.sample([n for n in RANKED if n != name], 3)]
            for seed in range(6):
                team = [team_fighter(copy(a, appeal=3, absorbed=sum(rank_costs(a))), a, FRONT if i < 2 else 2)
                        for i, a in enumerate([who, *others])]
                foes = [enemy_fighter(animal("Ymir"), 1.5, 8, boss=True)] + [enemy_fighter(others[0], 1, 4) for _ in range(seed % 3)]
                result = simulate(team, foes, random.Random(seed))
                for f in [*result.team, *foes]:
                    self.assertTrue(0 <= f.hp <= f.max_hp or f.absent, (name, f.name, f.hp, f.max_hp))
                for r in result.rounds:
                    for e in r.events:
                        self.assertGreaterEqual(e.amount, 0, (name, e.text))

    def test_a_grown_save_leaves_more(self):
        for name in ("Grumblebeak", "Cerberus"):
            share = POWERS[name].learned["left"][1]
            hero = fighter(name, 1000, abilities=(name,), level=2)
            play(hero, foes=boss(attack=10**4, defense=1), rounds=1)
            self.assertEqual(hero.hp, 1 + round(1000 * share), name)


class ServiceTests(support.DatabaseFileTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions() as session:
            await worlds.scope_for_world(session, 100, 2)
            await worlds.move_to(session, 100, USER, 2)
            self.who = animal("Kitsune")
            session.add_all([self.who, animal("Kawabun"), animal("Leo")])
            await session.commit()

    async def give(self, count=1, name="Kitsune", user=USER, **more):
        async with self.sessions() as session:
            who = await session.scalar(select(Animal).where(Animal.name == name))
            rows = []
            for _ in range(count):
                rescue = Rescue(guild_id=SCOPE, user_id=user, animal_id=who.id, **{"appeal": 3, **more})
                session.add(rescue)
                rows.append(rescue)
            await session.commit()
            return [r.id for r in rows]

    async def plans(self, **more):
        async with self.sessions() as session:
            return await rank_plans(session, SCOPE, USER, **more)

    async def up(self, plan, user=USER, seen=None):
        async with self.sessions() as session:
            done = await raise_rank(session, SCOPE, user, plan.animal.id, plan.target.id, seen or plan.seen)
            await (session.commit() if done else session.rollback())
            return done

    async def rows(self):
        async with self.sessions() as session:
            return {r.id: r for r in await session.scalars(select(Rescue))}

    async def score(self):
        return sum(animal_score("mythic", r.appeal) + r.absorbed_score for r in (await self.rows()).values())

    async def test_all_the_way_up_without_losing_score(self):
        await self.give(1, appeal=5)
        await self.give(10, appeal=1)
        before = await self.score()
        for rank in range(2, MAX_RANK + 1):
            [plan] = await self.plans()
            self.assertTrue(await self.up(plan))
            [plan] = await self.plans()
            self.assertEqual(plan.rank, rank)
            self.assertEqual(await self.score(), before)
        self.assertEqual([r.absorbed for r in (await self.rows()).values()], [10])
        self.assertIsNone(await self.up(plan))

    async def test_a_double_click_pays_once(self):
        await self.give(1, appeal=5)
        await self.give(6, appeal=1)
        [plan] = await self.plans()
        done = await asyncio.gather(*(self.up(plan) for _ in range(4)))
        self.assertEqual(sum(d is not None for d in done), 1)
        self.assertEqual(len(await self.rows()), 6)

    async def test_nothing_happens_once_the_reserve_changed(self):
        [target] = await self.give(1, appeal=5)
        [gone] = await self.give(1, appeal=1)
        [plan] = await self.plans()
        async with self.sessions() as session:
            change = await teams.add_to_team(session, SCOPE, USER, lambda a: True, copy_id=gone)
            self.assertIsNone(change.failure)
            await session.commit()
        self.assertIsNone(await self.up(plan))
        self.assertIsNone(await self.up(plan, user=2))
        self.assertEqual(len(await self.rows()), 2)

    async def test_an_equipped_copy_is_kept(self):
        await self.give(1, appeal=5)
        [worn] = await self.give(1, appeal=1)
        async with self.sessions() as session:
            session.add(Item(guild_id=SCOPE, user_id=USER, kind="silex", rarity="common", rescue_id=worn))
            await session.commit()
        [plan] = await self.plans()
        self.assertEqual(([r.id for r in plan.kept], plan.ready), ([worn], False))

    async def test_only_one_s_own_copies(self):
        await self.give(1)
        await self.give(5, user=2)
        [plan] = await self.plans()
        self.assertEqual((plan.have, plan.ready), (0, False))

    async def test_ready_ones_first(self):
        await self.give(2, "Kawabun")
        await self.give(1, "Leo")
        await self.give(2, "Kitsune")
        self.assertEqual([(p.animal.name, p.ready) for p in await self.plans()], [("Kitsune", True), ("Kawabun", False)])

    async def call(self, text="", user=USER):
        sent = []

        async def send(content=None, **kwargs):
            sent.append(SimpleNamespace(content=content, **kwargs))
            return SimpleNamespace(edit=AsyncMock())

        member = SimpleNamespace(id=user, display_name="Test", display_avatar=SimpleNamespace(url="https://x.y/z.png"))
        ctx = SimpleNamespace(guild=SimpleNamespace(id=100), author=member, send=send)
        ranks = cog.Ranks(None)
        with patch.object(cog, "SessionLocal", self.sessions), patch.object(worlds, "SessionLocal", self.sessions, create=True):
            await ranks.rank.callback(ranks, ctx, animal=text)
        return sent

    async def test_a_trade_carries_the_ranks_and_spares_them_by_default(self):
        [ranked] = await self.give(1, appeal=1, absorbed=3)
        [plain] = await self.give(1, appeal=5)
        async with self.sessions() as session:
            rows = [(r, self.who) for r in (await session.scalars(select(Rescue).order_by(Rescue.id))).all()]
            self.assertEqual(_pick_copy(rows, "Kitsune", set())[0].id, plain)
            self.assertIn("rang 3", _label(rows[0]))
            result = await execute_trade(session, SCOPE, TradeSide(USER, (ranked,)), TradeSide(2))
            self.assertIsNone(result.failure)
            await session.commit()
        given = (await self.rows())[ranked]
        self.assertEqual((given.user_id, rank_of(given, self.who)), (2, 3))

    async def test_the_command(self):
        self.assertIn("Aucune créature en plusieurs", (await self.call())[0].embed.description)
        self.assertIn("Aucune créature ne s'appelle", (await self.call("Licorne"))[0].content)
        self.assertIn("Tu n'as pas de **Kitsune**", (await self.call("kitsune"))[0].content)
        self.assertIn("signes", (await self.call("Leo"))[0].content)
        [first] = await self.give(1, appeal=5)
        [weak] = await self.give(1, appeal=1)
        embed = (await self.call())[0].embed
        self.assertIn("Prêts à monter", embed.description)
        self.assertIn("Tu en es à **+0 %**", str(embed.to_dict()))
        [sent] = await self.call("kitsune")
        self.assertIn("+0,5 % de butin d'aventure", str(sent.embed.to_dict()))
        self.assertIn("rang 1 → 2", sent.embed.title)
        self.assertFalse(sent.view.up.disabled)
        self.assertEqual(sent.view.plan.target.id, first)
        [other] = await self.call(f"Kitsune #{weak}")
        self.assertTrue(other.view.up.disabled)
        self.assertIn("meilleure aura", str(other.embed.to_dict()))
        self.assertIn("cet exemplaire", (await self.call("Kitsune #999"))[0].content)
        self.assertEqual(await self.call("Kitsune", user=2), [])  # still in the first world

        interaction = SimpleNamespace(
            user=SimpleNamespace(id=USER), guild_id=100, response=SimpleNamespace(defer=AsyncMock()),
            edit_original_response=AsyncMock())
        with patch.object(cog, "SessionLocal", self.sessions):
            await sent.view.up.callback(interaction)
        shown = interaction.edit_original_response.call_args.kwargs
        self.assertIn("passe au rang 2", shown["embed"].description)
        self.assertIn("Tu en es à **+0,5 %**", str((await self.call())[0].embed.to_dict()))
        self.assertTrue(sent.view.up.disabled)
        with patch.object(cog, "SessionLocal", self.sessions):
            await other.view.up.callback(interaction)  # its copy is gone
        self.assertIn("n'est plus", interaction.edit_original_response.call_args.kwargs["content"])
        for s in (sent, other):
            s.view.stop()

    async def test_screens_fit_discord(self):
        for name in RANKED:
            who = animal(name)
            for rank in range(1, MAX_RANK + 1):
                absorbed = sum(rank_costs(who)[:rank - 1])
                plan = plan_rank(who, [copy(who, 1, 5, absorbed=absorbed), *(copy(who, n, 1 + n % 4) for n in range(2, 12))], set())
                embed = cog.rank_embed(plan, "Un message")
                self.assertLessEqual(len(embed), 6000)
                for f in embed.fields:
                    self.assertTrue(0 < len(f.value) <= 1024, (name, rank, f.name))
                    self.assertNotIn("…", f.value[-1:])

    async def test_cards_show_the_progress(self):
        who = animal("Kitsune")
        plan = plan_rank(who, [copy(who, 1, 5, absorbed=1), copy(who, 2, 1)], set())
        roll = RolledAnimal(who, 3, 10, owned=[5, 1], rank=plan)
        self.assertIn("💪 **396** de puissance au rang 1", str(roll_embed(roll, []).to_dict()))  # mythic ★★★
        self.assertIn("💪 **396** de puissance au rang 1", str(roll_embed(roll, [], compact=True).to_dict()))
        self.assertIn("💪 396", multi_roll_embed([roll], SimpleNamespace(id=USER, display_name="Test")).description)
        lion = Animal(id=1, name="Lion", scientific_name="Panthera leo", world=1, rarity="rare", taxa="", description="")
        self.assertNotIn("💪", str(roll_embed(RolledAnimal(lion, 3, 10), []).to_dict()))
        self.assertIn("🎖️ Rang 2 · 1/2 exemplaires pour le rang 3", str(roll_embed(roll, []).to_dict()))
        member = SimpleNamespace(id=USER, display_name="Test", display_avatar=SimpleNamespace(url="https://x.y/z.png"))
        self.assertIn("🎖️ 1/2", multi_roll_embed([roll], member).description)
        rows = [(who, r) for r in (plan.target, *plan.kept, copy(who, 3, 5))]
        for _, r in rows:
            r.rescued_at = datetime(2026, 12, 30)
        self.assertIn("5★ (rang 2) 5★", reserve_pages(rows, member)[0].description)


if __name__ == "__main__":
    unittest.main()
