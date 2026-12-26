"""The fight engine (bot/combat.py), without items (tests of their effects
are apart). `Dice` replaces chance, so every number can be worked out by hand;
`FuzzTests` then checks what must hold in any fight, items included."""
import itertools
import random
import unittest

import support  # noqa: F401  first: it sets the environment

from bot.combat import (
    BACK, EVENT_KINDS, FRONT, MAX_DODGE, MAX_ROUNDS, TRAITS, Fighter, enemy_fighter, simulate,
    team_fighter, team_traits,
)
from bot import items as it
from bot.items import ITEMS
from bot.models import Animal, Rescue
from bot.stats import PROFILE, STAT_BASE, give_stats

NEVER, ALWAYS = 0.999999, 0.0


class Dice:
    """No variation on damage, the first of any choice, and `random()` always
    `roll` (NEVER: no dodge, crit or counter)."""

    def __init__(self, roll=NEVER):
        self.roll = roll

    def random(self):
        return self.roll

    def uniform(self, low, high):
        return (low + high) / 2

    def choice(self, options):
        return options[0]

    def sample(self, options, count):
        return options[:count]


def fighter(name="Ally", hp=1000, attack=100, defense=100, dodge=0, crit=0, speed=100, row=FRONT, **more):
    return Fighter(name, "•", hp, attack, defense, dodge, crit, speed, row, **more)


def boss(hp=10**6, attack=100, defense=100, **more):
    return fighter("Boss", hp, attack, defense, **more)


def with_trait(trait, count, **stats):
    return [fighter(f"Ally {n}", traits=(trait,), **stats) for n in range(count)]


def events(result, *kinds):
    return [e for r in result.rounds for e in r.events if e.kind in kinds]


def hits_by(result, name):
    return [e.amount for e in events(result, "attack", "crit") if e.actor.name == name]


class DamageTests(unittest.TestCase):
    def one_round(self, team, enemy=None, roll=NEVER, **more):
        return simulate(team, enemy or boss(), Dice(roll), max_rounds=1, **more)

    def test_formula(self):
        # attack² / (attack + defense)
        for attack, defense, expected in ((100, 100, 50), (100, 300, 25), (300, 100, 225), (100, 0, 99)):
            result = self.one_round([fighter(attack=attack)], boss(defense=defense))
            self.assertEqual(hits_by(result, "Ally"), [expected])

    def test_at_least_one(self):
        self.assertEqual(self.one_round([fighter(attack=1)], boss(defense=10**6)).damage, 1)

    def test_the_boss_multiplier_applies_after_the_defense(self):
        result = self.one_round([fighter()], boss(damage_mult=4.0))
        self.assertEqual(events(result, "hurt")[0].amount, 200)

    def test_random_spread_is_ten_percent(self):
        rng, seen = random.Random(1), set()
        for _ in range(400):
            seen.update(hits_by(simulate([fighter(attack=1000)], boss(defense=1000), rng, 1), "Ally"))
        self.assertTrue(450 <= min(seen) < 455 and 545 < max(seen) <= 550, (min(seen), max(seen)))

    def test_crit(self):
        result = self.one_round([fighter(crit=1000)])
        self.assertEqual(events(result, "crit")[0].amount, 75)

    def test_crit_chance_and_dodge_chance(self):
        rng = random.Random(2)
        fights = [simulate([fighter(crit=200, dodge=300)], boss(), rng, 1) for _ in range(4000)]
        self.assertAlmostEqual(sum(len(events(f, "crit")) for f in fights) / 4000, 0.2, delta=0.03)
        self.assertAlmostEqual(sum(len(events(f, "dodge")) for f in fights) / 4000, 0.3, delta=0.03)

    def test_dodge_is_capped_for_the_team(self):
        for roll, dodged in ((MAX_DODGE / 1000 - 0.01, 1), (MAX_DODGE / 1000 + 0.01, 0)):
            result = self.one_round([fighter(dodge=1000)], roll=roll)
            self.assertEqual(len(events(result, "dodge")), dodged)

    def test_the_boss_never_crits(self):
        result = simulate([fighter(hp=10**6)], boss(dodge=0, crit=1000), Dice(ALWAYS), 10)
        self.assertFalse([e for e in events(result, "crit") if e.actor is result.boss])


class RowTests(unittest.TestCase):
    def test_the_back_row_hits_harder_behind_a_standing_front(self):
        result = simulate([fighter("Front"), fighter("Back", row=BACK)], boss(), Dice(), 1)
        self.assertEqual((hits_by(result, "Front"), hits_by(result, "Back")), ([50], [62]))
        self.assertEqual(hits_by(simulate([fighter("Back", row=BACK)], boss(), Dice(), 1), "Back"), [50])

    def test_the_boss_goes_through_the_front_first(self):
        team = [fighter("Back", hp=100, row=BACK), fighter("Front", hp=100)]
        result = simulate(team, boss(), Dice(), 2)
        self.assertEqual([e.target.name for e in events(result, "hurt")], ["Front", "Front"])
        result = simulate([fighter("Back", row=BACK), fighter("Front", hp=1)], boss(), Dice(), 2)
        self.assertEqual([e.target.name for e in events(result, "hurt")], ["Front", "Back"])

    def test_the_boss_never_picks_the_back_while_the_front_stands(self):
        # With real chance: Dice always picks the first, which is in front.
        for seed in range(50):
            team = [fighter("F1"), fighter("F2"), fighter("B1", row=BACK), fighter("B2", row=BACK)]
            result = simulate(team, boss(), random.Random(seed), 2)
            self.assertLessEqual({e.target.name for e in events(result, "hurt")}, {"F1", "F2"})

    def test_the_result_lists_the_front_first(self):
        team = [fighter("B1", row=BACK), fighter("F1"), fighter("B2", row=BACK), fighter("F2")]
        self.assertEqual([f.name for f in simulate(team, boss(), Dice(), 1).team], ["F1", "F2", "B1", "B2"])


class RoundTests(unittest.TestCase):
    def test_speed_gives_exactly_its_attacks(self):
        # Every speed two decimals can write, up to twice a round and more.
        for speed in range(25, 301):
            result = simulate([fighter(hp=10**9, speed=speed)], boss(10**9), Dice(), 10)
            counts = [sum(e.kind == "attack" for e in r.events) for r in result.rounds]
            expected = [speed * n // 100 for n in range(1, 11)]
            self.assertEqual(list(itertools.accumulate(counts)), expected, speed)

    def test_the_boss_acts_first_then_the_team(self):
        kinds = [e.kind for e in simulate([fighter()], boss(), Dice(), 1).rounds[0].events]
        self.assertEqual(kinds, ["hurt", "attack"])

    def test_every_third_round_sweeps_everyone_at_half_damage(self):
        team = [fighter("Front"), fighter("Back", row=BACK)]
        result = simulate(team, boss(), Dice(), 7)
        hurt = [[(e.target.name, e.amount) for e in r.events if e.kind == "hurt"] for r in result.rounds]
        single, sweep = [("Front", 50)], [("Front", 25), ("Back", 25)]
        self.assertEqual(hurt, [single, single, sweep, single, single, sweep, single])

    def test_lasts_ten_rounds_at_most(self):
        result = simulate([fighter(hp=10**6)], boss(), Dice())
        self.assertEqual((len(result.rounds), result.won), (MAX_ROUNDS, False))

    def test_stops_when_the_team_falls(self):
        result = simulate([fighter(hp=100)], boss(), Dice())
        self.assertEqual(len(result.rounds), 2)
        self.assertEqual(result.damage, 50)  # it fell before its second attack

    def test_stops_when_the_enemy_falls(self):
        result = simulate([fighter()], boss(hp=120), Dice())
        self.assertEqual((result.won, result.damage, len(result.rounds)), (True, 120, 3))


class PoolTests(unittest.TestCase):
    def fight(self, left):
        return simulate([fighter()], boss(1000), Dice(), 5, pool=left)

    def test_the_damage_does_not_depend_on_what_is_left(self):
        for left in (0, 1, 120, 250, 1000):
            result = self.fight(left)
            self.assertEqual(result.damage, 250, left)
            self.assertEqual(result.won, left <= 250, left)
            shown = [r.enemy_hp for r in result.rounds]
            self.assertEqual(shown, [[max(0, left - 50 * n)] for n in range(1, 6)], left)

    def test_the_fall_is_announced_once(self):
        for left, announced in ((0, 0), (120, 1), (250, 1), (1000, 0)):
            self.assertEqual(len(events(self.fight(left), "fall")), announced, left)


class TraitTests(unittest.TestCase):
    def test_levels(self):
        def levels(*members):
            return team_traits([(name, (trait,), ()) for name, trait in members])

        self.assertEqual(levels(("A", "vif")), {})
        self.assertEqual(levels(("A", "vif"), ("A", "vif")), {})  # two of one species
        self.assertEqual(levels(("A", "vif"), ("B", "vif")), {"vif": 1})
        self.assertEqual(levels(("A", "vif"), ("B", "vif"), ("C", "vif")), {"vif": 2})
        self.assertEqual(levels(*((n, "vif") for n in "ABCDE")), {"vif": 2})
        self.assertEqual(levels(("A", "vif"), ("B", "vif"), ("C", "feroce"), ("D", "feroce")), {"vif": 1, "feroce": 1})
        self.assertEqual(levels(("A", None), ("B", None)), {})

    def fight(self, trait, count, roll=NEVER, rounds=1, **stats):
        return simulate(with_trait(trait, count, **stats), boss(), Dice(roll), rounds)

    def test_feroce(self):
        # 115² / 215 and 130² / 230
        self.assertEqual(hits_by(self.fight("feroce", 2), "Ally 0"), [62])
        self.assertEqual(hits_by(self.fight("feroce", 3), "Ally 0"), [73])

    def test_robuste(self):
        # 100² / 215 and 100² / 230
        self.assertEqual(events(self.fight("robuste", 2), "hurt")[0].amount, 47)
        self.assertEqual(events(self.fight("robuste", 3), "hurt")[0].amount, 43)

    def test_increvable(self):
        for count, hp in ((1, 1000), (2, 1150), (3, 1300)):
            self.assertEqual(self.fight("increvable", count).team[0].max_hp, hp)

    def test_insaisissable(self):
        for count, chance in ((2, 0.05), (3, 0.10)):
            for roll, dodged in ((chance - 0.001, 1), (chance + 0.001, 0)):
                self.assertEqual(len(events(self.fight("insaisissable", count, roll), "dodge")), dodged)

    def test_vampirique(self):
        for count, healed in ((2, 5), (3, 10)):
            # Only the one the boss hit has something to heal.
            self.assertEqual([e.amount for e in events(self.fight("vampirique", count), "heal")], [healed])

    def test_vif(self):
        first = self.fight("vif", 2)
        self.assertEqual([e.kind for e in first.rounds[0].events], ["attack", "attack", "hurt"])
        double = self.fight("vif", 3)
        self.assertEqual(len(double.rounds), 2)  # the free attack comes before round 1
        self.assertEqual([len(hits_by(double, f"Ally {n}")) for n in range(3)], [2, 2, 2])

    def test_precis(self):
        for count, chance in ((2, 0.15), (3, 0.30)):
            for roll, crits in ((chance - 0.001, count), (chance + 0.001, 0)):
                self.assertEqual(len(events(self.fight("precis", count, roll), "crit")), crits)

    def test_rancunier(self):
        for count, chance in ((2, 0.20), (3, 0.40)):
            for roll, counters in ((chance - 0.001, 1), (chance + 0.001, 0)):
                self.assertEqual(len(hits_by(self.fight("rancunier", count, roll), "Ally 0")), 1 + counters)

    def test_the_fallen_do_not_counter(self):
        result = self.fight("rancunier", 2, ALWAYS + 0.001, hp=1)
        self.assertEqual(hits_by(result, "Ally 0"), [])


def random_team(rng, rarity, size, items=True):
    team = []
    for n in range(size):
        profile = rng.choice(list(PROFILE.values()))
        who = Animal(name=f"Ally {n}", scientific_name=f"Ally {n}", rarity=rarity, world=2,
                     taxa=f"|{profile.taxa[0]}|" if profile.taxa else "|Biota|", trait=rng.choice(TRAITS).key)
        rescue = Rescue(appeal=rng.randint(1, 6))
        give_stats(rescue, who)
        kinds = rng.sample(ITEMS, rng.randint(0, 2)) if items else []
        team.append(team_fighter(rescue, who, rng.choice((FRONT, BACK)), [(k.key, rng.choice(TRAITS).key) for k in kinds]))
    return team


def random_boss(rng, rarity, hp):
    profile = rng.choice(list(PROFILE.values()))
    made = enemy_fighter(
        Animal(name="Boss", scientific_name="Boss", rarity=rarity, world=2,
               taxa=f"|{profile.taxa[0]}|" if profile.taxa else "|Biota|"), damage_mult=rng.choice((1, 5, 15)))
    made.hp = made.max_hp = hp
    return made


class FuzzTests(unittest.TestCase):
    def fights(self, count):
        for seed in range(count):
            rng = random.Random(seed)
            random.seed(seed)  # the stats
            rarity = rng.choice(list(STAT_BASE))
            team = random_team(rng, rarity, rng.randint(1, 6))
            max_hp = rng.choice((200, 2000, 10**6))
            left = rng.choice((0, max_hp // 2, max_hp))
            yield seed, left, simulate(team, random_boss(rng, rarity, max_hp), rng, pool=left)

    def test_what_always_holds(self):
        for seed, left, result in self.fights(1500):
            with self.subTest(seed=seed):
                team = result.team
                shown = left
                previous = None
                for round_ in result.rounds:
                    for e in round_.events:
                        self.assertIn(e.kind, EVENT_KINDS)
                        self.assertEqual(len(e.hp), len(team) + 1)
                        self.assertTrue(all(0 <= hp <= f.max_hp for f, hp in zip(team, e.hp)))
                        self.assertGreaterEqual(e.hp[-1], 0)
                        self.assertLessEqual(e.hp[-1], shown)  # the boss never heals
                        shown = e.hp[-1]
                        if e.kind in ("attack", "crit", "effect"):
                            self.assertGreater(e.amount, 0)
                        # The dead don't fight.
                        if e.kind in ("attack", "crit") and previous:
                            self.assertGreater(previous[team.index(e.actor)], 0, e.text)
                        previous = e.hp
                    self.assertEqual(round_.enemy_hp, [shown])
                dealt = sum(e.amount for e in events(result, "attack", "crit", "effect"))
                self.assertEqual(result.damage, dealt)
                self.assertEqual(shown, max(0, left - dealt))
                self.assertEqual(result.won, dealt >= left)
                numbered = [r for r in result.rounds if r.header.startswith("**Tour")]
                self.assertLessEqual(len(numbered), MAX_ROUNDS)
                if len(numbered) < MAX_ROUNDS:
                    self.assertFalse(any(f.alive for f in team))

    def test_the_same_seed_plays_the_same_fight(self):
        def lines():
            return [[r.lines for r in f.rounds] for _, _, f in self.fights(60)]

        self.assertEqual(lines(), lines())


    def test_several_enemies(self):
        for seed in range(800):
            rng = random.Random(seed)
            random.seed(seed)
            rarity = rng.choice(list(STAT_BASE))
            enemies = [random_boss(rng, rarity, rng.choice((50, 500, 5000))) for _ in range(rng.randint(2, 4))]
            if rng.random() < 0.5:
                rng.choice(enemies).boss = True
            result = simulate(random_team(rng, rarity, rng.randint(1, 6)), enemies, rng)
            with self.subTest(seed=seed):
                size, shown = len(result.team), [e.max_hp for e in enemies]
                for round_ in result.rounds:
                    alive = [hp > 0 for hp in shown]
                    acted = [e.actor for e in round_.events if e.kind == "sweep"]
                    self.assertLessEqual(len(acted), 1)
                    for e in round_.events:
                        self.assertEqual(len(e.hp), size + len(enemies))
                        now = list(e.hp[size:])
                        self.assertTrue(all(0 <= new <= old for new, old in zip(now, shown)))
                        shown = now
                    self.assertEqual(round_.enemy_hp, shown)
                    # The dead at the start of a round do nothing in it.
                    for e in round_.events:
                        actor = next((n for n, foe in enumerate(enemies) if foe is e.actor), None)
                        if actor is not None and e.kind in ("sweep", "skip"):
                            self.assertTrue(alive[actor])
                dealt = sum(e.amount for e in events(result, "attack", "crit", "effect"))
                self.assertEqual(result.damage, dealt)
                self.assertEqual(result.damage, sum(e.max_hp for e in enemies) - sum(shown))
                self.assertEqual(result.won, not any(shown))
                self.assertEqual(len(events(result, "fall")), shown.count(0))


class SeveralEnemiesTests(unittest.TestCase):
    """100 in attack and defense everywhere: a hit does 50."""

    def foe(self, name, hp=10**6, **more):
        return fighter(name, hp, **more)

    def test_attacked_in_their_order(self):
        result = simulate([fighter()], [self.foe("A", 100), self.foe("B", 50)], Dice())
        self.assertEqual([e.target.name for e in events(result, "attack")], ["A", "A", "B"])
        self.assertEqual((result.won, result.damage, len(result.rounds)), (True, 150, 3))
        self.assertEqual([r.enemy_hp for r in result.rounds], [[50, 50], [0, 50], [0, 0]])

    def test_won_only_when_all_are_down(self):
        result = simulate([fighter()], [self.foe("A", 50), self.foe("B")], Dice(), 3)
        self.assertFalse(result.won)

    def test_each_one_standing_strikes_once_a_round(self):
        result = simulate([fighter(attack=1)], [self.foe("A"), self.foe("B")], Dice(), 2)
        self.assertEqual([e.actor.name for e in events(result, "hurt")], ["A", "B"] * 2)

    def test_only_the_boss_sweeps(self):
        team = [fighter("X", attack=1), fighter("Y", attack=1)]
        result = simulate(team, [self.foe("A"), self.foe("B", boss=True)], Dice(), 3)
        self.assertEqual([e.actor.name for e in events(result, "sweep")], ["B"])
        self.assertEqual([(e.actor.name, e.target.name) for e in result.rounds[2].events if e.kind == "hurt"],
                         [("A", "X"), ("B", "X"), ("B", "Y")])

    def test_the_first_standing_sweeps_without_a_boss(self):
        result = simulate([fighter()], [self.foe("A", 50), self.foe("B")], Dice(), 3)
        self.assertEqual([e.actor.name for e in events(result, "sweep")], ["B"])

    def test_the_item_effects_stay_on_the_enemy_hit(self):
        first, second = self.foe("A", 50), self.foe("B")
        simulate([fighter(items=("machoire", "dard"))], [first, second], Dice(), 3)
        self.assertEqual((round(first.softened, 2), round(second.softened, 2)),
                         (it.MACHOIRE_STEP, 2 * it.MACHOIRE_STEP))
        self.assertEqual([n for n, _ in second.venom.values()], [2])

    def test_the_meteorite_falls_on_the_next_enemy(self):
        result = simulate([fighter(attack=1, items=("meteorite",))], [self.foe("A", 10), self.foe("B")], Dice(), 2)
        self.assertEqual([e.target.name for e in result.rounds[-1].events if e.kind == "effect"], ["A", "B"])

    def test_the_mosquito_clones_the_boss(self):
        result = simulate([fighter(items=("moustique",))], [self.foe("A"), self.foe("B", boss=True)], Dice(), 1)
        self.assertIn("B", result.team[-1].name)


class EnemyTests(unittest.TestCase):
    def test_built_from_the_middle_of_three_stars(self):
        who = Animal(name="Boss", scientific_name="Boss", rarity="epic", world=2, taxa="|Biota|")
        plain, made = enemy_fighter(who), enemy_fighter(who, 2, 3, name="Boss 1", boss=True)
        self.assertEqual((made.max_hp, made.body_hp), (made.hp, plain.hp))
        self.assertAlmostEqual(made.hp, 2 * plain.hp, delta=1)
        self.assertEqual((made.attack, made.defense, made.dodge), (48, 48, 72))
        self.assertEqual((made.damage_mult, made.crit, made.speed), (3, 0, 100))
        self.assertEqual((made.name, made.boss, plain.name, plain.boss), ("Boss 1", True, "Boss", False))


if __name__ == "__main__":
    unittest.main()
