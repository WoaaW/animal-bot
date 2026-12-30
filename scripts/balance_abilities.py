"""What each ability (bot/abilities.py) is worth, offline:

    python -m scripts.balance_abilities                 # every creature
    python -m scripts.balance_abilities Kitsune Leo     # some
    python -m scripts.balance_abilities rare            # a rarity
    python -m scripts.balance_abilities --growth        # also at ranks 3 and 5

A creature fights in a team of five (its four allies drawn in its rarity,
with their abilities), with and without its own ability, same stats and
dice, against a boss alone and against three enemies, in the front and in
the back row. The gain is how much stronger (hit points × damage) the enemies
must be to cancel what the ability brought, in %; the row shown is the best.
With --growth, what it's worth once grown (ranks 3 and 5, abilities.GROWTH),
its rank's stats left out, which should follow about +25 % and +50 %."""
import argparse
import multiprocessing
import random
import statistics
from dataclasses import replace

from bot.abilities import GROWTH
from bot.bestiary import ENTRIES, seed_entry
from bot.combat import BACK, FRONT, enemy_fighter, simulate, team_fighter
from bot.models import Animal, Rescue
from bot.stats import RANK_COSTS, give_stats, profile_of
from bot.teams import TANKS

RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic", "dinosaur")
# Wanted, in %: between equals, one creature of five.
AIMS = {"common": (2, 7), "uncommon": (4, 10), "rare": (7, 15), "epic": (11, 22), "legendary": (17, 32),
        "mythic": (28, 50), "dinosaur": (35, 65)}
SIZE = 5
STEP = 1.1  # both numbers of the enemies, to measure what a % of strength changes
CREATURES = {e["name"]: Animal(**seed_entry(e)) for e in ENTRIES}
POOL = {r: [a for a in CREATURES.values() if a.rarity == r and not a.boss] for r in RARITIES}


def group(animal):
    """What it's measured with: its rarity, but Ophiuchus lives off the signs."""
    return "signs" if animal.name == "Ophiuchus" else animal.rarity


def allies_of(kind):
    if kind == "signs":
        return [a for a in POOL["dinosaur"] if a.name != "Ophiuchus"]
    # A team of signs alone would hide what one brings.
    return POOL["mythic"] + POOL["legendary"] if kind == "dinosaur" else POOL[kind]


def case(animal, row, enemies, hp, damage, seed, able=True, level=0):
    """One fight's score: the share of the enemies' hit points taken, plus
    what the team has left after a win."""
    rng = random.Random(f"{animal.name}:{row}:{enemies}:{seed}")
    random.seed(rng.random())  # the stats
    pool = allies_of(group(animal))
    others = rng.sample([a for a in pool if a is not animal], SIZE - 1)
    others.sort(key=lambda a: profile_of(a).key not in TANKS)
    front = 3 - (row == FRONT)
    team = []
    for a, r in [(animal, row), *((a, FRONT if i < front else BACK) for i, a in enumerate(others))]:
        copy = Rescue(appeal=3)
        give_stats(copy, a)
        team.append(team_fighter(copy, a, r))
    if not able:
        team[0] = replace(team[0], abilities=())
    if level:
        team[0] = replace(team[0], level=level)
    alone = enemies == 1
    foes = [enemy_fighter(rng.choice(pool), hp * (1 if alone else 0.4), damage * (1 if alone else 0.45),
                          name=f"Enemy {n}", boss=alone) for n in range(enemies)]
    for e in foes:
        e.abilities = e.abilities if not alone else ()
    total = sum(e.max_hp for e in foes)
    result = simulate(team, foes, rng)
    left = sum(f.hp for f in result.team if not f.summoned) / sum(f.max_hp for f in result.team if not f.summoned)
    return result.damage / total + (left if result.won else 0), result.won, len(result.rounds)


def bisect(measure, low, high, wanted, steps=9):
    for _ in range(steps):
        middle = (low * high) ** 0.5
        low, high = (middle, high) if measure(middle) > wanted else (low, middle)
    return (low * high) ** 0.5


def calibrate(job):
    """Enemies' numbers for this rarity (6.5 rounds, a win out of two) and
    what 1 % of strength is worth."""
    rarity, enemies, samples = job
    rng = random.Random(rarity)
    pool = [CREATURES["Ophiuchus"]] if rarity == "signs" else allies_of(rarity)
    picks = [(rng.choice(pool), rng.choice((FRONT, BACK))) for _ in range(samples)]

    def scores(hp, damage):
        return [case(a, row, enemies, hp, damage, n) for n, (a, row) in enumerate(picks)]

    hp = bisect(lambda x: statistics.mean(s[2] <= 6 and s[1] for s in scores(x, 1e-6)), 0.5, 40, 0.5)
    damage = bisect(lambda x: statistics.mean(s[1] for s in scores(hp, x)), 0.5, 200, 0.5)
    base = statistics.mean(s[0] for s in scores(hp, damage))
    harder = statistics.mean(s[0] for s in scores(hp * STEP, damage * STEP))
    return (rarity, enemies), (hp, damage, (base - harder) / (100 * (STEP * STEP - 1)))


def measure(job):
    name, settings, samples, growth = job
    animal = CREATURES[name]
    gains = {}
    for row in (FRONT, BACK):
        found = []
        for enemies in (1, 3):
            hp, damage, slope = settings[group(animal), enemies]
            gain = [case(animal, row, enemies, hp, damage, n)[0] - case(animal, row, enemies, hp, damage, n, False)[0]
                    for n in range(samples)]
            found.append(statistics.mean(gain) / slope)
        gains[row] = found
    row = max(gains, key=lambda r: sum(gains[r]))
    grown = []
    for level in range(1, len(GROWTH)) if growth and animal.rarity in RANK_COSTS else ():
        found = []
        for enemies in (1, 3):
            hp, damage, slope = settings[group(animal), enemies]
            found.append(statistics.mean(
                case(animal, row, enemies, hp, damage, n, level=level)[0] - case(animal, row, enemies, hp, damage, n, False)[0]
                for n in range(samples)) / slope)
        grown.append(statistics.mean(found))
    return name, row, gains[row], statistics.mean(gains[FRONT + BACK - row]), grown


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("which", nargs="*", help="creatures or rarities")
    parser.add_argument("--samples", type=int, default=250)
    parser.add_argument("--growth", action="store_true", help="also once grown with the rank")
    args = parser.parse_args()
    names = [n for n, a in CREATURES.items() if not a.boss and (not args.which or n in args.which or a.rarity in args.which)]
    names.sort(key=lambda n: RARITIES.index(CREATURES[n].rarity))
    needed = {group(CREATURES[n]) for n in names}
    with multiprocessing.Pool(max(1, multiprocessing.cpu_count() - 2)) as pool:
        settings = dict(pool.imap_unordered(calibrate, [(r, n, 2 * args.samples) for r in needed for n in (1, 3)]))
        jobs = [(n, settings, args.samples, args.growth) for n in names]
        for name, row, (alone, three), other, grown in pool.imap(measure, jobs):
            low, high = AIMS[CREATURES[name].rarity]
            mean = (alone + three) / 2
            flag = "" if low <= mean <= high else f"  {'faible' if mean < low else 'FORT'} ({low}-{high})"
            print(f"{CREATURES[name].rarity:9} {name:16} {mean:+6.1f} %  boss {alone:+6.1f}  trois {three:+6.1f}  "
                  f"{'avant' if row == FRONT else 'arrière':7} (sinon {other:+5.1f})"
                  + "".join(f"  rang {rank} {gain:+6.1f}" for rank, gain in zip((3, 5), grown)) + flag, flush=True)


if __name__ == "__main__":
    main()
