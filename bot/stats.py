"""Combat stats: in worlds past the first (bot/worlds.py), every rescued copy
gets stats, for the fights to come. Aura has two uses there: the totem
income, as everywhere, and the stats.

Each stat is drawn when the copy is created (rescue, fossils, /admin animal),
uniformly between two bounds set by the copy's rarity and aura: the rarity
gives a base, the aura a band of it, and the bands of two neighbouring auras
overlap, so a lucky ★★ can beat an unlucky ★★★, and two copies of the same
animal with the same aura still differ. Stored on the Rescue, so a trade
carries them over; 0 means none (world 1, or not drawn yet: init_db draws
the missing ones).
"""

import random
from dataclasses import dataclass

# The first world whose copies have stats.
STATS_WORLD = 2


@dataclass(frozen=True)
class Stat:
    key: str  # Rescue column
    label: str
    emoji: str
    # Multiplies the base: hit points run on a bigger scale than the rest.
    scale: int


STATS = (
    Stat("hp", "PV", "❤️", 10),
    Stat("attack", "Attaque", "⚔️", 1),
    Stat("defense", "Défense", "🛡️", 1),
    Stat("speed", "Vitesse", "💨", 1),
)

# Base of every stat by rarity, about ×1.3 a tier (the dinosaurs a bigger jump).
STAT_BASE = {
    "common": 10,
    "uncommon": 13,
    "rare": 17,
    "epic": 22,
    "legendary": 28,
    "mythic": 36,
    "dinosaur": 50,
}

# The aura's band, as fractions of the base: ★ 0.6-1.0, then 0.2 higher a
# star (★★★★★ 1.4-1.8, ★★★★★★ 1.6-2.0). Each band overlaps the next by half.
BAND_LOW = 0.6
BAND_STEP = 0.2
BAND_WIDTH = 0.4


def has_stats(world: int) -> bool:
    return world >= STATS_WORLD


def stat_bounds(rarity: str, appeal: int, stat: Stat) -> tuple[int, int]:
    """The lowest and highest value `stat` can take for this rarity and aura."""
    low = BAND_LOW + BAND_STEP * (max(appeal, 1) - 1)
    base = STAT_BASE[rarity] * stat.scale
    return round(base * low), round(base * (low + BAND_WIDTH))


def roll_stats(rarity: str, appeal: int) -> dict[str, int]:
    """One value per stat, each drawn uniformly within its bounds."""
    return {s.key: random.randint(*stat_bounds(rarity, appeal, s)) for s in STATS}


def give_stats(rescue, animal) -> None:
    """Draw a new copy's stats, if its animal's world has them. `rescue`'s
    appeal must be set."""
    if has_stats(animal.world):
        for key, value in roll_stats(animal.rarity, rescue.appeal).items():
            setattr(rescue, key, value)


def power(rescue) -> int:
    """One number to rank copies by: every stat at the same weight, hit
    points brought back to the others' scale."""
    return sum(getattr(rescue, s.key) * 10 // s.scale for s in STATS) // 10


def format_stats(rescue) -> str:
    """"❤️ 120 · ⚔️ 14 · 🛡️ 11 · 💨 13", empty for a copy without stats."""
    if not rescue.hp:
        return ""
    return " · ".join(f"{s.emoji} {getattr(rescue, s.key)}" for s in STATS)
