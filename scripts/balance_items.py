"""Offline, paired equipment benchmark. Run from the repository root:

    python -m scripts.balance_items --samples 300

No Discord, database or production work. Four equally rare three-star
fighters (two front, two back), same profiles/stats/boss for each
paired comparison. Control equipment is drawn at the same rarity per slot
as the build (no Libellule des géants in these four-slot comparisons).
"""
import argparse
import csv
import random
import statistics
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from bot import items as it

from bot.bestiary import ENGRAVABLE
from bot.combat import BACK, FRONT, Fighter, enemy_fighter, simulate
from bot.items import ITEM, ITEMS_BY_RARITY
from bot.stats import PROFILE, STAT_BASE, STATS, stat_bounds

BUILDS = {
    "predation": (("galet", "racine"), ("eclat_carapace", "baies"),
                  ("obsidienne", "dent_requin"), ("griffe_faucille", "fulgurite")),
    "venin": (("galet", "ambre_poisseuse"), ("eclat_carapace", "baies"),
              ("dard", "tendon"), ("pierre_aiguiser", "souffle_glaciaire")),
    "bastion": (("bouclier_ecailles", "cuir_epineux"), ("corne_defi", "galet"),
                ("resine", "peinture"), ("coeur_lave", "meteorite")),
    "symbiose": (("galet", "racine"), ("eclat_carapace", "baies"),
                 ("resine", "tendon"), ("fougere", "peinture")),
    "frenesie": (("duvet", "reflet_glace"), ("galet", "racine"),
                 ("plume_quetzal", "ammonite"), ("empreinte", "griffe_faucille")),
    "sacrifice": (("corne_defi", "oeuf_fossile"), ("baies", "racine"),
                  ("orbe_sang", "coeur_lave"), ("cri_ralliement", "dernier_geant")),
}
PROFILES = ("armored", "colossus", "agile", "predator")
POOL = 10**6
# The enemy's damage: about seven rounds for a well-built ★★★ team without items.
ENEMY_DAMAGE = {
    "common": 3.92,
    "uncommon": 14.26,
    "rare": 9.85,
    "epic": 15.18,
    "legendary": 15.28,
    "mythic": 13.57,
    "dinosaur": 22.96,
}


def animal(profile, rarity, name):
    return SimpleNamespace(name=name, scientific_name=name, rarity=rarity, taxa=f"|{profile}|", image_url=None)


def setup_case(rarity, seed):
    rng = random.Random(seed)
    team = []
    for i, profile in enumerate(PROFILES):
        who = animal(profile, rarity, f"Fighter {i + 1}")
        v = {s.key: rng.randint(*stat_bounds(who, 3, s)) for s in STATS}
        team.append(Fighter(who.name, PROFILE[profile].emoji, v["hp"], v["attack"],
                            v["defense"], v["dodge"], v["crit"], v["attack_speed"],
                            FRONT if i < 2 else BACK))
    enemy = enemy_fighter(animal(rng.choice(tuple(PROFILE)), rarity, "Boss"), damage_mult=ENEMY_DAMAGE[rarity])
    enemy.max_hp = POOL
    return team, enemy


def random_loadout(loadout, rng):
    result = []
    for kinds in loadout:
        chosen = []
        for kind in kinds:
            choices = [k.key for k in ITEMS_BY_RARITY[ITEM[kind].rarity]
                       if k.key not in chosen and k.key != "carbonifere"]
            chosen.append(rng.choice(choices))
        result.append(tuple(chosen))
    return result


def play(team, enemy, loadout, seed):
    rng = random.Random(seed)
    copies = []
    for f, kinds in zip(team, loadout):
        # Abstract fighters, without an ability of their own (scripts/balance_abilities.py measures those).
        abilities = ("", rng.choice(ENGRAVABLE)) if "os_grave" in kinds else ()
        copies.append(replace(f, items=kinds, abilities=abilities))
    # A separate RNG keeps the paired initial draw independent of the abilities drawn.
    result = simulate(copies, replace(enemy), random.Random(seed), pool=POOL)
    rounds = sum(r.header.startswith("**Tour") for r in result.rounds)
    alive = sum(f.alive and not f.summoned for f in result.team)
    heals = sum(e.amount for r in result.rounds for e in r.events if e.kind == "heal")
    absorbed = result.item_stats.get("bouclier_ecailles", {}).get("dégâts absorbés", 0)
    return result.damage, rounds, alive, heals, absorbed


def benchmark(rarity, samples, seed=42, builds=None):
    builds = BUILDS if builds is None else builds
    cases = {name: [[], []] for name in builds}
    baseline = []
    for i in range(samples):
        case_seed = seed + i
        team, enemy = setup_case(rarity, case_seed)
        baseline.append(play(team, enemy, [()] * 4, case_seed))
        for name, loadout in builds.items():
            j = list(BUILDS).index(name)
            control = random_loadout(loadout, random.Random(case_seed + 1_000_003 * (j + 1)))
            cases[name][0].append(play(team, enemy, loadout, case_seed))
            cases[name][1].append(play(team, enemy, control, case_seed))
    base_damage = statistics.mean(v[0] for v in baseline)
    for name, (build, control) in cases.items():
        means = [statistics.mean(v[i] for v in build) for i in range(5)]
        control_damage = statistics.mean(v[0] for v in control)
        yield {
            "rarity": rarity, "build": name, "samples": samples,
            "damage": round(means[0], 2),
            "vs_no_items_pct": round(100 * means[0] / max(1, base_damage), 1),
            "vs_random_same_rarity_pct": round(100 * means[0] / max(1, control_damage), 1),
            "rounds": round(means[1], 2), "survivors": round(means[2], 2),
            "healed_hp": round(means[3], 2), "absorbed_damage": round(means[4], 2),
        }


def giant_grid(rarity, samples, seed=42):
    """Compare the proposed ×3, ×4 and ×5 with identical initial cases.

    Only the offline process changes the constant, and it is restored after
    each run. Random control gear containing the same item uses the candidate
    multiplier too; raw damage permits direct comparison across candidates.
    """
    for multiplier in (3.0, 4.0, 5.0):
        with patch.object(it, "GEANT_ATK", multiplier):
            for row in benchmark(rarity, samples, seed, {"sacrifice": BUILDS["sacrifice"]}):
                yield {"giant_multiplier": multiplier, **row}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=300, help="paired cases per rarity")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--rarity", choices=list(STAT_BASE), action="append")
    parser.add_argument("--csv", help="optional CSV output file")
    parser.add_argument("--giant-grid", action="store_true", help="compare x3, x4, x5 for the Sacrifice build")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    run = giant_grid if args.giant_grid else benchmark
    rows = (row for rarity in args.rarity or STAT_BASE for row in run(rarity, args.samples, args.seed))

    def write(stream):
        first = next(rows)
        writer = csv.DictWriter(stream, fieldnames=list(first))
        writer.writeheader()
        writer.writerow(first)
        writer.writerows(rows)

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as stream:
            write(stream)
    else:
        write(sys.stdout)


if __name__ == "__main__":
    main()
