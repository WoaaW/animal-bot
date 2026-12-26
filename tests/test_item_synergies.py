"""Cross-item interactions, once-per-round guards and real damage accounting."""
import unittest

import support
from bot import items as it
from bot.combat import BACK, FRONT, _Fight, team_traits
from bot.item_synergies import active_affinities, families_of, suggestions
from test_combat import Dice, boss, events, fighter, hits_by
from test_items import ally, other, fight, hit, member, HIT


class SynergyTests(unittest.TestCase):
    def test_poison_improves_amber_and_piercing_on_other_ally(self):
        result = fight(ally("dard"), other("Amber", items=("ambre_poisseuse",)),
                       other("Pierce", items=("pierre_aiguiser",)), rounds=2)
        self.assertEqual(hits_by(result, "Pierce")[0],
                         hit(defense=100 * (1 - it.AIGUISER_POISON_PIERCE)))
        self.assertEqual(events(result, "hurt")[1].amount, hit(100 * (1 - it.AMBRE_POISON_STEP)))
        self.assertTrue(any("Ambre poisseuse renforcée" in e.text for e in events(result, "item")))

    def test_poison_only_helps_against_the_poisoned(self):
        first, second = boss(hp=10**6), boss(hp=10**6)
        sim = _Fight([ally("dard"), other(items=("ambre_poisseuse", "pierre_aiguiser"))], [first, second], Dice(), 1)
        poisoner, partner = sim.team
        sim.hit(poisoner, first)
        for enemy in (first, second):
            sim.hit(partner, enemy)
        self.assertEqual((first.slowed, second.slowed), (it.AMBRE_POISON_STEP, it.AMBRE_STEP))
        lost = [10**6 - second.hp, 10**6 - first.hp - HIT]
        self.assertEqual(lost, [hit(defense=100 * (1 - it.AIGUISER_PIERCE)), hit(defense=100 * (1 - it.AIGUISER_POISON_PIERCE))])
        sim.end_of_round()
        self.assertEqual(10**6 - second.hp, lost[0])  # no venin there

    def test_a_prepared_hit_waits_for_the_next_enemy(self):
        first, second = boss(hp=1), boss(hp=10**6)
        sim = _Fight([other()], [first, second], Dice(), 1)
        sim.hit(sim.team[0], first)
        sim.team[0].peinture_pending = True
        sim.hit(sim.team[0], sim.target())
        self.assertEqual(10**6 - second.hp, hit(mult=1 + it.PEINTURE_RELAY))

    def test_glacial_breath_boosts_poison(self):
        result = fight(ally("dard"), other(items=("souffle_glaciaire",)))
        self.assertEqual(events(result, "effect")[0].amount,
                         round(100 * it.DARD_PCT * (1 + it.GLACIAIRE_POISON)))

    def test_shield_reflects_even_without_health_loss(self):
        result = fight(ally("cuir_epineux", "bouclier_ecailles"))
        self.assertEqual(events(result, "hurt")[0].amount, 0)
        self.assertEqual(events(result, "effect")[0].amount, round(HIT * it.CUIR_SHIELD_REFLECT))

    def test_carapace_uses_shield_bonus_only_while_shield_remains(self):
        result = fight(ally("eclat_carapace", "bouclier_ecailles", hp=120), rounds=2)
        shield = round(120 * it.BOUCLIER_SHIELD)
        first = hit(defense=100 * (1 + it.CARAPACE_SHIELD_DEF))
        second = hit(defense=100 * (1 + it.CARAPACE_DEF))
        self.assertEqual([e.amount for e in events(result, "hurt")], [first - shield, second])

    def test_relay_requires_two_normal_attacks_by_another_ally(self):
        result = fight(other("Fast", speed=200), ally("empreinte", row=BACK))
        self.assertEqual(hits_by(result, "Holder"),
                         [hit(100 * (1 + it.EMPREINTE_ATK), mult=1.25 * (1 + it.EMPREINTE_RELAY))])
        self.assertTrue(any("Empreinte :" in e.text for e in events(result, "item")))
        result = fight(other("Fast", speed=300, items=("ammonite",)), ally("empreinte", row=BACK))
        self.assertEqual(sum("Empreinte :" in e.text for e in events(result, "item")), 1)

    def test_duvet_and_reflet_limited_in_same_round(self):
        f = ally("duvet", "reflet_glace")
        sim = _Fight([f], [boss()], Dice(0.01), 1)
        sim.number = 1
        sim.hit(sim.enemies[0], f)
        sim.hit(sim.enemies[0], f)
        self.assertAlmostEqual(f.gauge, it.DUVET_GAUGE)
        self.assertEqual(sum(e.kind == "attack" for e in sim.events), 1)
        sim.number = 2
        sim.hit(sim.enemies[0], f)
        self.assertAlmostEqual(f.gauge, 2 * it.DUVET_GAUGE)

    def test_ammonite_free_strike_is_weaker_and_nonrecursive(self):
        result = fight(ally("ammonite", speed=300))
        self.assertEqual(hits_by(result, "Holder"), [HIT, HIT, HIT, hit(mult=it.AMMONITE_DMG)])

    def test_paint_does_not_activate_on_overheal_and_once_per_round(self):
        f = ally("peinture")
        sim = _Fight([f], [boss()], Dice(), 1)
        sim.number = 1
        sim.after_heal(f, sim.heal(f, 20))
        self.assertFalse(f.peinture_pending)
        f.hp -= 100
        sim.after_heal(f, sim.heal(f, 10))
        self.assertTrue(f.peinture_pending)
        sim.hit(f, sim.enemies[0], free=True)
        self.assertTrue(f.peinture_pending)
        sim.hit(f, sim.enemies[0])
        self.assertFalse(f.peinture_pending)
        sim.after_heal(f, sim.heal(f, 10))
        self.assertFalse(f.peinture_pending)

    def test_orb_triggers_root_and_lava_while_wounded(self):
        f = ally("orbe_sang", "racine")
        sim = _Fight([f], [boss()], Dice(), 1)
        sim.number = 1
        f.hp = 510
        sim.hit(f, sim.enemies[0])
        self.assertEqual(f.hp, 510 - round(1000 * it.ORBE_COST) + round(1000 * it.RACINE_HEAL))
        self.assertTrue(f.root_used)
        f = ally("coeur_lave")
        sim = _Fight([f], [boss()], Dice(), 1)
        sim.number = 2
        f.hp = 499
        self.assertAlmostEqual(sim.attack_of(f), 100 * (1 + 2 * it.LAVE_STEP + it.LAVE_WOUNDED_ATK))

    def test_rebirth_bonus_and_no_rally_for_temporary_death(self):
        result = fight(other(hp=40, items=("oeuf_fossile",)), ally("cri_ralliement"), rounds=1)
        self.assertEqual(hits_by(result, "Other"), [hit(mult=1 + it.OEUF_REBIRTH_DMG)])
        self.assertEqual(member(result).atk_bonus, 0)
        result = fight(ally("dernier_geant"), rounds=2)
        self.assertFalse(member(result).giant)

    def test_rally_and_food_chain_caps(self):
        result = fight(*(other(f"A{i}", hp=1) for i in range(5)),
                       ally("cri_ralliement", row=BACK), rounds=3)
        self.assertAlmostEqual(member(result).atk_bonus, it.RALLIEMENT_MAX)
        f = ally("chaine_alimentaire")
        sim = _Fight([f, other()], [boss()], Dice(), 1)
        sim.after_team_damage(10_000, f)
        self.assertEqual(f.flat_atk, 0)
        sim.after_team_damage(10_000, sim.team[1])
        self.assertEqual(f.flat_atk, f.attack * it.CHAINE_CAP)

    def test_meteorite_counts_absorption_and_sacrifice(self):
        result = fight(ally("meteorite", "bouclier_ecailles"), other(items=("orbe_sang",)), rounds=1)
        sacrifice = round(1000 * it.ORBE_COST)
        self.assertEqual(events(result, "effect")[-1].amount,
                         round(HIT * it.METEORITE_PCT + sacrifice * it.METEORITE_SACRIFICE))
        result = fight(ally("meteorite", hp=1))
        self.assertEqual(events(result, "hurt")[0].amount, 1)

    def test_pangee_increases_natural_level_by_one(self):
        levels = team_traits([("A", ("feroce", "robuste"), ("pangee",)),
                              ("B", ("feroce",), ()), ("C", ("feroce",), ())])
        self.assertEqual(levels, {"feroce": 3, "robuste": 1})


    def test_report_counts_measured_effects_not_overheal(self):
        result = fight(ally("cuir_epineux", "bouclier_ecailles"),
                       other(items=("orbe_sang", "baies")), rounds=1)
        self.assertEqual(result.item_stats["bouclier_ecailles"]["dégâts absorbés"], HIT)
        self.assertEqual(result.item_stats["cuir_epineux"]["dégâts directs"], round(HIT * it.CUIR_SHIELD_REFLECT))
        self.assertEqual(result.item_stats["orbe_sang"]["PV sacrifiés"], round(1000 * it.ORBE_COST))
        self.assertEqual(result.item_stats["baies"]["PV restaurés"], round(1000 * it.BAIES_HEAL))

    def test_benchmark_smoke_and_seed(self):
        from scripts.balance_items import BUILDS, benchmark
        rows = list(benchmark("epic", 2, seed=7))
        self.assertEqual(rows, list(benchmark("epic", 2, seed=7)))
        self.assertEqual({row["build"] for row in rows}, set(BUILDS))
        self.assertTrue(all(row["damage"] > 0 and 1 <= row["rounds"] <= 10 for row in rows))
        from scripts.balance_items import giant_grid
        before = it.GEANT_ATK
        grid = list(giant_grid("epic", 2, seed=7))
        self.assertEqual([row["giant_multiplier"] for row in grid], [3.0, 4.0, 5.0])
        self.assertEqual(it.GEANT_ATK, before)


class AffinityTests(unittest.TestCase):
    def test_placement_is_respected(self):
        self.assertFalse(active_affinities([(1, ("duvet",)), (2, ("reflet_glace",))]))
        self.assertTrue(active_affinities([(1, ("duvet", "reflet_glace"))]))
        self.assertFalse(active_affinities([(1, ("tendon", "empreinte"))]))
        self.assertTrue(active_affinities([(1, ("tendon",)), (2, ("empreinte",))]))

    def test_suggestions_use_current_equipment(self):
        self.assertFalse(suggestions("peinture", [(1, ("silex",))]))
        self.assertIn("Baies séchées", suggestions("peinture", [(1, ("baies",))])[0])
        self.assertTrue(all(families_of(k) for k in it.ITEM))
