"""`python -m bot.zone_tuning`: the `hp` and `damage` of every zone fight
(bot/zones.py), found by simulation, and how teams of each stage fare against them.

Each zone is set for the teams players have when they enter it and when they
leave it (STAGES). Its fights go from the first to the second: the n-th is
set against a mix of both. `hp` makes the team need a given number of rounds
to win when nothing hits it, `damage` then makes it win as often as wanted."""

import random
import statistics
import sys

from .bestiary import ENGRAVABLE, ENTRIES, seed_entry
from .combat import BACK, FRONT, simulate, team_fighter
from .items import ITEMS_BY_RARITY
from .models import Animal, Rescue
from .stats import give_stats, profile_of, rank_costs
from .teams import TANKS
from .zones import FIGHTS_PER_ZONE, LAST_LEVEL, ZONES, code, enemies_of, enemies_text, fight_of, is_boss

# (animals, their rarities, stars, rarities of the items carried, one each, their rank).
STAGES = (
    ((1, ("common",), 2, (), 1), (1, ("uncommon",), 3, ("common",), 1)),
    ((2, ("uncommon",), 2, (), 1), (2, ("uncommon",), 3, ("common", "common"), 1)),
    ((3, ("rare",), 2, ("common",), 1), (3, ("rare",), 3, ("common", "uncommon"), 2)),
    ((4, ("rare",), 3, ("common", "uncommon"), 2), (4, ("epic",), 3, ("uncommon", "uncommon"), 2)),
    ((5, ("epic",), 3, ("uncommon", "uncommon", "rare"), 2), (5, ("legendary",), 3, ("uncommon", "rare", "rare"), 3)),
    ((5, ("legendary",), 3, ("uncommon", "rare", "rare", "rare"), 3),
     (5, ("legendary", "mythic"), 3, ("rare", "rare", "rare", "epic", "epic"), 3)),
    ((5, ("legendary", "mythic"), 3, ("rare", "rare", "epic", "epic", "epic"), 3),
     (5, ("legendary", "mythic"), 4, ("rare", "epic", "epic", "epic", "epic", "legendary"), 3)),
)
ROUNDS = (4.5, 5, 5, 5.5, 5.5, 6, 7)  # to win untouched, by fight of the zone
WINS = (0.75, 0.7, 0.7, 0.65, 0.65, 0.6, 0.45)  # wanted share of wins


def random_team(stage, pool: dict[str, list[Animal]], rng: random.Random):
    """A sensible team of a stage: a tank in front if it has one, creatures
    and items at random."""
    size, rarities, stars, items, rank = stage
    options = [a for r in rarities for a in pool[r]]
    animals = rng.sample(options, size)
    animals.sort(key=lambda a: profile_of(a).key not in TANKS)
    held = [[] for _ in animals]
    for n, rarity in enumerate(items):
        kinds = [k for k in ITEMS_BY_RARITY[rarity] if k.key not in [h[0] for h in held[n % size]]]
        held[n % size].append((rng.choice(kinds).key, rng.choice(ENGRAVABLE)))
    fighters = []
    for n, a in enumerate(animals):
        copy = Rescue(appeal=stars, absorbed=sum(rank_costs(a)[:rank - 1]))
        give_stats(copy, a)
        fighters.append(team_fighter(copy, a, FRONT if n < (size + 1) // 2 else BACK, held[n]))
    return fighters


def play(level, animals, pool, stages, hp, damage, count, seed=0):
    """`count` fights with the numbers given instead of the level's."""
    own = fight_of(level)
    for n in range(count):
        rng = random.Random(f"{seed}:{n}")
        random.seed(f"{seed}:{n}")  # the stats
        enemies = enemies_of(level, animals)
        for e in enemies:
            e.max_hp = e.hp = max(1, round(e.max_hp / own.hp * hp))
            e.damage_mult = e.damage_mult / own.damage * damage
        yield simulate(random_team(rng.choice(stages), pool, rng), enemies, rng)


def search(wanted, measure, low, high, steps=11):
    """The number in [low, high] where `measure`, which falls as it grows, is `wanted`."""
    for _ in range(steps):
        middle = (low * high) ** 0.5
        low, high = (middle, high) if measure(middle) > wanted else (low, middle)
    return (low * high) ** 0.5


def tune(level, animals, pool, count) -> tuple[float, float]:
    first, last = STAGES[(level - 1) // FIGHTS_PER_ZONE]
    number = (level - 1) % FIGHTS_PER_ZONE
    stages = [first] * (FIGHTS_PER_ZONE - 1 - number) + [last] * number
    rounds = ROUNDS[number]

    def quick(hp):  # share of teams done in time, untouched
        fights = play(level, animals, pool, stages, hp, 1e-9, count)
        return sum(f.won and len(f.rounds) <= rounds for f in fights) / count

    hp = search(0.5, quick, 0.05, 60)
    damage = search(WINS[number], lambda d: sum(f.won for f in play(level, animals, pool, stages, hp, d, count)) / count,
                    0.05, 200)
    return float(f"{hp:.3g}"), float(f"{damage:.3g}")


def load():
    """The zones' creatures by name, and the rollable ones by rarity."""
    creatures = {e["name"]: Animal(**seed_entry(e)) for e in ENTRIES}
    pool: dict[str, list[Animal]] = {}
    for a in creatures.values():
        if not a.boss:
            pool.setdefault(a.rarity, []).append(a)
    return creatures, pool


def main() -> None:
    animals, pool = load()
    wanted = [int(a) for a in sys.argv[1:]] or range(1, len(ZONES) + 1)  # zones to tune
    stages = [s for pair in STAGES for s in pair]
    for level in range(1, LAST_LEVEL + 1):
        if (level - 1) // FIGHTS_PER_ZONE + 1 not in wanted:
            continue
        hp, damage = tune(level, animals, pool, 300)
        shares, rounds = [], []
        for stage in stages:
            fights = list(play(level, animals, pool, [stage], hp, damage, 120, seed=1))
            shares.append(round(100 * sum(f.won for f in fights) / len(fights)))
            rounds.append(statistics.mean(len(f.rounds) for f in fights))
        stage = (level - 1) // FIGHTS_PER_ZONE * 2 + is_boss(level)
        print(f"{code(level)} hp={hp} damage={damage} rounds={rounds[stage]:.1f} "
              f"wins by stage {shares} {enemies_text(level, animals)}", flush=True)


if __name__ == "__main__":
    main()
