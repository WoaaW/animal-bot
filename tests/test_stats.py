"""Combat stats (bot/stats.py): the promises made to players about aura,
profiles and power, checked on every rarity, profile and aura."""
import itertools
import unittest
from collections import Counter
from types import SimpleNamespace

from support import DatabaseFileTests  # first: it sets the environment

from bot import stats
from bot.db import _roll_missing_stats
from bot.models import Animal, Rescue
from bot.stats import DINO_PROFILES, PROFILE, PROFILES, STAT, STAT_BASE, STATS, power, stat_bounds

AURAS = range(1, 7)
KEYS = [s.key for s in STATS]


def animal(profile="balanced", rarity="common", world=2, name="Test"):
    taxa = PROFILE[profile].taxa
    return Animal(name=name, scientific_name=name, taxa=f"|{taxa[0]}|" if taxa else "|Biota|", rarity=rarity, world=world)


def copy(who, appeal, end):
    """The weakest (end 0) or strongest (end 1) copy of that aura."""
    return SimpleNamespace(**{s.key: stat_bounds(who, appeal, s)[end] for s in STATS})


EVERY = [(p, r) for p in PROFILE for r in STAT_BASE]


class BoundsTests(unittest.TestCase):
    def test_a_better_aura_is_better_stat_by_stat(self):
        for (profile, rarity), stat in itertools.product(EVERY, STATS):
            who = animal(profile, rarity)
            for low, high in itertools.pairwise(AURAS):
                with self.subTest(profile=profile, rarity=rarity, stat=stat.key, aura=low):
                    self.assertLess(stat_bounds(who, low, stat)[1], stat_bounds(who, high, stat)[0])

    def test_bounds_are_ordered_and_positive(self):
        for (profile, rarity), stat, aura in itertools.product(EVERY, STATS, AURAS):
            low, high = stat_bounds(animal(profile, rarity), aura, stat)
            self.assertTrue(1 <= low <= high, (profile, rarity, stat.key, aura))

    def test_a_known_animal(self):
        # Epic (44) balanced ★★★: from 1.0 to 1.2 times the base, upper end out.
        expected = {"hp": (440, 527), "attack": (44, 52), "defense": (44, 52), "dodge": (66, 79),
                    "crit": (66, 79), "attack_speed": (100, 119)}
        self.assertEqual({s.key: stat_bounds(animal(rarity="epic"), 3, s) for s in STATS}, expected)

    def test_speed_ignores_the_rarity(self):
        for profile in PROFILE:
            bounds = {stat_bounds(animal(profile, r), 3, STAT["attack_speed"]) for r in STAT_BASE}
            self.assertEqual(len(bounds), 1, profile)

    def test_the_other_stats_grow_with_the_rarity(self):
        for profile, stat in itertools.product(PROFILE, STATS):
            if not stat.flat:
                lows = [stat_bounds(animal(profile, r), 3, stat)[0] for r in STAT_BASE]
                self.assertEqual(lows, sorted(set(lows)), (profile, stat.key))


class RollTests(unittest.TestCase):
    def test_rolls_cover_their_whole_range_and_nothing_else(self):
        who = animal("predator", "common")
        seen = [stats.roll_stats(who, 1) for _ in range(3000)]
        for stat in STATS:
            low, high = stat_bounds(who, 1, stat)
            values = {s[stat.key] for s in seen}
            self.assertEqual((min(values), max(values)), (low, high), stat.key)

    def test_only_the_stats_asked_for(self):
        self.assertEqual(set(stats.roll_stats(animal(), 3, ("crit", "attack_speed"))), {"crit", "attack_speed"})

    def test_no_stats_in_the_first_world(self):
        rescue = Rescue(appeal=3)
        stats.give_stats(rescue, animal(world=1))
        self.assertIsNone(rescue.hp)
        stats.give_stats(rescue, animal(world=2))
        self.assertTrue(all(getattr(rescue, k) > 0 for k in KEYS))


class PowerTests(unittest.TestCase):
    def test_power_ranks_by_aura_whatever_the_animal(self):
        for (profile, rarity), aura in itertools.product(EVERY, AURAS):
            who = animal(profile, rarity)
            for end in (0, 1):
                value = power(copy(who, aura, end), who)
                scale = STAT_BASE[rarity] / STAT_BASE["common"]
                self.assertTrue((40 + 20 * aura) * scale - 1 < value < (60 + 20 * aura) * scale,
                                (profile, rarity, aura, end, value))

    def test_power_counts_the_rarity(self):
        """The same aura is worth more on a rarer animal, whatever the profiles."""
        for aura in AURAS:
            for low, high in itertools.pairwise(STAT_BASE):
                averages = [sum(power(copy(who, aura, end), who) for end in (0, 1)) / 2
                            for who in (animal("balanced", low), animal("balanced", high))]
                self.assertLess(*averages)


class ProfileTests(unittest.TestCase):
    def test_each_profile_is_reached_by_its_taxa(self):
        for profile in PROFILES:
            for taxon in profile.taxa:
                found = stats.profile_of(SimpleNamespace(scientific_name="x", taxa=f"|{taxon}|"))
                self.assertEqual(found.key, profile.key, taxon)

    def test_order_and_exceptions(self):
        def of(taxa, name="x"):
            return stats.profile_of(SimpleNamespace(scientific_name=name, taxa=taxa)).key

        self.assertEqual(of("|Arthrodira|Placodermi|"), "predator")  # Dunkleosteus, not armored
        self.assertEqual(of("|Avesuchia|"), "balanced")  # whole names only
        self.assertEqual(of(None), "balanced")
        for name, profile in DINO_PROFILES.items():
            self.assertEqual(of("|Aves|", name), profile)


class FormatTests(unittest.TestCase):
    def test_format(self):
        rescue = SimpleNamespace(hp=240, attack=28, defense=16, dodge=24, crit=131, attack_speed=92)
        self.assertEqual(stats.format_stats(rescue), "❤️ 240 · ⚔️ 28 · 🛡️ 16 · 🌀 2,4 % · 🎯 13,1 % · ⚡ 0,92")
        self.assertEqual(stats.format_stats(SimpleNamespace(hp=0)), "")


class BackfillTests(DatabaseFileTests):
    async def test_missing_stats_are_drawn_at_start_up_and_kept_after(self):
        full = dict(hp=1, attack=2, defense=3, dodge=4, crit=5, attack_speed=6)
        async with self.sessions() as session:
            old, new = animal(world=1, name="Old"), animal(name="New")
            session.add_all([old, new])
            await session.flush()
            copies = {
                "world 1": Rescue(animal_id=old.id),
                "none": Rescue(animal_id=new.id),
                "complete": Rescue(animal_id=new.id, **full),
                "before speed": Rescue(animal_id=new.id, **{**full, "crit": 0, "attack_speed": 0}),
                "before dodge": Rescue(animal_id=new.id, **{**full, "dodge": 0}),
            }
            for rescue in copies.values():
                rescue.guild_id, rescue.user_id, rescue.appeal = -1, 1, 3
            session.add_all(copies.values())
            await session.commit()
            ids = {name: r.id for name, r in copies.items()}

        async def load():
            async with self.sessions() as session:
                found = {n: await session.get(Rescue, i) for n, i in ids.items()}
                return {n: {k: getattr(r, k) for k in KEYS} for n, r in found.items()}

        async def start():
            async with self.engine.begin() as conn:
                await conn.run_sync(_roll_missing_stats)
            return await load()

        def drawn(values, keys):
            return all(b[0] <= values[k] <= b[1] for k in keys for b in [stat_bounds(new, 3, STAT[k])])

        after = await start()
        self.assertEqual(set(after["world 1"].values()), {0})
        self.assertTrue(drawn(after["none"], KEYS))
        self.assertTrue(drawn(after["before dodge"], KEYS))
        self.assertEqual(after["complete"], full)
        self.assertTrue(drawn(after["before speed"], ("crit", "attack_speed")))
        self.assertEqual(Counter(after["before speed"][k] == full[k] for k in ("hp", "attack", "defense", "dodge")), {True: 4})
        self.assertEqual(await start(), after)  # a restart changes nothing


if __name__ == "__main__":
    unittest.main()
