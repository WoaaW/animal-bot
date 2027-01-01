"""One test per item (bot/items.py), each on a fight small enough to work out
by hand: allies and boss have 100 in attack and defense, so a hit does 50, and
`Dice` replaces chance. Magnitudes come from the items' own constants, so
tuning them there breaks nothing; what's tested is when and to whom an effect
applies."""
import unittest

import support  # noqa: F401  first: it sets the environment

from bot import items as it
from bot.abilities import POWERS
from bot.combat import (
    BACK, BACK_DAMAGE, CRIT_MULT, FRONT, MUTATIONS, _Fight, team_fighter, team_slots, working_items,
)
from bot.items import ITEM, ITEMS
from bot.models import Animal, Rescue
from test_combat import ALWAYS, NEVER, Dice, boss, events, fighter, hits_by, simulate


def hit(attack=100.0, defense=100.0, mult=1.0):
    return round(attack * attack / (attack + defense) * mult)


HIT = hit()  # 50


def ally(*kinds, name="Holder", **stats):
    return fighter(name, items=kinds, **stats)


def other(name="Other", **stats):
    return fighter(name, **stats)


def fight(*team, rounds=1, roll=NEVER, enemy=None, dice=None, pool=None):
    return simulate(list(team), enemy or boss(), dice or Dice(roll), rounds, pool=pool)


def hurt(result, name="Holder"):
    """The damage each of the boss's hits did to that fighter."""
    return [e.amount for e in events(result, "hurt") if e.target.name == name]


def member(result, name="Holder"):
    return next(f for f in result.team if f.name == name)


class ItemTests(unittest.TestCase):
    """test_<kind> for every kind: test_every_item_has_its_test checks it."""

    def test_every_item_has_its_test(self):
        self.assertEqual([k.key for k in ITEMS if not hasattr(self, f"test_{k.key}")], [])

    def assertChance(self, kind, tenths, event, **stats):
        """`kind` adds that many tenths of a percent to a chance."""
        for roll, count in ((tenths / 1000 - 0.001, 1), (tenths / 1000 + 0.001, 0)):
            self.assertEqual(len(events(fight(ally(kind, **stats), roll=roll), event)), count, roll)

    # ------------------------------------------------------------ common

    def test_silex(self):
        self.assertEqual(hits_by(fight(ally("silex"), other()), "Holder"), [hit(100 * (1 + it.SILEX_ATK))])
        self.assertEqual(hits_by(fight(ally("silex"), other()), "Other"), [HIT])

    def test_eclat_carapace(self):
        self.assertEqual(hurt(fight(ally("eclat_carapace"))), [hit(defense=100 * (1 + it.CARAPACE_DEF))])

    def test_os_moelle(self):
        result = fight(ally("os_moelle"), other())
        self.assertEqual(member(result).max_hp, round(1000 * (1 + it.MOELLE_HP)))
        self.assertEqual(member(result, "Other").max_hp, 1000)

    def test_duvet(self):
        self.assertChance("duvet", it.DUVET_DODGE, "dodge")

    def test_baies(self):
        result = fight(ally("baies", attack=1), rounds=2)
        self.assertEqual(result.rounds[0].team_hp, [1000 - HIT + round(1000 * it.BAIES_HEAL)])
        self.assertEqual(result.rounds[1].team_hp, [1000 - 2 * (HIT - round(1000 * it.BAIES_HEAL))])

    def test_braise(self):
        self.assertEqual(hits_by(fight(ally("braise"), rounds=3), "Holder"), [hit(mult=it.BRAISE_FIRST), HIT, HIT])

    def test_peau(self):
        # The sweep (round 3) only, at half damage.
        self.assertEqual(hurt(fight(ally("peau"), rounds=3)), [HIT, HIT, hit(mult=0.5 * it.PEAU_SWEEP)])

    def test_tendon(self):
        result = fight(ally("tendon", hp=10**6), rounds=10)
        self.assertEqual(len(hits_by(result, "Holder")), int(10 * (1 + it.TENDON_SPEED) + 1e-9))

    def test_obsidienne(self):
        self.assertChance("obsidienne", it.OBSIDIENNE_CRIT, "crit")

    # ------------------------------------------------------------ uncommon

    def test_croc_lait(self):
        strong = hit(mult=it.CROC_LAIT_DMG)
        expected = [strong] * it.CROC_LAIT_ROUNDS + [HIT] * (10 - it.CROC_LAIT_ROUNDS)
        # Whatever is left of the shared pool: arriving first is no advantage.
        for left in (10**6, 400_000, 0):
            result = fight(ally("croc_lait"), rounds=10, pool=left)
            self.assertEqual(hits_by(result, "Holder"), expected, left)

    def test_coquille_oeuf(self):
        result = fight(ally("coquille_oeuf"), rounds=2)
        self.assertEqual((len(events(result, "block")), hurt(result)), (1, [HIT]))

    def test_cuir_epineux(self):
        thorns = events(fight(ally("cuir_epineux", hp=10**5), enemy=boss(attack=1000)), "effect")
        self.assertEqual([e.amount for e in thorns], [round(hit(1000) * it.CUIR_REFLECT)])

    def test_racine(self):
        # 120 hit points, 50 a hit: below half after the second, once only.
        result = fight(ally("racine", hp=120, attack=1), rounds=2)
        self.assertEqual([e.amount for e in events(result, "heal")], [round(120 * it.RACINE_HEAL)])
        self.assertEqual(result.rounds[1].team_hp, [20 + round(120 * it.RACINE_HEAL)])
        result = fight(ally("racine", hp=1000, attack=1, defense=0), enemy=boss(attack=200), rounds=8)
        self.assertEqual(len(events(result, "heal")), 1)

    def test_galet(self):
        self.assertEqual(hurt(fight(ally("galet"))), [hit(defense=100 * (1 + it.GALET_DEF))])
        self.assertEqual(hurt(fight(ally("galet", row=BACK))), [HIT])

    def test_dent_requin(self):
        self.assertChance("dent_requin", it.DENT_CRIT, "crit")
        result = fight(ally("dent_requin", crit=1000, speed=200), other())
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=CRIT_MULT)] * 2)
        self.assertEqual(hits_by(result, "Other"), [hit(mult=1 + it.DENT_RELAY)])
        self.assertEqual(len([e for e in events(result, "item") if "Dent de Razormaw" in e.text]), 1)

    def test_ambre_poisseuse(self):
        # Three attacks a round, no sweep in the first two.
        result = fight(ally("ambre_poisseuse", speed=300), rounds=2)
        self.assertEqual(hurt(result), [HIT, hit(100 * (1 - 3 * it.AMBRE_STEP))])
        result = fight(ally("ambre_poisseuse", speed=3000), rounds=2)
        self.assertEqual(hurt(result)[1], hit(100 * (1 - it.AMBRE_MAX)))

    def test_empreinte(self):
        self.assertEqual(hits_by(fight(ally("empreinte", row=BACK)), "Holder"), [hit(100 * (1 + it.EMPREINTE_ATK))])
        self.assertEqual(hits_by(fight(ally("empreinte")), "Holder"), [HIT])

    def test_bulle(self):
        team = [ally("bulle", row=BACK), other("Frail", hp=100), other("Third", row=BACK)]
        result = fight(*team)
        shield = round(100 * it.BULLE_SHIELD)
        self.assertEqual((hurt(result, "Frail"), result.item_stats["bulle"]), ([HIT - shield], {"dégâts absorbés": shield}))
        self.assertIn("protège Frail", events(result, "item")[0].text)
        # Nobody left to protect, a boss having struck first: no crash.
        self.assertFalse(fight(ally("bulle", hp=1), enemy=boss()).won)
        sim = _Fight([ally("bulle")], [boss()], Dice(), 1)
        sim.team[0].hp = 0
        sim.unpack()
        self.assertEqual(sim.events, [])
        # Its holder when it's the frailest, never the clone; next to its own shield.
        result = fight(ally("bulle", "bouclier_ecailles", hp=100), other(row=BACK, items=("moustique",)), enemy=boss(hp=100))
        own = round(100 * it.BOUCLIER_SHIELD)
        self.assertEqual(hurt(result), [max(0, HIT - shield - own)])
        self.assertEqual(result.item_stats["bulle"], {"dégâts absorbés": shield})
        self.assertEqual(result.item_stats["bouclier_ecailles"], {"dégâts absorbés": min(own, HIT - shield)})

    # ------------------------------------------------------------ rare

    def test_suie(self):
        burn = round(100 * it.SUIE_PCT)
        result = fight(ally("suie", hp=10**6), rounds=4)  # renewed by each hit, never piled up
        self.assertEqual([e.amount for e in events(result, "effect")], [burn] * 4)
        result = fight(ally("suie", hp=10**6, speed=34), rounds=5)  # one hit, in round 3
        self.assertEqual([len([e for e in r.events if e.kind == "effect"]) for r in result.rounds],
                         [0, 0, *[1] * it.SUIE_ROUNDS, *[0] * (3 - it.SUIE_ROUNDS)])
        result = fight(ally("suie"), other(items=("suie",)))
        self.assertEqual([e.amount for e in events(result, "effect")], [2 * burn])
        self.assertEqual(result.item_stats["suie"], {"dégâts directs": 2 * burn})

    def test_encre(self):
        more = 1 + it.ENCRE_DMG
        # The holder's hit marks; the others attack that enemy, even from behind it.
        front, back = boss(hp=10**6), boss(hp=120, row=BACK)
        sim = _Fight([ally("encre"), other()], [front, back], Dice(), 1)
        self.assertIsNone(sim.marked)
        sim.hit(sim.team[0], back)
        self.assertIs(sim.marked, back)
        self.assertIs(sim.pick(sim.team[1]), back)
        sim.hit(sim.team[0], front)  # one mark at a time, until it falls
        self.assertIs(sim.marked, back)
        sim.hit(sim.team[1], back)
        sim.hit(sim.team[1], back)
        self.assertFalse(back.alive or sim.has_mark())
        self.assertIs(sim.pick(sim.team[1]), front)
        sim.hit(sim.team[0], front)
        self.assertIs(sim.marked, front)
        # The hit that marks gets nothing, the whole team's next ones do.
        result = fight(ally("encre", hp=10**6), other(hp=10**6), rounds=2)
        self.assertEqual(hits_by(result, "Holder"), [HIT, hit(mult=more)])
        self.assertEqual(hits_by(result, "Other"), [hit(mult=more)] * 2)
        self.assertEqual(len(events(result, "mark")), 1)
        self.assertEqual(result.item_stats["encre"]["ennemis marqués"], 1)

    def test_os_grave(self):
        def copy(name, items=()):
            who = Animal(name=name, scientific_name=name, taxa="|foret|", rarity="rare", world=2)
            made = team_fighter(Rescue(appeal=3), who, FRONT, items)
            made.hp = made.max_hp = 1000
            made.attack = made.defense = made.speed = 100
            made.dodge = made.crit = 0
            return made

        fangrot = 1 + POWERS["Nipwing"].dmg
        self.assertEqual(hits_by(fight(copy("Loamy", [("os_grave", "Nipwing")])), "Loamy"), [hit(mult=fangrot)])
        self.assertEqual(hits_by(fight(copy("Loamy")), "Loamy"), [HIT])
        # Its own creature's ability again adds up: only two copies don't.
        self.assertEqual(hits_by(fight(copy("Nipwing", [("os_grave", "Nipwing")])), "Nipwing"),
                         [hit(mult=1 + 2 * POWERS["Nipwing"].dmg)])

    def test_resine(self):
        # Heals the most wounded, here not its holder.
        result = fight(other(attack=1, hp=500), ally("resine", row=BACK), rounds=2)
        healed = [(e.target.name, e.amount) for e in events(result, "heal")]
        self.assertEqual(healed, [("Other", round(500 * it.RESINE_HEAL))] * 2)
        result = fight(other(hp=500), ally("resine", row=BACK), enemy=boss(attack=400))
        self.assertEqual([e.amount for e in events(result, "heal")], [round(500 * it.RESINE_HEAL)])

    def test_resine_with_nobody_left(self):
        result = fight(ally("resine", hp=1, abilities=("Bonehusk",)))
        self.assertFalse(result.won)
        self.assertEqual(len(hits_by(result, "Holder")), 1)  # its last blow, healing nobody

    def test_pierre_aiguiser(self):
        result = fight(ally("pierre_aiguiser"), other())
        self.assertEqual(hits_by(result, "Holder"), [hit(defense=100 * (1 - it.AIGUISER_PIERCE))])
        self.assertEqual(hits_by(result, "Other"), [HIT])

    def test_ammonite(self):
        result = fight(ally("ammonite", hp=10**6), rounds=2 * it.AMMONITE_EVERY)
        per_round = [sum(e.kind == "attack" for e in r.events) for r in result.rounds]
        self.assertEqual(per_round, ([1] * (it.AMMONITE_EVERY - 1) + [2]) * 2)

    def test_bouclier_ecailles(self):
        result = fight(ally("bouclier_ecailles", hp=300), rounds=2)  # a shield of 75
        self.assertEqual(round(300 * it.BOUCLIER_SHIELD), 75)
        self.assertEqual(hurt(result), [0, 25])
        self.assertEqual(result.rounds[1].team_hp, [275])

    def test_cri_ralliement(self):
        result = fight(other(hp=1), ally("cri_ralliement", row=BACK), other("Third", hp=1), rounds=2)
        self.assertEqual(
            hits_by(result, "Holder"),
            [hit(100 * (1 + it.RALLIEMENT_ATK), mult=BACK_DAMAGE), hit(100 * (1 + 2 * it.RALLIEMENT_ATK))],
        )

    def test_dard(self):
        result = fight(ally("dard", hp=10**6), rounds=it.DARD_STACKS + 2)
        stacks = [*range(1, it.DARD_STACKS + 1), it.DARD_STACKS, it.DARD_STACKS]
        self.assertEqual([e.amount for e in events(result, "effect")], [round(100 * it.DARD_PCT * n) for n in stacks])

    def test_peinture(self):
        # The whole team, and more for the healed.
        plain = hit(100 * (1 + it.PEINTURE_ATK))
        result = fight(ally("peinture"), other())
        self.assertEqual((hits_by(result, "Holder"), hits_by(result, "Other")), ([plain], [plain]))
        result = fight(other(items=("baies",)), ally("peinture"), rounds=2)
        self.assertEqual(hits_by(result, "Other"), [plain, hit(100 * (1 + it.PEINTURE_ATK), mult=1 + it.PEINTURE_RELAY)])
        # Only a living holder can grant a bonus.
        result = fight(ally("peinture", hp=1), other(items=("baies",)), rounds=3)
        self.assertEqual(hits_by(result, "Other"), [HIT] * 3)
        self.assertTrue(all(ITEM["peinture"].label not in e.text for e in events(result, "item")))

    # ------------------------------------------------------------ epic

    def test_oeuf_fossile(self):
        result = fight(ally("oeuf_fossile", hp=40), rounds=2)
        self.assertEqual(len(events(result, "revive")), 1)
        self.assertEqual(result.rounds[0].team_hp, [round(40 * it.OEUF_REVIVE)])
        self.assertEqual(result.rounds[1].team_hp, [0])

    def test_griffe_faucille(self):
        self.assertChance("griffe_faucille", it.GRIFFE_CRIT, "crit")
        result = fight(ally("griffe_faucille", crit=1000), other(crit=1000))
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=it.GRIFFE_MULT)])
        self.assertEqual(hits_by(result, "Other"), [hit(mult=CRIT_MULT)])

    def test_coeur_lave(self):
        self.assertEqual(
            hits_by(fight(ally("coeur_lave"), rounds=4), "Holder"),
            [hit(100 * (1 + it.LAVE_STEP * n)) for n in (1, 2, 3, 4)],
        )

    def test_corne_defi(self):
        result = fight(other(), ally("corne_defi", row=BACK), rounds=2)
        self.assertEqual(hurt(result), [hit(defense=100 * (1 + it.CORNE_DEF))] * 2)
        self.assertEqual(hurt(result, "Other"), [])
        self.assertEqual(member(result).max_hp, round(1000 * (1 + it.CORNE_HP)))

    def test_machoire(self):
        # The others' hits gain too, from the very next one.
        result = fight(ally("machoire"), other())
        self.assertEqual(hits_by(result, "Holder"), [HIT])
        self.assertEqual(hits_by(result, "Other"), [hit(defense=100 * (1 - it.MACHOIRE_STEP))])
        self.assertEqual(
            hits_by(fight(ally("machoire", speed=2000)), "Holder")[-1], hit(defense=100 * (1 - it.MACHOIRE_MAX)))

    def test_reflet_glace(self):
        self.assertChance("reflet_glace", it.REFLET_DODGE, "dodge")
        # It dodges (the boss, without dodge, is still hit), then strikes back.
        result = fight(ally("reflet_glace"), roll=0.1)
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=it.REFLET_DMG), HIT])

    def test_hurlement(self):
        result = fight(ally("hurlement"), other(), rounds=it.HURLEMENT_ROUNDS + 2)
        expected = [hit(100 * (1 + it.HURLEMENT_ATK))] * it.HURLEMENT_ROUNDS + [HIT] * 2
        self.assertEqual((hits_by(result, "Holder"), hits_by(result, "Other")), (expected, expected))

    def test_fougere(self):
        result = fight(ally("fougere", hp=500), other(hp=500), rounds=2)
        # Nothing to heal in round 1; in round 2, what the boss did.
        self.assertEqual([[e.amount for e in r.events if e.kind == "heal"] for r in result.rounds],
                         [[], [round(500 * it.FOUGERE_HEAL)]])
        fallen = fight(ally("fougere", hp=1), other(hp=500), rounds=3)
        self.assertEqual(events(fallen, "heal"), [])

    def test_orbe_sang(self):
        result = fight(ally("orbe_sang"), rounds=2)
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=it.ORBE_DMG)] * 2)
        self.assertEqual(result.rounds[1].team_hp, [1000 - 2 * (HIT + round(1000 * it.ORBE_COST))])
        # Its cost never knocks it out.
        self.assertEqual(fight(ally("orbe_sang", hp=HIT + 1)).rounds[0].team_hp, [1])

    def test_criniere(self):
        result = fight(ally("criniere", hp=10**6), other(hp=10**6), rounds=it.CRINIERE_ROUNDS + 1)
        for name in ("Holder", "Other"):
            self.assertEqual(hits_by(result, name), [hit(mult=1 + it.CRINIERE_DMG)] * it.CRINIERE_ROUNDS + [HIT])
        self.assertEqual([e.amount for e in events(result, "effect")], [round(100 * it.CRINIERE_PCT)] * it.CRINIERE_ROUNDS)
        # Both burns of one holder.
        result = fight(ally("criniere", "suie"))
        self.assertEqual([e.amount for e in events(result, "effect")], [round(100 * (it.CRINIERE_PCT + it.SUIE_PCT))])

    def test_oeil_fetero(self):
        result = fight(ally("oeil_fetero", hp=10**6), other(row=BACK, hp=10**6), rounds=4)
        more = 1 + it.OEIL_DMG
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=more), hit(mult=more), HIT, HIT])
        self.assertEqual(hits_by(result, "Other"), [hit(mult=BACK_DAMAGE * m) for m in (more, more, 1, 1)])
        self.assertEqual([len([e for e in r.events if e.kind == "skip"]) for r in result.rounds], [0, 1, 0, 0])  # once a fight
        self.assertEqual(result.item_stats["oeil_fetero"]["ennemis étourdis"], 1)
        # Frozen by the Sablier d'Ymir counts too.
        result = fight(ally("oeil_fetero", row=BACK), other(items=("ere_glaciaire",), hp=10**6), rounds=2)
        self.assertEqual(hits_by(result, "Other"), [HIT, hit(mult=more)])

    # ------------------------------------------------------------ legendary

    def test_crane_ancetre(self):
        dmg = POWERS["Nipwing"].dmg
        result = fight(ally("crane_ancetre", abilities=("Nipwing",)), other(abilities=("Sagittarius",), row=BACK))
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=1 + 2 * dmg)])  # the holder's only
        self.assertEqual(hits_by(result, "Other"),
                         [hit(defense=1, mult=(1 + POWERS["Sagittarius"].dmg) * BACK_DAMAGE)])

    def test_fulgurite(self):
        team = [ally("fulgurite", attack=1), *(other(f"O{n}", crit=1000 * (n == 0)) for n in range(4))]
        result = fight(*team)
        # O0's crit (not the holder's) calls two others, for free.
        strikes = [e.actor.name for e in events(result, "attack", "crit") if "foudroie" in e.text]
        self.assertEqual(strikes, ["Holder", "O1"])
        # The crits of free strikes call no one, or it would never end.
        result = fight(ally("fulgurite", crit=1000), other(crit=1000), other("Third", crit=1000))
        self.assertEqual(len(events(result, "crit")), 3 + it.FULGURITE_STRIKES)

    def test_coeur_volcan(self):
        result = fight(ally("coeur_volcan", hp=10**6), rounds=5)
        kinds = [[e.kind for e in r.events] for r in result.rounds]
        self.assertEqual(kinds[2], ["sweep", "hurt", "item", "attack", "attack"])
        self.assertEqual(kinds[3], ["skip", "attack"])  # stunned, once
        self.assertEqual(kinds[4], ["hurt", "attack"])
        self.assertEqual(hits_by(result, "Holder")[2], hit(mult=it.VOLCAN_DMG))

    def test_sang_froid(self):
        result = fight(ally("sang_froid", hp=60), other(hp=60), rounds=10)
        self.assertEqual([r.team_hp[0] for r in result.rounds[:3]], [10, 1, 0])
        self.assertTrue(member(result).sang_froid_used)
        self.assertTrue(member(result, "Other").sang_froid_used)
        self.assertFalse(any(f.alive for f in result.team))

    def test_plume_quetzal(self):
        result = fight(ally("plume_quetzal"), other(), rounds=3)
        swept = [e.target.name for e in result.rounds[2].events if e.kind == "hurt"]
        self.assertEqual(swept, ["Other"])
        back = fight(other(), ally("plume_quetzal", row=BACK), rounds=2)
        self.assertEqual(len(hits_by(back, "Holder")), int(2 * it.PLUME_SPEED))
        self.assertEqual(len(hits_by(result, "Holder")), 3)  # in front, no faster

    def test_instinct_horde(self):
        result = fight(ally("instinct_horde"), other(), other("Third"))
        strong = 100 * (1 + 3 * it.HORDE_STEP)
        self.assertEqual(hits_by(result, "Holder"), [hit(strong)])
        self.assertEqual(hurt(result), [hit(defense=strong)])
        self.assertEqual(hits_by(result, "Other"), [HIT])
        # Only those standing count.
        result = fight(other(hp=1), ally("instinct_horde", row=BACK))
        self.assertEqual(hits_by(result, "Holder"), [hit(100 * (1 + it.HORDE_STEP))])

    def test_souffle_glaciaire(self):
        weak = hit(100 * (1 - it.GLACIAIRE_ATK))
        result = fight(other(), ally("souffle_glaciaire", row=BACK), rounds=2)
        self.assertEqual(hurt(result, "Other"), [weak, weak])

    # ------------------------------------------------------------ mythic

    def test_meteorite(self):
        result = fight(ally("meteorite"), other(), rounds=3)
        taken = 2 * HIT + 2 * round(HIT / 2)
        self.assertEqual(result.rounds[-1].header, "**Impact !**")
        self.assertEqual([e.amount for e in result.rounds[-1].events], [round(taken * it.METEORITE_PCT)])
        self.assertEqual(result.damage, 6 * HIT + round(taken * it.METEORITE_PCT))

    def test_moustique(self):
        enemy = boss(attack=200, defense=50, damage_mult=3.0, body_hp=500)
        clone = fight(ally("moustique"), enemy=enemy).team[-1]
        self.assertTrue(clone.summoned)
        self.assertEqual(
            (clone.max_hp, clone.attack, clone.defense),
            tuple(round(x * it.CLONE_PCT) for x in (500, 200 * 3, 50)),
        )
        self.assertEqual(len(hits_by(fight(ally("moustique"), enemy=enemy), "Clone de Boss")), 1)

    def test_lazare(self):
        result = fight(ally("lazare", hp=40), rounds=2)
        self.assertEqual((len(events(result, "revive")), result.rounds[1].team_hp), (1, [0]))
        self.assertEqual(result.rounds[0].team_hp, [round(40 * it.LAZARE_REVIVE)])
        # Every ally, the holder fallen or not, but never the clone.
        result = fight(ally("lazare", hp=1), other(hp=1), rounds=4)
        self.assertEqual([e.target.name for e in events(result, "revive")], ["Holder", "Other"])

    def test_pangee(self):
        dmg = POWERS["Nipwing"].dmg
        result = fight(ally("pangee"), other(abilities=("Nipwing",)))
        self.assertEqual(hits_by(result, "Other"), [hit(mult=1 + 2 * dmg)])

    def test_ere_glaciaire(self):
        result = fight(ally("ere_glaciaire"), rounds=6)
        acted = [any(e.kind in ("hurt", "sweep") for e in r.events) for r in result.rounds]
        self.assertEqual(acted, [True, False] * 3)

    def test_carbonifere(self):
        giant = member(fight(ally("carbonifere"), other()))
        self.assertEqual((giant.max_hp, giant.attack, giant.defense), (round(1000 * it.CARBONIFERE_MULT),
                         round(100 * it.CARBONIFERE_MULT), round(100 * it.CARBONIFERE_MULT)))
        self.assertEqual(team_slots([("carbonifere", "silex"), (), ("silex",)]), 4)

    def test_chaine_alimentaire(self):
        result = fight(other(), ally("chaine_alimentaire"), rounds=2)
        first = 100 + HIT * it.CHAINE_PCT
        self.assertEqual(hits_by(result, "Holder")[0], hit(first))
        second = first + HIT * it.CHAINE_PCT
        self.assertEqual(hits_by(result, "Holder")[1], hit(second))

    def test_cambrien(self):
        order = iter(["Nipwing", "Mobun", "Loamy"])

        class Draws(Dice):
            def choice(self, options):
                return next(order) if options is MUTATIONS else options[0]

        result = fight(ally("cambrien"), other(), rounds=3, dice=Draws())
        dmg, atk = POWERS["Nipwing"].dmg, POWERS["Mobun"].atk
        # The first ability stays; the second (Mobun's sleep is over) adds up.
        self.assertEqual(hits_by(result, "Holder"), [hit(mult=1 + dmg), *[hit(100 * (1 + atk), mult=1 + dmg)] * 2])
        self.assertEqual(hits_by(result, "Other"), [HIT] * 3)
        # A shield received mid-fight is there at once, before round 3's sweep.
        self.assertEqual(hurt(result)[2], 0)
        self.assertEqual(result.item_stats["cambrien"], {"capacités gagnées": 3})

    def test_dernier_geant(self):
        result = fight(other(hp=1), ally("dernier_geant", row=BACK, hp=600), rounds=it.GEANT_ROUNDS + 1)
        # The first falls in round 1: untouchable until the end of round 3.
        self.assertEqual(hurt(result), [HIT])
        self.assertEqual([r.team_hp[1] for r in result.rounds], [600] * it.GEANT_ROUNDS + [600 - HIT])
        self.assertEqual(hits_by(result, "Holder"), [hit(100 * it.GEANT_ATK)] * (it.GEANT_ROUNDS + 1))
        self.assertEqual(hits_by(fight(ally("dernier_geant"), other()), "Holder"), [HIT])  # not while others stand


class CombinationTests(unittest.TestCase):
    def test_one_mythic_works_per_team(self):
        kinds = [("silex", "pangee"), ("meteorite", "duvet"), ("lazare",)]
        self.assertEqual(working_items(kinds), [("silex", "pangee"), ("duvet",), ()])
        # The first in fight order: the front row's.
        result = fight(ally("lazare", row=BACK, hp=1), other(hp=1, items=("meteorite",)), rounds=3)
        self.assertEqual(events(result, "revive"), [])
        self.assertEqual(result.rounds[-1].header, "**Impact !**")

    def test_the_fight_ends_when_the_clone_falls_too(self):
        clone_boss = boss(attack=100, body_hp=1)
        result = fight(ally("moustique", hp=1), enemy=clone_boss, rounds=4)
        self.assertFalse(any(f.alive for f in result.team))

    def test_the_egg_comes_before_lazare(self):
        result = fight(ally("oeuf_fossile", "lazare", hp=10), rounds=6)
        self.assertEqual(["Cendres" in e.text for e in events(result, "revive")], [True, False])
        self.assertFalse(member(result).alive)

    def test_shell_before_shield(self):
        result = fight(ally("coquille_oeuf", "bouclier_ecailles"), rounds=2)
        self.assertEqual((len(events(result, "block")), hurt(result)), (1, [0]))
        self.assertEqual(member(result).shield, 1000 * it.BOUCLIER_SHIELD - HIT)

    def test_dodging_everything_calls_no_other_defense(self):
        result = fight(ally("coquille_oeuf", dodge=1000), roll=ALWAYS)
        self.assertFalse(member(result).shell_used)


if __name__ == "__main__":
    unittest.main()
