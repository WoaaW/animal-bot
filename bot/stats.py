"""Combat stats: in worlds past the first (bot/worlds.py), every copy has
stats, for the fights. Nothing is drawn nor stored: they come from the animal,
its aura and its rank alone, so two copies of a creature with the same aura
and rank are exactly alike.

The rarity gives a base, the animal's profile (predator, armored…) shifts it
stat by stat, and the aura multiplies it. The profiles average out, so two
animals of the same rarity, aura and rank have the same `power`.
"""

import math
from dataclasses import dataclass
from fractions import Fraction

from . import emojis

# The first world whose copies have stats.
STATS_WORLD = 2


@dataclass(frozen=True)
class Stat:
    key: str
    label: str
    emoji: str
    # Multiplies the base: hit points run on a bigger scale, dodge and crit
    # are counted in tenths of a percent (the chance to dodge a hit, to land
    # a critical one), speed in hundredths of an attack per round.
    scale: float
    # Shown divided by this, with this many decimals and this suffix.
    divisor: int = 1
    decimals: int = 0
    suffix: str = ""
    # The same base whatever the rarity (speed: a rare animal already hits
    # harder; faster on top of it would double its edge).
    flat: bool = False


STATS = (
    Stat("hp", "PV", "❤️", 10),
    Stat("attack", "Attaque", "⚔️", 1),
    Stat("defense", "Défense", "🛡️", 1),
    Stat("dodge", "Esquive", "🌀", 1.5, divisor=10, decimals=1, suffix=" %"),
    Stat("crit", "Critique", "🎯", 1.5, divisor=10, decimals=1, suffix=" %"),
    # 1.00: one attack a round; 0.25, one every four rounds; 2.00, two a round.
    Stat("attack_speed", "Vitesse", "⚡", 100, divisor=100, decimals=2, flat=True),
)
STAT = {s.key: s for s in STATS}

# Base of every stat by rarity, about ×1.3 a tier (the dinosaurs a bigger jump).
STAT_BASE = {
    "common": 20,
    "uncommon": 26,
    "rare": 34,
    "epic": 44,
    "legendary": 56,
    "mythic": 72,
    "dinosaur": 100,
}

# What the aura makes of the base: ★ 0.7, then 0.2 more a star, up to
# ★★★★★★ 1.7. Exact fractions, so that no rounding depends on a float.
AURA_BASE = Fraction(5, 10)
AURA_STEP = Fraction(2, 10)


def aura_factor(appeal: int) -> Fraction:
    return AURA_BASE + AURA_STEP * max(appeal, 1)


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    standard_emoji: str
    # Multiplier of each stat (by key). They average to 1, so no profile is
    # stronger than another overall (see power_value).
    weights: dict[str, float]

    @property
    def emoji(self) -> str:
        return emojis.get(f"profile_{self.key}", self.standard_emoji)


PROFILES = (
    Profile(
        "predator", "Prédateur", "🦷",
        {"hp": 0.9, "attack": 1.3, "defense": 0.8, "dodge": 0.8, "crit": 1.3, "attack_speed": 0.9},
    ),
    Profile(
        "armored", "Cuirassé", "🐢",
        {"hp": 1.3, "attack": 0.7, "defense": 1.8, "dodge": 0.6, "crit": 0.8, "attack_speed": 0.8},
    ),
    Profile(
        "agile", "Agile", "🪶",
        {"hp": 0.8, "attack": 0.8, "defense": 0.7, "dodge": 1.4, "crit": 0.9, "attack_speed": 1.4},
    ),
    Profile(
        "colossus", "Colosse", "🦣",
        {"hp": 1.8, "attack": 1.1, "defense": 1.2, "dodge": 0.5, "crit": 0.8, "attack_speed": 0.6},
    ),
)
BALANCED = Profile("balanced", "Équilibré", "⚖️", {s.key: 1.0 for s in STATS})
PROFILE = {p.key: p for p in (*PROFILES, BALANCED)}

for _profile in PROFILE.values():
    assert set(_profile.weights) == {s.key for s in STATS}, f"{_profile.key}: one weight per stat"
    assert math.isclose(sum(_profile.weights.values()), len(STATS)), f"{_profile.key}: weights must average 1"
# A star must always show, on every stat, once rounded.
assert all(
    (1 if s.flat else STAT_BASE[r]) * s.scale * p.weights[s.key] * AURA_STEP >= 1
    for r in STAT_BASE for s in STATS for p in PROFILE.values()
), "a stat's base is too small for its aura steps"


def profile_of(animal) -> Profile:
    """The profile whose key is in the animal's taxa (each creature's is
    chosen by hand, in data/bestiary.json), else balanced."""
    taxa = animal.taxa or ""
    return next((p for p in PROFILES if f"|{p.key}|" in taxa), BALANCED)


def has_stats(world: int) -> bool:
    return world >= STATS_WORLD


def _base(animal, stat: Stat) -> Fraction:
    weight = profile_of(animal).weights[stat.key]
    base = 1 if stat.flat else STAT_BASE[animal.rarity]
    return base * Fraction(str(stat.scale)) * Fraction(str(weight))


# ---------------------------------------------------------------- ranks

# A copy goes up by absorbing others of the same creature (bot/ranks.py):
# `Rescue.absorbed` counts them, everything they had absorbed included, so
# nothing is lost when a ranked copy is absorbed in turn. Copies needed for
# ranks 2 to 5, by rarity; the zodiac has no ranks (too rare).
RANK_COSTS = {
    **dict.fromkeys(("common", "uncommon", "rare", "epic"), (2, 4, 6, 8)),
    **dict.fromkeys(("legendary", "mythic"), (1, 2, 3, 4)),
}
MAX_RANK = 5
assert all(len(costs) == MAX_RANK - 1 for costs in RANK_COSTS.values())
# Each rank past the first adds this to these stats. The power counts it whole:
# with the ability's growth, a rank is worth about that much of an aura star.
RANK_BONUS = Fraction(5, 100)
RANKED_STATS = ("hp", "attack", "defense")
# The ability's growth step (abilities.GROWTH) at ranks 1 to 5.
RANK_ABILITY = (0, 0, 1, 1, 2)


def rank_costs(animal) -> tuple[int, ...]:
    """Copies to absorb for each rank past the first; empty without ranks."""
    return RANK_COSTS.get(animal.rarity, ()) if has_stats(animal.world) else ()


def rank_progress(rescue, animal) -> tuple[int, int]:
    """The copy's rank, and what it has absorbed since reaching it."""
    left, rank = rescue.absorbed or 0, 1
    for cost in rank_costs(animal):
        if left < cost:
            break
        left -= cost
        rank += 1
    return rank, left


def rank_of(rescue, animal) -> int:
    return rank_progress(rescue, animal)[0]


def ability_level(rescue, animal) -> int:
    return RANK_ABILITY[rank_of(rescue, animal) - 1]


def _round(value: Fraction) -> int:
    """Halves up, exactly."""
    return math.floor(value + Fraction(1, 2))


def _rank_factor(rank: int) -> Fraction:
    return 1 + RANK_BONUS * (rank - 1)


def stat_value(animal, appeal: int, key: str, rank: int = 1) -> int:
    """A stat for this animal, aura and rank."""
    value = _base(animal, STAT[key]) * aura_factor(appeal)
    return _round(value * _rank_factor(rank) if key in RANKED_STATS else value)


def stat_of(rescue, animal, key: str, rank: int | None = None) -> int:
    """A copy's stat with its rank (or another one)."""
    return stat_value(animal, rescue.appeal, key, rank or rank_of(rescue, animal))


def power_value(animal, appeal: int, rank: int = 1) -> int:
    """Overall strength, comparable between any two animals: the rarity's
    base times the aura's factor, 100 being a common animal's between ★★ and
    ★★★, plus RANK_BONUS per rank. The profile doesn't count, its weights
    averaging 1. It follows their real strength in fights closely."""
    return _round(Fraction(100 * STAT_BASE[animal.rarity], STAT_BASE["common"]) * aura_factor(appeal) * _rank_factor(rank))


def power(rescue, animal, rank: int | None = None) -> int:
    """A copy's strength with its rank (or another one)."""
    return power_value(animal, rescue.appeal, rank or rank_of(rescue, animal))


def power_emoji() -> str:
    return emojis.get("stat_puissance_patte", "💪")


def format_value(stat: Stat, value: int) -> str:
    if stat.divisor == 1:
        return str(value)
    return f"{value / stat.divisor:.{stat.decimals}f}".replace(".", ",") + stat.suffix


def format_stats(rescue, animal) -> str:
    """"❤️ 240 · ⚔️ 28 · 🛡️ 16 · 🌀 2,4 % · 🎯 3,1 % · ⚡ 0,92", rank included, empty in a world without stats."""
    if not has_stats(animal.world):
        return ""
    return " · ".join(f"{s.emoji} {format_value(s, stat_of(rescue, animal, s.key))}" for s in STATS)
