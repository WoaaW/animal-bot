"""Combat stats (bot/stats.py): the promises made to players about aura,
profiles and power, checked on every rarity, profile and aura."""
import itertools
import unittest
from types import SimpleNamespace

import support  # noqa: F401  first: it sets the environment

from bot import stats
from bot.models import Animal, Rescue
from bot.stats import PROFILE, STAT_BASE, STATS, power, power_value, stat_of, stat_value

AURAS = range(1, 7)
KEYS = [s.key for s in STATS]


def animal(profile="balanced", rarity="common", world=2, name="Test"):
    return Animal(name=name, scientific_name=name, taxa=f"|{profile}|", rarity=rarity, world=world)


EVERY = [(p, r) for p in PROFILE for r in STAT_BASE]


class StatTests(unittest.TestCase):
    def test_two_copies_alike_are_exactly_the_same(self):
        who = animal("predator", "rare")
        for appeal in AURAS:
            one, two = Rescue(id=1, appeal=appeal), Rescue(id=2, appeal=appeal)
            self.assertEqual([stat_of(one, who, k) for k in KEYS], [stat_of(two, who, k) for k in KEYS])
            self.assertEqual(power(one, who), power(two, who))

    def test_a_better_aura_is_better_stat_by_stat(self):
        for (profile, rarity), stat in itertools.product(EVERY, STATS):
            values = [stat_value(animal(profile, rarity), aura, stat.key) for aura in AURAS]
            self.assertEqual(values, sorted(set(values)), (profile, rarity, stat.key))
            self.assertGreaterEqual(values[0], 1)

    def test_a_known_animal(self):
        # Epic (44) balanced ★★★: 1.1 times the base.
        self.assertEqual({k: stat_value(animal(rarity="epic"), 3, k) for k in KEYS},
                         {"hp": 484, "attack": 48, "defense": 48, "dodge": 73, "crit": 73, "attack_speed": 110})

    def test_speed_ignores_the_rarity(self):
        for profile in PROFILE:
            self.assertEqual(len({stat_value(animal(profile, r), 3, "attack_speed") for r in STAT_BASE}), 1, profile)

    def test_the_other_stats_grow_with_the_rarity(self):
        for profile, stat in itertools.product(PROFILE, STATS):
            if not stat.flat:
                values = [stat_value(animal(profile, r), 3, stat.key) for r in STAT_BASE]
                self.assertEqual(values, sorted(set(values)), (profile, stat.key))


class PowerTests(unittest.TestCase):
    def test_it_only_depends_on_the_rarity_the_aura_and_the_rank(self):
        for rarity, aura, rank in itertools.product(STAT_BASE, AURAS, range(1, 6)):
            self.assertEqual(len({power_value(animal(p, rarity), aura, rank) for p in PROFILE}), 1)

    def test_known_values(self):
        self.assertEqual([power_value(animal(), aura) for aura in AURAS], [70, 90, 110, 130, 150, 170])
        self.assertEqual(power_value(animal(rarity="dinosaur"), 6), 850)
        self.assertEqual(power_value(animal(), 3, 5), 132)

    def test_it_is_the_average_of_the_stats(self):
        """What the power says is what the stats are, profile by profile."""
        for (profile, rarity), aura in itertools.product(EVERY, AURAS):
            who = animal(profile, rarity)
            shares = [stat_value(who, aura, s.key) / float((1 if s.flat else STAT_BASE[rarity]) * s.scale) for s in STATS]
            found = sum(shares) / len(shares) * 100 * STAT_BASE[rarity] / STAT_BASE["common"]
            self.assertAlmostEqual(found / power_value(who, aura), 1, delta=0.03)

    def test_the_rarity_and_the_aura_count(self):
        for aura in AURAS:
            values = [power_value(animal(rarity=r), aura) for r in STAT_BASE]
            self.assertEqual(values, sorted(set(values)))


class ProfileTests(unittest.TestCase):
    def test_the_profile_is_the_one_in_the_taxa(self):
        def of(taxa):
            return stats.profile_of(SimpleNamespace(taxa=taxa)).key

        for key in PROFILE:
            self.assertEqual(of(f"|foret|croc|{key}|"), key)
        self.assertEqual(of("|agiles|"), "balanced")  # whole names only
        self.assertEqual(of(None), "balanced")


class FormatTests(unittest.TestCase):
    def test_format(self):
        who = animal("balanced", "epic")
        self.assertEqual(stats.format_stats(Rescue(appeal=3), who), "❤️ 484 · ⚔️ 48 · 🛡️ 48 · 🌀 7,3 % · 🎯 7,3 % · ⚡ 1,10")
        self.assertEqual(stats.format_stats(Rescue(appeal=3), animal(world=1)), "")


if __name__ == "__main__":
    unittest.main()
