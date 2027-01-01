"""One test per creature's ability (bot/abilities.py), each on a fight small
enough to work out by hand: everyone has 100 in attack and defense, so a hit
does 50, allies have 1000 hit points, and `Dice` replaces chance. Magnitudes
come from the abilities' own numbers, so tuning them breaks nothing. Then the
rules they share, and what must hold in any fight with them."""
import random
import re
import unittest

import support  # noqa: F401  first: it sets the environment

from bot.abilities import HOOKS, POWERS
from bot.bestiary import ENTRIES, picture_name
from bot.combat import (
    BACK, BACK_DAMAGE, MAX_ROUNDS, MIN_ATTACK, MUTATIONS, _Fight, enemy_fighter, simulate, working_abilities,
)
from bot.models import Animal
from bot.stats import STAT_BASE
from test_combat import NEVER, Dice, boss, events, fighter, hits_by, random_team
from test_items import HIT, hit, hurt, member

P = POWERS


def who(name, **stats):
    return fighter(name, abilities=(name,), **stats)


def other(name="Other", **stats):
    return fighter(name, **stats)


def wounded(max_hp, hp, **more):
    enemy = boss(hp=max_hp, **more)
    enemy.hp = hp
    return enemy


def chief(name, **more):
    return fighter(name, more.pop("hp", 10**6), abilities=(name,), boss=True, **more)


class Last(Dice):
    """The last of any choice."""

    def choice(self, options):
        return options[-1]


class Later(Dice):
    """`first` rolls of NEVER, then `roll`."""

    def __init__(self, first, roll):
        super().__init__(roll)
        self.first = first

    def random(self):
        self.first -= 1
        return NEVER if self.first >= 0 else self.roll


def play(*team, foes=None, rounds=1, roll=NEVER, dice=None):
    return simulate(list(team), foes or boss(), dice or Dice(roll), rounds)


def amounts(result, kind):
    return [e.amount for e in events(result, kind)]


def rounds_with(result, kind):
    return [n for n, r in enumerate(result.rounds, 1) if any(e.kind == kind for e in r.events)]


class AbilityTests(unittest.TestCase):
    """test_<creature> for every one: test_every_ability_has_its_test checks it."""

    def test_every_ability_has_its_test(self):
        slugs = [picture_name(n).removesuffix(".gif") for n in P]
        self.assertEqual([s for s in slugs if not hasattr(self, f"test_{s}")], [])

    def near(self, found, expected):
        """The same numbers, give or take a rounding."""
        self.assertEqual(len(found), len(expected), found)
        for a, b in zip(found, expected):
            self.assertAlmostEqual(a, b, delta=1, msg=f"{found} {expected}")

    def chance(self, share, count, rounds=1):
        """`count(result)` is 1 just under that chance, 0 just over."""
        def check(*team, **more):
            for roll, expected in ((share - 0.005, 1), (share + 0.005, 0)):
                self.assertEqual(count(play(*team, rounds=rounds, roll=roll, **more)), expected, roll)
        return check

    # ------------------------------------------------ Forêt Murmurante

    def test_kawabun(self):
        self.assertEqual(amounts(play(other(), who("Kawabun")), "heal"), [30])

    def test_mobun(self):
        result = play(who("Mobun"), rounds=2)
        self.assertEqual(rounds_with(result, "attack"), [2])
        self.assertEqual(hits_by(result, "Mobun"), [hit(100 * (1 + P["Mobun"].atk))])

    def test_noxluff(self):
        self.near(amounts(play(other(), who("Noxluff"), rounds=2), "effect"), [100 * P["Noxluff"].dose] * 2)

    def test_nipwing(self):
        self.assertEqual(hits_by(play(who("Nipwing"), foes=boss(hp=200), rounds=2), "Nipwing"),
                         [hit(mult=1 + P["Nipwing"].dmg), HIT])

    def test_loamy(self):
        self.assertEqual(hurt(play(who("Loamy"), rounds=5), "Loamy"),
                         [0, 0, 0, 0, max(0, 4 * HIT + 25 - round(1000 * P["Loamy"].amount))])

    def test_catermoth(self):
        result = play(who("Catermoth"), foes=boss(attack=1), rounds=10)
        self.assertEqual(amounts(result, "heal"), [3])
        self.assertEqual(len(hits_by(result, "Catermoth")), 3 + int(7 * (1 + P["Catermoth"].speed)))

    def test_mandrake(self):
        self.chance(P["Mandrake"].chance, lambda r: len(events(r, "skip")), rounds=2)(who("Mandrake"))

    def test_duskhorn(self):
        result = play(who("Duskhorn"), other(row=BACK), rounds=3)
        self.near(hurt(result, "Other"), [HIT / 2 * (1 - P["Duskhorn"].less)])
        self.assertEqual(hurt(play(who("Duskhorn", row=BACK), other("X"), other(row=BACK), rounds=3), "Other"), [25])

    def test_bramblewisp(self):
        self.assertEqual(amounts(play(who("Bramblewisp")), "effect"), [HIT * P["Bramblewisp"].back])

    def test_blightmane(self):
        self.assertEqual(amounts(play(who("Blightmane"), foes=[boss(), boss()]), "effect"), [100 * P["Blightmane"].dose] * 2)

    def test_bao(self):
        self.assertEqual(rounds_with(play(who("Bao"), rounds=5), "skip"), [P["Bao"].every + 1])

    def test_verdantmane(self):
        result = play(who("Verdantmane", tags=("foret",)), other(tags=("foret",)), other("X"))
        self.assertEqual(hits_by(result, "Other"), [hit(100 * (1 + 2 * P["Verdantmane"].atk))])

    def test_imperial_widow(self):
        result = play(who("Imperial Widow"), rounds=2)
        self.assertEqual(rounds_with(result, "skip"), [1])
        self.assertEqual(hurt(result, "Imperial Widow"), [hit(100 * (1 - P["Imperial Widow"].step))])
        result = play(who("Imperial Widow"), foes=[boss(), boss(attack=200)])  # the strongest
        self.assertEqual([e.actor.attack for e in events(result, "skip")], [200])

    def test_grovewarden(self):
        result = play(other(), who("Grovewarden", hp=5000))
        self.assertEqual(hurt(result, "Other"), [HIT / 2])
        self.near(hurt(result, "Grovewarden"), [HIT / 2 * (1 - P["Grovewarden"].less)])

    def test_xinbal(self):
        roll = P["Xinbal"].dodge / 1000 - 0.005
        self.assertEqual(hits_by(play(who("Xinbal"), roll=roll), "Xinbal"), [HIT, HIT])
        self.assertEqual(hits_by(play(who("Xinbal"), roll=roll + 0.01), "Xinbal"), [HIT])

    def test_carbuncle(self):
        result = play(who("Carbuncle"), other(), rounds=6)
        self.assertEqual(rounds_with(result, "sweep"), [3, 6])
        self.assertEqual(hurt(result, "Other"), [25])  # the second sweep only
        self.near(hits_by(result, "Carbuncle")[2:4], [HIT * P["Carbuncle"].mult, HIT])

    def test_kitsune(self):
        result = play(who("Kitsune"))
        self.assertEqual(hurt(result, "Kitsune"), [])
        self.near(hits_by(result, "Kitsune"), [HIT * P["Kitsune"].mult, HIT])
        # Nine tails, then its own hit points.
        many = play(who("Kitsune"), foes=boss(attack=1000), rounds=2)
        self.assertEqual(sum(many.ability_stats["Kitsune · Neuf queues"][k] for k in ("dégâts absorbés",)),
                         round(9 * 1000 * P["Kitsune"].each))

    # ------------------------------------------------ Pics Brisés

    def test_spiralback(self):
        result = play(who("Spiralback", hp=90), rounds=2)
        self.assertEqual(hurt(result, "Spiralback"), [HIT, hit(defense=100 * P["Spiralback"].times)])
        self.assertEqual(rounds_with(result, "attack"), [2])

    def test_quickpaw(self):
        self.assertEqual([len(hits_by(play(who("Quickpaw"), rounds=n), "Quickpaw")) for n in (1, 2)], [2, 3])

    def test_woolhorn(self):
        self.near(hurt(play(who("Woolhorn"), rounds=3), "Woolhorn"), [HIT, HIT, HIT / 2 * (1 - P["Woolhorn"].less)])

    def test_grumblehorn(self):
        self.assertEqual([r.team_hp for r in play(who("Grumblehorn", hp=10), rounds=3).rounds], [[1], [0]])

    def test_breezy(self):
        self.chance(P["Breezy"].dodge / 1000, lambda r: len(events(r, "dodge")))(who("Breezy"))

    def test_bristletusk(self):
        self.near(hits_by(play(who("Bristletusk")), "Bristletusk"), [hit(100 * (1 + P["Bristletusk"].atk * 0.95))])

    def test_greyfang(self):
        atk = P["Greyfang"].atk
        self.assertEqual(hits_by(play(who("Greyfang", tags=("croc",))), "Greyfang"), [hit(100 * (1 + atk))])
        self.assertEqual(hits_by(play(who("Greyfang", tags=("croc",)), other(tags=("croc",))), "Greyfang"),
                         [hit(100 * (1 + 2 * atk))])

    def test_greathorn(self):
        self.near(hurt(play(who("Greathorn"), rounds=4), "Greathorn"), [HIT, HIT * (1 - P["Greathorn"].less), HIT / 2, HIT])

    def test_argus(self):
        self.chance(P["Argus"].crit, lambda r: len(events(r, "crit")) // 2)(who("Argus"), other())
        self.assertEqual(rounds_with(play(who("Argus"), rounds=5, roll=0.1), "crit"), [1, 2, 3])

    def test_hornette(self):
        result = play(who("Hornette"), rounds=2, roll=P["Hornette"].crit - 0.01)
        self.near(amounts(result, "effect"), [100 * P["Hornette"].dose, 200 * P["Hornette"].dose])
        self.assertEqual(amounts(play(who("Hornette")), "effect"), [])

    def test_razortail(self):
        result = play(who("Razortail"), foes=[boss(hp=100), boss(row=BACK), boss(hp=500, row=BACK)])
        self.assertEqual(events(result, "attack")[0].target.max_hp, 500)
        self.near(hits_by(result, "Razortail"), [HIT * (1 + P["Razortail"].dmg)])
        self.near(hits_by(play(who("Razortail")), "Razortail"), [HIT * (1 + P["Razortail"].dmg)])  # nobody behind

    def test_ringhorn(self):
        result = play(who("Ringhorn"), other(row=BACK), other("X"), foes=boss(attack=1), rounds=10)
        self.assertEqual([len(hits_by(result, n)) for n in ("Other", "X")], [int(10 * (1 + P["Ringhorn"].speed)), 10])

    def test_cairnbear(self):
        step = P["Cairnbear"].step
        self.assertEqual(hurt(play(who("Cairnbear"), rounds=2), "Cairnbear"), [HIT, hit(defense=100 * (1 + step))])

    def test_fetero(self):
        self.chance(P["Fetero"].chance, lambda r: len(events(r, "skip")), rounds=2)(who("Fetero"))

    def test_chimera(self):
        c = P["Chimera"]
        result = play(who("Chimera"), foes=[boss(), boss()], rounds=3)
        self.near(hits_by(result, "Chimera"), [HIT * (1 + c.claws), HIT, HIT * c.breath, HIT * c.breath, HIT])
        self.near(amounts(result, "effect"), [100 * c.dose])

    def test_scarbear(self):
        self.near(hits_by(play(who("Scarbear")), "Scarbear"), [hit(100 * (1 + P["Scarbear"].atk * 5))])

    def test_behemoth(self):
        result = play(who("Behemoth"), other(), rounds=3)
        self.near(hurt(result, "Other"), [HIT / 2 * (1 - P["Behemoth"].less)])
        self.near(hits_by(result, "Behemoth"), [HIT, HIT, HIT * P["Behemoth"].mult, HIT])

    # ------------------------------------------------ Mer sans Fond

    def test_inkfin(self):
        self.near(hurt(play(other(), who("Inkfin"), rounds=2), "Other"), [HIT * (1 - P["Inkfin"].less), HIT])

    def test_curlfin(self):
        result = play(who("Curlfin"), other(speed=80), rounds=4)
        self.assertEqual([len(hits_by(result, n)) for n in ("Curlfin", "Other")], [4, int(3.2 * (1 + P["Curlfin"].speed) + 1e-9)])

    def test_pinchling(self):
        result = play(who("Pinchling"), other(), other("X"))
        self.near(hits_by(result, "Other") + hits_by(result, "X"), [HIT * (1 + P["Pinchling"].dmg), HIT])
        # The next one attacks it, whoever chance would choose.
        result = play(who("Pinchling"), other(), other("X"), foes=[boss(), boss()], dice=Last())
        self.assertEqual([e.target is result.enemies[1] for e in events(result, "attack")], [True] * 3)
        sim = _Fight([who("Pinchling"), other()], [boss(), boss()], Dice(), 1)
        sim.hit(sim.team[0], sim.enemies[1])
        self.assertIs(sim.pick(sim.team[1]), sim.enemies[1])

    def test_gulpwing(self):
        self.assertEqual(play(who("Gulpwing"), foes=boss(hp=10)).berries, P["Gulpwing"].berries)
        self.assertEqual(play(who("Gulpwing")).berries, 0)

    def test_bubbly(self):
        self.assertEqual(hurt(play(who("Bubbly"), rounds=2), "Bubbly"), [0, 2 * HIT - 1000 * P["Bubbly"].amount])
        self.assertEqual(hurt(play(who("Bubbly"), rounds=4), "Bubbly")[3], 0)  # formed again

    def test_piranos(self):
        self.near(hits_by(play(who("Piranos"), foes=wounded(1000, 400)), "Piranos"), [HIT * (1 + P["Piranos"].dmg)])
        self.assertEqual(hits_by(play(who("Piranos")), "Piranos"), [HIT])

    def test_lickitoad(self):
        result = play(other(), who("Lickitoad"), rounds=2)
        self.assertEqual(hurt(result, "Other"), [HIT])
        self.near(hurt(result, "Lickitoad"), [HIT * (1 - P["Lickitoad"].less)])

    def test_tortoad(self):
        self.near(hits_by(play(who("Tortoad"), foes=[boss(), boss()]), "Tortoad"), [HIT * P["Tortoad"].mult, HIT])

    def test_stingveil(self):
        dose = 100 * P["Stingveil"].dose
        self.near(amounts(play(who("Stingveil"), rounds=5), "effect"), [dose, 2 * dose, 3 * dose, 3 * dose, 3 * dose])

    def test_spheria(self):
        self.near(hits_by(play(who("Spheria"), foes=[boss(), boss()]), "Spheria"), [HIT, HIT * P["Spheria"].second])
        self.near(hits_by(play(who("Spheria")), "Spheria"), [HIT, HIT * P["Spheria"].alone])

    def test_hydra(self):
        self.near(hits_by(play(who("Hydra")), "Hydra"), [HIT, HIT * P["Hydra"].mult, HIT * P["Hydra"].mult])

    def test_razormaw(self):
        result = play(who("Razormaw"), foes=[boss(), wounded(1000, 400)])
        self.assertEqual(hits_by(result, "Razormaw"), [hit(100 * (1 + P["Razormaw"].atk))])

    def test_electroctopus(self):
        e = P["Electroctopus"]
        self.near(hits_by(play(who("Electroctopus"), foes=[boss(), boss(), boss()]), "Electroctopus"),
                  [HIT, HIT * e.others_, HIT * e.others_])
        self.near(hits_by(play(who("Electroctopus")), "Electroctopus"), [HIT, HIT * e.alone])

    def test_lanternmaw(self):
        self.assertEqual(hurt(play(other(), who("Lanternmaw"), roll=0.45), "Lanternmaw"), [HIT])
        self.assertEqual(hurt(play(other(), who("Lanternmaw"), roll=0.55), "Lanternmaw"), [])
        self.assertEqual(len(events(play(who("Lanternmaw", dodge=100), roll=0.25), "dodge")), 1)

    def test_abismos(self):
        self.near(hits_by(play(who("Abismos")), "Abismos"), [hit(defense=100 * (1 - P["Abismos"].share))])

    def test_dragon_lamprey(self):
        result = play(who("Dragon Lamprey"), other(), foes=[boss()], rounds=1)
        self.assertEqual(amounts(result, "heal"), [HIT])
        shared = play(other(), who("Dragon Lamprey"))  # unhurt itself
        self.assertEqual([(e.target.name, e.amount) for e in events(shared, "heal")], [("Other", HIT)])

    def test_urmica(self):
        u = P["Urmica"]
        result = play(who("Urmica"), foes=[boss(hp=10**4), boss(hp=10**4, boss=True)], rounds=5)
        self.assertEqual(rounds_with(result, "effect"), [u.at])
        self.near(amounts(result, "effect"), [10**4 * u.share, 10**4 * u.boss_share])

    # ------------------------------------------------ Dunes des Rois

    def test_flinthare(self):
        f = P["Flinthare"]
        result = play(who("Flinthare"), roll=f.crit - 0.01)
        self.assertEqual((len(events(result, "crit")), amounts(result, "effect")), (1, [100 * f.dose]))

    def test_sandcrown(self):
        result = play(who("Sandcrown"), rounds=2)
        self.assertEqual([rounds_with(result, k) for k in ("block", "hurt", "attack")], [[1], [2], [2]])

    def test_prickler(self):
        self.assertEqual(amounts(play(who("Prickler", hp=90), rounds=1), "heal"), [90 * P["Prickler"].heal])

    def test_slateback(self):
        self.assertEqual(hurt(play(who("Slateback", hp=100)), "Slateback"), [100 * P["Slateback"].cap])

    def test_zappy(self):
        self.near(hits_by(play(who("Zappy"), rounds=3), "Zappy"), [HIT, HIT, HIT, HIT * P["Zappy"].mult])

    def test_quillback(self):
        self.assertEqual(amounts(play(who("Quillback"), foes=[boss(), boss()]), "effect"), [100 * P["Quillback"].share] * 4)

    def test_sandmaw(self):
        # The first hit lands (3 rolls: the enemy's hit, its dodge, a crit), then it can't dodge.
        trapped = play(who("Sandmaw"), foes=boss(dodge=600), rounds=2, dice=Later(3, 0.3))
        self.near(hits_by(trapped, "Sandmaw"), [HIT, HIT * (1 + P["Sandmaw"].dmg)])
        self.assertEqual(len(hits_by(play(other(), foes=boss(dodge=600), rounds=2, dice=Later(3, 0.3)), "Other")), 1)

    def test_dunestrider(self):
        self.assertEqual(rounds_with(play(who("Dunestrider"), rounds=8), "sweep"), [4, 8])

    def test_sickle_mantis(self):
        s = P["Sickle Mantis"]
        self.assertEqual(amounts(play(who("Sickle Mantis"), foes=wounded(1000, 120)), "effect"), [70])
        self.near(hits_by(play(who("Sickle Mantis"), foes=boss(boss=True)), "Sickle Mantis"), [HIT * (1 + s.dmg)])

    def test_khepri(self):
        result = play(who("Khepri"), rounds=3)
        self.assertEqual(rounds_with(result, "effect"), [3])
        self.near(amounts(result, "effect"), [125 * P["Khepri"].share])
        # Shared among the front row, whoever stands behind.
        result = play(who("Khepri", hp=10**6), foes=[boss(), boss(), boss(attack=1, row=BACK)], rounds=3)
        rolled = events(result, "effect")
        self.assertEqual([e.target is t for e, t in zip(rolled, result.enemies)], [True, True])
        self.assertEqual((len(rolled), rolled[0].amount), (2, rolled[1].amount))

    def test_uraeus(self):
        self.assertEqual(hurt(play(who("Uraeus"), rounds=2), "Uraeus"), [HIT, hit(100 * (1 - P["Uraeus"].step))])

    def test_petsuchos(self):
        p = P["Petsuchos"]
        result = play(other(hp=10), who("Petsuchos"), foes=[boss(), boss()])
        self.assertEqual(hits_by(result, "Petsuchos"), [hit(100 * (1 + p.atk))])
        self.assertEqual(amounts(play(other(hp=10), who("Petsuchos"), foes=boss()), "heal"), [])  # unhurt

    def test_manticore(self):
        dose = 100 * P["Manticore"].dose
        self.near(amounts(play(who("Manticore"), rounds=3), "effect"), [dose, 2 * dose, 3 * dose])

    def test_sunjackal(self):
        s = P["Sunjackal"].speed
        self.assertEqual(len(hits_by(play(who("Sunjackal"), rounds=4), "Sunjackal")), int(4 + 10 * s))

    def test_hieracosphinx(self):
        result = play(who("Hieracosphinx"), foes=[boss(attack=50), boss()])
        self.near(hurt(result, "Hieracosphinx"), [hit(50), HIT * (1 - P["Hieracosphinx"].less)])

    def test_death_worm(self):
        self.assertEqual(amounts(play(who("Death Worm"), foes=wounded(1000, 400)), "effect"), [350])
        self.near(hits_by(play(who("Death Worm"), foes=boss(boss=True), rounds=2), "Death Worm"),
                  [HIT, HIT * P["Death Worm"].mult, HIT])

    def test_zeograth(self):
        foe = fighter("Foe", 100, abilities=("Loamy",))
        second = fighter("Foe", 10**6, abilities=("Nipwing",))
        result = play(who("Zeograth"), foes=[foe, second], rounds=3)
        dmg = P["Zeograth"].dmg
        self.assertEqual(hurt(result, "Zeograth")[:2], [0, 0])  # Loamy's shield
        self.near(hits_by(result, "Zeograth"), [HIT * (1 + dmg), 100 - HIT * (1 + dmg), HIT * (1 + dmg)])
        # Never a boss's, nor an ability that must prepare the fight.
        for name in ("Jubokko", "Gemini"):
            foe = fighter("Foe", 10, abilities=(name,), boss=name == "Jubokko")
            self.assertEqual(len(play(who("Zeograth"), foes=foe).team), 1)

    # ------------------------------------------------ Toundra de Verre

    def test_snobros(self):
        self.near(hits_by(play(who("Snobros")), "Snobros"), [HIT, HIT * P["Snobros"].mult, HIT * P["Snobros"].mult])

    def test_frostling(self):
        cold = hit(100 * (1 - P["Frostling"].less))
        self.assertEqual(hurt(play(who("Frostling"), rounds=3), "Frostling"), [cold, cold, round(cold / 2)])
        # The front row only, while it stands.
        result = play(who("Frostling"), foes=[boss(), boss(row=BACK)])
        self.near(hurt(result, "Frostling"), [cold, HIT * BACK_DAMAGE])

    def test_scarfwaddle(self):
        self.assertEqual(rounds_with(play(who("Scarfwaddle"), rounds=6), "block"), [3])

    def test_chillwing(self):
        dodges = lambda r: len([e for e in events(r, "dodge") if e.target.name == "Other"])  # noqa: E731
        self.chance(P["Chillwing"].dodge / 1000, dodges, rounds=3)(other("X"), who("Chillwing", row=BACK), other(row=BACK))

    def test_frosty(self):
        self.assertEqual(hurt(play(who("Frosty"), rounds=2), "Frosty"), [HIT, hit(100 * (1 - P["Frosty"].step))])

    def test_snugbear(self):
        result = play(other(hp=500), who("Snugbear"), rounds=5)
        self.assertEqual(sum(hurt(result, "Other")), 4 * HIT + HIT / 2 - 500 * P["Snugbear"].amount)

    def test_glacewing(self):
        dmg = P["Glacewing"].dmg
        self.near(hits_by(play(who("Glacewing", row=BACK), other()), "Glacewing"), [HIT * BACK_DAMAGE * (1 + dmg)])
        self.assertEqual(hits_by(play(who("Glacewing"), other()), "Glacewing"), [HIT])

    def test_sir_thaw(self):
        s = P["Sir Thaw"]
        result = play(who("Sir Thaw"), rounds=2)
        self.assertEqual(hits_by(result, "Sir Thaw"), [hit(100 * (1 + s.first)), hit(100 * (1 + s.first - s.step))])
        self.assertEqual(hurt(result, "Sir Thaw")[0], hit(defense=100 * (1 + s.first)))

    def test_winterfang(self):
        roll = P["Winterfang"].crit - 0.01
        self.assertEqual(len(events(play(other(), who("Winterfang"), roll=roll), "crit")), 1)
        self.assertEqual(len(events(play(who("Winterfang"), other(), roll=roll), "crit")), 0)  # nobody hit before
        sim = _Fight([who("Winterfang"), other()], [boss(), boss()], Dice(), 1)
        sim.hit(sim.team[1], sim.enemies[1])
        self.assertIs(sim.pick(sim.team[0]), sim.enemies[1])  # it follows the pack
        self.assertIs(sim.pick(sim.team[1]), sim.enemies[0])

    def test_glacierback(self):
        result = play(who("Glacierback"), other(), rounds=6)
        self.assertEqual(hurt(result, "Glacierback"), [HIT, HIT, HIT, HIT, HIT, HIT / 2])
        self.assertEqual(hurt(result, "Other"), [HIT / 2])  # the second sweep

    def test_rimetalon(self):
        self.near(hits_by(play(who("Rimetalon")), "Rimetalon"), [HIT, hit(defense=1) * P["Rimetalon"].mult])

    def test_rimehorn(self):
        self.chance(P["Rimehorn"].crit, lambda r: len(events(r, "skip")), rounds=2)(who("Rimehorn"))

    def test_frostmane(self):
        cold = hit(100 * (1 - P["Frostmane"].less))
        self.assertEqual(hurt(play(who("Frostmane"), rounds=5), "Frostmane"), [cold, cold, HIT / 2, HIT, cold])

    def test_yeti(self):
        y = P["Yeti"]
        self.near(hits_by(play(who("Yeti"), rounds=5), "Yeti"), [HIT * (1 + min(y.most, y.step * n)) for n in range(5)])
        sim = _Fight([who("Yeti")], [boss(), boss()], Dice(), 1)
        sim.hit(sim.team[0], sim.enemies[1])
        self.assertIs(sim.pick(sim.team[0]), sim.enemies[1])  # until it falls
        sim.enemies[1].hp = 0
        self.assertIs(sim.pick(sim.team[0]), sim.enemies[0])

    def test_amarok(self):
        result = play(who("Amarok"), rounds=4)
        self.assertEqual(rounds_with(result, "block"), [1, 4])
        strong = hit(100 * (1 + P["Amarok"].atk))
        self.assertEqual(hits_by(result, "Amarok"), [strong, HIT, HIT, strong])

    def test_helida(self):
        self.assertEqual(hurt(play(other(), who("Helida")), "Other"), [hit(100 * (1 - P["Helida"].less))])
        self.assertEqual(rounds_with(play(who("Helida", hp=10), other(), rounds=2), "skip"), [2])

    def test_alicorn(self):
        result = play(other("A", hp=10), other("B", hp=10), who("Alicorn", row=BACK), rounds=2)
        self.assertEqual([e.target.name for e in events(result, "revive")], ["A", "B"])
        self.assertEqual(result.rounds[-1].team_hp[:2], [round(10 * P["Alicorn"].share)] * 2)
        self.assertEqual(len(events(play(who("Alicorn", hp=10), other()), "revive")), 1)  # when she falls herself

    # ------------------------------------------------ Forge du Volcan

    def test_volkid(self):
        blast = 100 * P["Volkid"].mult
        self.assertEqual(amounts(play(who("Volkid", hp=10)), "effect"), [blast])
        result = play(who("Volkid", hp=10), foes=[boss(), boss(), boss(row=BACK)])
        self.assertEqual([(e.amount, e.target.row) for e in events(result, "effect")], [(blast, 1)] * 2)

    def test_pumiwool(self):
        self.near(hurt(play(who("Pumiwool"), rounds=2), "Pumiwool"), [HIT * (1 - P["Pumiwool"].less), HIT])

    def test_cinderbat(self):
        self.assertEqual(amounts(play(who("Cinderbat")), "heal"), [HIT * P["Cinderbat"].steal])

    def test_magmatoad(self):
        m = P["Magmatoad"]
        self.assertEqual(amounts(play(who("Magmatoad"), foes=[boss(hp=10), boss()]), "heal"), [1000 * m.fall, 1000 * m.each])

    def test_scorchy(self):
        self.assertEqual(amounts(play(who("Scorchy")), "effect"), [100 * P["Scorchy"].dose])

    def test_ashvulture(self):
        self.assertEqual(hits_by(play(who("Ashvulture"), foes=[boss(hp=10), boss()]), "Ashvulture"), [10, HIT])
        self.near(hits_by(play(who("Ashvulture"), foes=wounded(1000, 300)), "Ashvulture"), [HIT * (1 + P["Ashvulture"].dmg)])

    def test_lavashell(self):
        armor = hit(defense=100 * (1 + P["Lavashell"].armor))
        self.assertEqual(hurt(play(other(), who("Lavashell")), "Other"), [armor])
        self.assertEqual(hurt(play(other(), who("Lavashell", row=BACK)), "Other"), [HIT])

    def test_pyrape(self):
        p = P["Pyrape"]
        self.assertEqual(amounts(play(who("Pyrape"), rounds=5), "effect"), [100 * p.dose] * p.rounds)

    def test_magmahorn(self):
        self.assertEqual(hits_by(play(who("Magmahorn")), "Magmahorn"), [hit(100 * (1 + P["Magmahorn"].step))])

    def test_pyrachnid(self):
        p = P["Pyrachnid"]
        result = play(who("Pyrachnid"), other(), rounds=2)
        self.assertEqual(amounts(result, "effect"), [100 * p.dose] * 2)
        self.near(hits_by(result, "Other"), [HIT * (1 + p.dmg)] * 2)

    def test_sabreflare(self):
        s = P["Sabreflare"]
        self.near(amounts(play(who("Sabreflare"), roll=s.crit - 0.01), "crit"), [HIT * s.times])

    def test_rocktail(self):
        self.assertEqual(hits_by(play(who("Rocktail"), rounds=2), "Rocktail"),
                         [HIT, hit(defense=100 * (1 - P["Rocktail"].step))])

    def test_hellmane(self):
        h = P["Hellmane"]
        result = play(who("Hellmane"), rounds=2)
        self.near(hits_by(result, "Hellmane"), [hit(100 * (1 + h.atk)), hit(100 * (1 + 2 * h.atk))])
        self.assertEqual(result.rounds[0].team_hp, [1000 - HIT - 1000 * h.cost])
        self.assertEqual(result.rounds[0].events[-1].hp[0], result.rounds[0].team_hp[0])  # and the log says so

    def test_basaltor(self):
        result = play(who("Basaltor"), foes=[boss(), boss()], rounds=3)
        self.near(hits_by(result, "Basaltor"), [HIT, HIT, HIT * P["Basaltor"].mult, HIT * P["Basaltor"].mult, HIT])

    def test_inferni(self):
        i = P["Inferni"]
        self.assertEqual(len(amounts(play(who("Inferni"), roll=i.crit - 0.01), "crit")), 1 + i.most)
        self.assertEqual(len(hits_by(play(who("Inferni"), roll=i.crit + 0.01), "Inferni")), 1)

    def test_scarlet_wyrm(self):
        s = P["Scarlet Wyrm"]
        result = play(who("Scarlet Wyrm"), foes=[boss(), boss()], rounds=2)
        self.near(hits_by(result, "Scarlet Wyrm"), [HIT, HIT * s.mult, HIT * s.mult, HIT])
        self.near(amounts(result, "effect"), [100 * s.dose] * 2)

    def test_garunix(self):
        result = play(who("Garunix", hp=10), rounds=2)
        self.assertEqual((result.rounds[0].team_hp, result.rounds[1].team_hp), ([10], [0]))
        self.assertEqual(amounts(result, "effect"), [100 * P["Garunix"].dose] * 2)

    # ------------------------------------------------ L'Abîme

    def test_bonehusk(self):
        self.near(hits_by(play(who("Bonehusk", hp=10), other()), "Bonehusk"), [HIT * P["Bonehusk"].mult])

    def test_ghostus(self):
        scared = hit(100 * (1 - P["Ghostus"].less))
        self.near(hurt(play(who("Ghostus"), rounds=4), "Ghostus"), [HIT, scared, scared / 2, scared])

    def test_lick_o_wisp(self):
        self.chance(P["Lick O'Wisp"].chance, lambda r: len(events(r, "skip")), rounds=2)(who("Lick O'Wisp"))

    def test_hexcat(self):
        self.chance(P["Hexcat"].chance, lambda r: len(events(r, "block")), rounds=2)(who("Hexcat"))

    def test_gloomy(self):
        step = P["Gloomy"].step
        result = play(who("Gloomy"), rounds=2)
        self.assertEqual(hits_by(result, "Gloomy"), [HIT, hit(100 * (1 + step))])
        self.assertEqual(hurt(result, "Gloomy"), [HIT, hit(100 * (1 - step))])

    def test_eyewing(self):
        e = P["Eyewing"]
        foes = [boss(dodge=600), boss(hp=300, dodge=600, row=BACK)]  # the weakest, even behind
        result = play(who("Eyewing"), other(), foes=foes, rounds=2, roll=0.3)
        self.assertEqual([e.target.max_hp for e in events(result, "attack")], [300] * 4)
        self.near(hits_by(result, "Other"), [HIT * (1 + e.dmg)] * 2)
        self.assertEqual(hits_by(play(other(), foes=[boss(dodge=600)], roll=0.3), "Other"), [])

    def test_tenteye(self):
        t = P["Tenteye"]
        result = play(who("Tenteye"))
        self.near(hits_by(result, "Tenteye"), [HIT, HIT * t.mult])
        self.near(amounts(result, "effect"), [100 * t.dose])

    def test_mimic(self):
        m = P["Mimic"]
        result = play(who("Mimic"), other(), rounds=4)
        self.assertEqual(len(hurt(result, "Mimic")), 2)  # the sweep, then as anyone
        self.near(hits_by(result, "Mimic"), [HIT, HIT, HIT * m.times, HIT])
        # Alone, there's nobody else to attack.
        self.assertEqual(len(hurt(play(who("Mimic")), "Mimic")), 1)

    def test_gigaraven(self):
        g = P["Gigaraven"]
        self.near(hits_by(play(who("Gigaraven"), other(), foes=wounded(1000, 300)), "Other"), [HIT * (1 + g.dmg)])
        # The one brought under the threshold is marked, once.
        sim = _Fight([who("Gigaraven"), other()], [boss(), wounded(1000, round(1000 * g.below) + 10)], Dice(), 1)
        sim.powers[0].start()
        self.assertFalse(sim.has_mark())
        sim.hit(sim.team[1], sim.enemies[1])
        self.assertIs(sim.marked, sim.enemies[1])
        self.assertIs(sim.pick(sim.team[0]), sim.enemies[1])
        sim.mark(sim.enemies[0], "encre", sim.team[0])
        sim.hit(sim.team[1], sim.enemies[1])
        self.assertIs(sim.marked, sim.enemies[0])

    def test_spectrula(self):
        s = P["Spectrula"]
        result = play(who("Spectrula"), other(), foes=[boss(), boss()])
        self.near(amounts(result, "effect"), [HIT * s.share] * 2)
        self.assertTrue(all(e.target is result.enemies[1] for e in events(result, "effect")))
        self.near(hits_by(play(who("Spectrula")), "Spectrula"), [HIT * (1 + s.alone)])

    def test_atrox(self):
        self.assertEqual(rounds_with(play(who("Atrox", hp=80), rounds=4), "block"), [2, 3])

    def test_carrionfang(self):
        c = P["Carrionfang"]
        result = play(who("Carrionfang"), foes=[boss(hp=10), boss()], rounds=2)
        self.assertEqual(amounts(result, "heal"), [min(2 * HIT, 1000 * c.heal)])
        self.assertEqual(hits_by(result, "Carrionfang"), [10, hit(100 * (1 + c.atk))])

    def test_velz(self):
        ray = HIT * P["Velz"].mult
        self.near(hits_by(play(who("Velz")), "Velz"), [HIT, ray, ray])
        result = play(who("Velz"), foes=[boss(), boss(), boss()])
        self.assertEqual([e.target is t for e, t in zip(events(result, "attack"), result.enemies)], [True] * 3)

    def test_merem(self):
        weak = 100 * (1 - P["Merem"].less)
        self.assertEqual(hurt(play(who("Merem"), foes=chief("Daidarabotchi"), rounds=6), "Merem"),
                         [hit(weak), hit(weak), hit(weak, mult=0.5), HIT, HIT, HIT])

    def test_drakenvamp(self):
        self.assertEqual(amounts(play(other(), who("Drakenvamp")), "heal"), [min(HIT, HIT * P["Drakenvamp"].steal)])

    def test_ossuarion(self):
        # Nobody attacks in round 2 (Sablier d'Ymir): the skeleton falls by itself.
        result = play(other(hp=100, defense=1), who("Ossuarion", items=("ere_glaciaire",)), foes=boss(attack=200), rounds=4)
        self.assertEqual([r.team_hp[0] for r in result.rounds], [100 * P["Ossuarion"].share, 0, 0, 0])
        self.assertEqual(len(events(result, "revive")), 1)

    def test_cerberus(self):
        result = play(other(hp=10), who("Cerberus"), rounds=2)
        self.assertEqual([r.team_hp[0] for r in result.rounds], [1, 0])

    # ------------------------------------------------ the zodiac

    def test_aries(self):
        a = P["Aries"]
        result = play(who("Aries"), foes=[boss(hp=10), boss()])
        self.assertEqual([e.kind for e in result.rounds[0].events], ["attack", "fall", "attack", "hurt"])
        self.near(hits_by(result, "Aries"), [10, HIT * (1 + a.dmg)])

    def test_leo(self):
        leo = P["Leo"]
        self.assertEqual(hits_by(play(who("Leo"), other()), "Other"), [hit(100 * (1 + leo.front))])
        self.assertEqual(hits_by(play(who("Leo", row=BACK), other()), "Other"), [hit(100 * (1 + leo.base))])

    def test_sagittarius(self):
        result = play(who("Sagittarius", row=BACK), other(), foes=boss(dodge=600), roll=0.3)
        self.near(hits_by(result, "Sagittarius"), [hit(defense=1, mult=(1 + P["Sagittarius"].dmg) * BACK_DAMAGE)])
        self.assertEqual(hits_by(play(who("Sagittarius")), "Sagittarius"), [HIT])  # in front, nothing

    def test_taurus(self):
        t = P["Taurus"]
        result = play(who("Taurus"), foes=chief("Ymir"), rounds=2)
        self.assertEqual(hits_by(result, "Taurus"), [hit(100 * (1 + t.atk))] * 2)  # not frozen in round 2
        self.assertEqual(hurt(result, "Taurus"), [0, 0])

    def test_virgo(self):
        self.assertEqual(hurt(play(who("Virgo"), rounds=2), "Virgo"), [HIT, max(0, 2 * HIT - 1000 * P["Virgo"].heal)])

    def test_capricorn(self):
        step = P["Capricorn"].step
        result = play(who("Capricorn"), rounds=2)
        self.assertEqual(hits_by(result, "Capricorn"), [hit(100 * (1 + step)), hit(100 * (1 + 2 * step))])
        self.assertEqual(hurt(result, "Capricorn")[1], hit(defense=100 * (1 + 2 * step)))

    def test_gemini(self):
        result = play(who("Gemini"))
        share = P["Gemini"].share
        self.assertEqual(hits_by(result, "Jumeau de Gemini"), [hit(100 * share)])
        self.assertEqual(member(result, "Jumeau de Gemini").max_hp, 1000 * share)

    def test_libra(self):
        lost = hit(1000)
        result = play(other(), who("Libra"), foes=boss(attack=1000))
        self.near(result.rounds[0].team_hp, [(2000 - lost) / 2 + 1000 * P["Libra"].heal] * 2)

    def test_aquarius(self):
        result = play(who("Aquarius"), rounds=3)
        self.assertEqual(amounts(result, "heal"), [min(125, 1000 * P["Aquarius"].heal)])
        self.assertEqual(rounds_with(result, "heal"), [3])
        # What serves once can again, "once per ally" included.
        sim = _Fight([who("Aquarius"), who("Grumblehorn"), who("Cerberus"), who("Ossuarion")], [boss()], Dice(), 1)
        for power in sim.powers:
            if "start" in power.hooked:
                power.start()
        grumble, cerberus = (next(p for p in sim.powers if p.creature == n) for n in ("Grumblehorn", "Cerberus"))
        self.assertEqual([grumble.save(grumble.owner), cerberus.save(cerberus.owner)], [True, True])
        self.assertEqual([grumble.save(grumble.owner), cerberus.save(cerberus.owner)], [False, False])
        sim.recharge()
        self.assertEqual([grumble.save(grumble.owner), cerberus.save(cerberus.owner)], [True, True])

    def test_cancer(self):
        self.assertEqual(hurt(play(other(hp=100), who("Cancer")), "Other"), [100 * P["Cancer"].cap])

    def test_scorpio(self):
        dose = 100 * P["Scorpio"].dose
        self.near(amounts(play(who("Scorpio"), rounds=3), "effect"), [dose, 2 * dose, 3 * dose])

    def test_pisces(self):
        p = P["Pisces"]
        result = play(other(), who("Pisces"), rounds=2)
        self.assertEqual(hits_by(result, "Other"), [hit(100 * (1 + p.atk)), HIT])
        self.assertEqual((rounds_with(result, "heal"), amounts(result, "heal")), ([2], [min(2 * HIT, 1000 * p.heal)]))

    def test_ophiuchus(self):
        result = play(who("Ophiuchus"), who("Leo", row=BACK), who("Loamy"))
        atk = P["Leo"].base + P["Leo"].front + 2 * P["Ophiuchus"].atk  # Leo's, then the same from the front
        self.assertEqual(hits_by(result, "Ophiuchus"), [hit(100 * (1 + atk))])

    # ------------------------------------------------ the zones' bosses

    def test_jubokko(self):
        result = play(other(), foes=chief("Jubokko", hp=1000), rounds=2)
        self.assertEqual(result.rounds[-1].enemy_hp, [1000 - 2 * HIT + 1000 * P["Jubokko"].heal])

    def test_daidarabotchi(self):
        self.assertEqual(hurt(play(other(), foes=chief("Daidarabotchi"), rounds=3), "Other"), [HIT] * 3)

    def test_leviathan(self):
        result = play(other("Front"), other(row=BACK), foes=chief("Leviathan"))
        self.near(hurt(result, "Front") + hurt(result, "Other"), [HIT, HIT * P["Leviathan"].mult])

    def test_tremorak(self):
        result = play(other(), foes=chief("Tremorak"), rounds=3)
        self.assertEqual([rounds_with(result, k) for k in ("hurt", "attack")], [[1, 3], [1, 3]])
        self.near(hurt(result, "Other"), [HIT, HIT / 2 * (1 + P["Tremorak"].more)])

    def test_ymir(self):
        self.assertEqual(rounds_with(play(other(), foes=chief("Ymir"), rounds=3), "attack"), [1, 3])

    def test_moltenbrood(self):
        m = P["Moltenbrood"]
        result = play(other(), foes=chief("Moltenbrood", hp=1000, row=BACK), rounds=3)
        self.assertEqual([len([hp for hp in r.enemy_hp if hp >= 0]) for r in result.rounds], [1, 1, 2])
        self.assertEqual(events(result, "attack")[-1].target.name, "Petit de Moltenbrood")
        self.near(hurt(result, "Other")[2:], sorted([HIT * m.dmg, HIT / 2 * BACK_DAMAGE]))
        # They stand in front of her.
        young = [e for e in result.enemies if e is not result.boss]
        self.assertEqual({e.row for e in young}, {1})
        self.assertIs(result.enemies[-1], result.boss)

    def test_shaccad_yoggoth(self):
        s = P["Shaccad'Yoggoth"]
        for roll, mad in ((s.chance - 0.01, True), (s.chance + 0.01, False)):
            result = play(other("Mad"), other(), foes=chief("Shaccad'Yoggoth"), roll=roll)
            self.assertEqual(hits_by(result, "Mad"), [] if mad else [HIT])
            self.near(hurt(result, "Other"), [1000 * s.share] if mad else [])


class RuleTests(unittest.TestCase):
    def test_the_data(self):
        names = {e["name"]: e for e in ENTRIES}
        for name, power in POWERS.items():
            entry = names[name]
            self.assertTrue(power.hooked, name)
            self.assertEqual(power.boss, bool(entry.get("boss")), name)
            self.assertEqual(power.sign, entry["rarity"] == "dinosaur" and name != "Ophiuchus", name)
            text = power.effect()
            self.assertNotRegex(text, r"[{}]", name)
            self.assertIsNone(re.search(r"(?<![\d,])0 (%|points)|\d\.\d", text), text)
            self.assertNotRegex(text, "premier ennemi(?! qui)")  # they have no order
            self.assertLessEqual(len(text), 200, name)
        for power in POWERS.values():  # a misspelled hook would never be called
            public = {k for k in vars(power) if callable(getattr(power, k)) and not k.startswith("_")}
            self.assertLessEqual(public, set(HOOKS), power.creature)
        # Every other creature has its text in the data: the raids' bosses.
        self.assertEqual({n for n in names if n not in POWERS}, {n for n, e in names.items() if e["zone"] == "raid"})

    def test_two_copies_do_not_add_up(self):
        self.assertEqual(working_abilities([("A",), ("B",), ("A", "C"), ("A", "A")]), [("A",), ("B",), ("C",), ("A",)])
        once = hit(100 * (1 + P["Leo"].front))
        self.assertEqual(hits_by(play(who("Leo"), who("Leo"), other()), "Other"), [once])

    def test_it_stops_with_its_creature(self):
        result = play(who("Leo", hp=10), other())
        self.assertEqual(hits_by(result, "Other"), [HIT])

    def test_only_the_bosses_use_theirs_among_the_enemies(self):
        for foe in (fighter("Leo", abilities=("Leo",)), fighter("Leo", abilities=("Leo",), boss=True),
                    fighter("Jubokko", 1000, abilities=("Jubokko",))):
            self.assertEqual(play(other(), foes=foe, rounds=2).ability_stats, {})
            self.assertEqual(foe.hp, foe.max_hp - 2 * HIT)
        self.assertEqual(play(who("Jubokko")).ability_stats, {})  # nor a team a boss's

    def test_a_stunned_enemy_then_resists(self):
        sim = _Fight([other()], [boss()], Dice(), 1)
        [enemy] = sim.enemies
        sim.number = 1
        self.assertEqual([sim.stun(enemy), sim.stun(enemy)], [True, False])
        sim.number = 2
        sim.enemies_turn()
        lost = []
        for number in range(2, 6):
            sim.number = number
            lost.append(sim.stun(enemy))
        self.assertEqual(lost, [False, False, True, False])

    def test_enemies_keep_some_attack(self):
        sim = _Fight([other()], [boss()], Dice(), 1)
        sim.enemies[0].cuts[1] = 5
        self.assertEqual(sim.enemy_attack(sim.enemies[0]), 100 * MIN_ATTACK)

    def test_the_mutations(self):
        self.assertEqual(len(MUTATIONS), 119)
        # Any of them can be received at any moment of a fight.
        for name in MUTATIONS:
            for number in (0, 4):
                sim = _Fight([other(), other("B", row=BACK)], [boss(hp=2000), chief("Ymir", hp=2000)], random.Random(1), 9)
                sim.number = number
                sim.grant(sim.team[0], name)
                self.assertTrue(sim.play().rounds, name)


class FuzzTests(unittest.TestCase):
    """Random teams with their abilities and items, against the bosses with
    theirs and enemies whose ability can be taken."""

    def test_what_always_holds(self):
        chiefs = [n for n, p in POWERS.items() if p.boss]
        rarities = list(STAT_BASE)
        for seed in range(1400):
            rng = random.Random(seed)
            random.seed(seed)
            rarity = rng.choice(rarities)

            def enemy(name, **more):
                who = Animal(name=name, scientific_name=name, rarity=rarity, world=2, taxa="|balanced|")
                return enemy_fighter(who, rng.choice((0.2, 1, 5)), rng.choice((1, 5, 15)), **more)

            enemies = [enemy(rng.choice(MUTATIONS)) for _ in range(rng.randint(0, 3))]
            enemies.insert(rng.randint(0, len(enemies)), enemy(chiefs[seed % len(chiefs)], boss=True))
            team = random_team(rng, rarity, rng.randint(1, 6))
            with self.subTest(seed=seed, team=[f.abilities for f in team]):
                result = simulate(team, enemies, rng)
                self.assertLessEqual(len(result.rounds), MAX_ROUNDS + 1)
                shown = [-1 if e.absent else e.max_hp for e in result.enemies]
                size = len(result.team)
                self.assertEqual(len(result.initial_team_hp), size)
                for round_ in result.rounds:
                    self.assertEqual((len(round_.team_hp), len(round_.enemy_hp)), (size, len(result.enemies)))
                    self.assertTrue(all(0 <= hp <= cap for hp, cap in zip(round_.team_hp, round_.team_max_hp)))
                    for e in round_.events:
                        self.assertEqual(len(e.hp), size + len(result.enemies))
                        self.assertTrue(all(-1 <= hp <= f.max_hp for hp, f in zip(e.hp, result.fighters)))
                        for foe, before, now in zip(result.enemies, shown, e.hp[size:]):
                            # Only Jubokko heals, and only the young arrive.
                            if now > before:
                                self.assertTrue(foe.name == "Jubokko" or before == -1, foe.name)
                        shown = list(e.hp[size:])
                self.assertEqual(result.won, not any(hp > 0 for hp in shown))
                self.assertEqual(result.won, not any(e.alive for e in result.enemies))
                if len([r for r in result.rounds if r.header.startswith("**Tour")]) < MAX_ROUNDS:
                    self.assertTrue(result.won or not any(f.alive for f in result.team))
                if "Jubokko" not in (e.name for e in enemies):
                    dealt = sum(e.amount for e in events(result, "attack", "crit", "effect"))
                    self.assertEqual(result.damage, dealt)
                for stats in result.ability_stats.values():
                    self.assertTrue(all(isinstance(v, int) and v > 0 for v in stats.values()), stats)


if __name__ == "__main__":
    unittest.main()
