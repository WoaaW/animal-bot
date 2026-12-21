"""Fights (worlds past the first): a player's team against an opponent of
the arena, at one of its six aura levels.

The team is chosen from the player's reserve (not the totems), as many
animals as they have totem places, each in the front or the back row. The
opponent hits the front row first, the back row only once the front has
fallen; the back row hits harder while the front still stands. Every species
has a trait (`Animal.trait`): two animals of different species sharing one
activate its bonus for the whole team, three or more double it.

`simulate` plays the whole fight at once and returns its rounds, for the
cog's animation (cogs/arena.py). Opponents (`Animal.boss`) can't be rolled;
beating the sixth aura level wins a copy.
"""

import random
from dataclasses import dataclass, field

from .config import ARENA_COOLDOWN_HOURS
from .stats import STATS, profile_of, stat_bounds

# ---------------------------------------------------------------- traits


@dataclass(frozen=True)
class Trait:
    key: str
    label: str
    emoji: str
    # What it gives with 2 animals sharing it (doubled with 3 or more).
    description: str


TRAITS = (
    Trait("feroce", "Féroce", "🔥", "+15 % d'Attaque"),
    Trait("robuste", "Robuste", "🪨", "+15 % de Défense"),
    Trait("increvable", "Increvable", "❤️", "+15 % de PV"),
    Trait("insaisissable", "Insaisissable", "🌫️", "+5 points d'Esquive"),
    Trait("vampirique", "Vampirique", "🩸", "soigne 10 % des dégâts infligés"),
    Trait("vif", "Vif", "⚡", "l'équipe frappe en premier (×2 : une attaque gratuite au début)"),
    Trait("precis", "Précis", "🎯", "15 % de coups critiques (×1,5)"),
    Trait("rancunier", "Rancunier", "🔁", "20 % de chances de riposter quand on est touché"),
)
TRAIT = {t.key: t for t in TRAITS}

TRAIT_STEP = 0.15         # feroce, robuste, increvable: per level
DODGE_STEP = 50           # insaisissable, in tenths of a percent, per level
LIFESTEAL_STEP = 0.10     # vampirique
CRIT_STEP = 0.15          # precis
CRIT_MULT = 1.5
COUNTER_STEP = 0.20       # rancunier


def trait_levels(trait_keys: list[str]) -> dict[str, int]:
    """Active traits and their level (1 with two animals, 2 with three or
    more) from the traits of the team's distinct species."""
    counts: dict[str, int] = {}
    for key in trait_keys:
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {k: (2 if n >= 3 else 1) for k, n in counts.items() if n >= 2}


# ---------------------------------------------------------------- rules

FRONT, BACK = 1, 2  # Rescue.team values (0: not in the team)
ROW_LABEL = {FRONT: "Avant", BACK: "Arrière"}
MAX_BACK = 3              # the back row holds this many at most
BACK_DAMAGE = 1.25        # the back row's damage while the front still stands
MAX_DODGE = 600           # tenths of a percent
SWEEP_EVERY = 3           # every third round the opponent hits the whole team…
SWEEP_DAMAGE = 0.5        # …at this share of a normal hit
MAX_ROUNDS = 30           # a fight still going on then is lost
COOLDOWN_HOURS = ARENA_COOLDOWN_HOURS  # per opponent, won or lost (24 unless set, see config)
LEVELS = 6                # aura levels of an opponent; beating the last wins a copy

# The opponent's boost, on top of its aura: a multiplier of its hit points
# (its attack and defense take the square root of it), at aura level 1 and
# at level 6, geometric in between. Set by simulation so that a team of the
# opponent's rarity, of the size a player has by then (1 animal for commons,
# 2, 3, 4, then 5 from legendary), well composed (trait pairs, sturdy animals
# in front), wins level 1 about 85 % of the time with ★★ copies and level 6
# about 35 % of the time with ★★★★★ ones; the dinosaurs' level 6 takes
# 🌟×6 copies for that (★★★★★ ones: about 13 %, one 🌟×6 dinosaur alone: 0).
BOSS_MULT = {
    "common": (1.36, 1.12),
    "uncommon": (2.31, 1.85),
    "rare": (3.37, 2.29),
    "epic": (3.83, 2.9),
    "legendary": (5.88, 3.83),
    "mythic": (5.53, 3.65),
    "dinosaur": (5.64, 4.95),
}


def boss_mult(rarity: str, level: int) -> float:
    low, high = BOSS_MULT[rarity]
    return low * (high / low) ** ((level - 1) / (LEVELS - 1))


# ---------------------------------------------------------------- fighters


@dataclass
class Fighter:
    name: str
    emoji: str  # the profile's
    max_hp: int
    attack: int
    defense: int
    dodge: int  # tenths of a percent
    row: int = FRONT  # FRONT or BACK; the opponent's is FRONT
    trait: str | None = None
    hp: int = 0

    def __post_init__(self):
        self.hp = self.hp or self.max_hp

    @property
    def alive(self) -> bool:
        return self.hp > 0


def team_fighter(rescue, animal, row: int) -> Fighter:
    """A copy of the reserve as a fighter, before the trait bonuses."""
    return Fighter(
        animal.name, profile_of(animal).emoji, rescue.hp, rescue.attack, rescue.defense, rescue.dodge,
        row, animal.trait,
    )


def boss_fighter(animal, level: int) -> Fighter:
    """The opponent at an aura level: the middle of that aura's stats for its
    profile, boosted by boss_mult (dodge isn't, it would make it untouchable)."""
    mid = {s.key: sum(stat_bounds(animal, level, s)) / 2 for s in STATS}
    mult = boss_mult(animal.rarity, level)
    return Fighter(
        animal.name, profile_of(animal).emoji,
        round(mid["hp"] * mult), round(mid["attack"] * mult ** 0.5), round(mid["defense"] * mult ** 0.5),
        round(mid["dodge"]),
    )


# ---------------------------------------------------------------- the fight


@dataclass
class Round:
    number: int
    lines: list[str]
    team_hp: list[int]
    boss_hp: int


@dataclass
class FightResult:
    won: bool
    team: list[Fighter]
    boss: Fighter
    traits: dict[str, int]
    rounds: list[Round] = field(default_factory=list)


def simulate(team: list[Fighter], boss: Fighter, rng: random.Random | None = None) -> FightResult:
    """Play a fight to the end. `team`'s fighters are changed in place (trait
    bonuses, hit points); their traits must be one per distinct species."""
    rng = rng or random.Random()
    # One trait per species: two copies of the same animal don't pair.
    levels = trait_levels(list({f.name: f.trait for f in team}.values()))
    lvl = levels.get
    for f in team:
        f.max_hp = f.hp = round(f.max_hp * (1 + TRAIT_STEP * (lvl("increvable") or 0)))
        f.attack = round(f.attack * (1 + TRAIT_STEP * (lvl("feroce") or 0)))
        f.defense = round(f.defense * (1 + TRAIT_STEP * (lvl("robuste") or 0)))
        f.dodge = min(MAX_DODGE, f.dodge + DODGE_STEP * (lvl("insaisissable") or 0))
    lifesteal = LIFESTEAL_STEP * (lvl("vampirique") or 0)
    crit = CRIT_STEP * (lvl("precis") or 0)
    counter = COUNTER_STEP * (lvl("rancunier") or 0)
    result = FightResult(False, team, boss, levels)

    def front_stands() -> bool:
        return any(f.alive and f.row == FRONT for f in team)

    def hit(attacker: Fighter, defender: Fighter, lines: list[str], *, share: float = 1.0, verb: str = "attaque") -> None:
        if rng.random() * 1000 < defender.dodge:
            lines.append(f"🌀 {defender.name} esquive {attacker.name} !")
            return
        damage = attacker.attack * attacker.attack / (attacker.attack + max(defender.defense, 1))
        damage *= rng.uniform(0.9, 1.1) * share
        crit_hit = attacker is not boss and rng.random() < crit
        if crit_hit:
            damage *= CRIT_MULT
        if attacker is not boss and attacker.row == BACK and front_stands():
            damage *= BACK_DAMAGE
        damage = max(1, round(damage))
        defender.hp = max(0, defender.hp - damage)
        mark = "🎯 " if crit_hit else ("💥 " if attacker is not boss else f"{boss.emoji} ")
        line = f"{mark}{attacker.name} {verb} {defender.name} : -{damage}"
        if attacker is not boss and lifesteal:
            healed = min(attacker.max_hp - attacker.hp, round(damage * lifesteal))
            if healed:
                attacker.hp += healed
                line += f" (🩸 +{healed})"
        if not defender.alive:
            line += " · ☠️ KO"
        lines.append(line)

    def team_turn(lines: list[str]) -> None:
        for f in sorted(team, key=lambda f: f.row):
            if f.alive and boss.alive:
                hit(f, boss, lines)

    def boss_turn(number: int, lines: list[str]) -> None:
        if not boss.alive:
            return
        alive = [f for f in team if f.alive]
        if number % SWEEP_EVERY == 0:
            lines.append(f"🌪️ {boss.name} frappe toute l'équipe !")
            targets = alive
            share, verb = SWEEP_DAMAGE, "touche"
        else:
            front = [f for f in alive if f.row == FRONT]
            targets = [rng.choice(front or alive)]
            share, verb = 1.0, "attaque"
        for target in targets:
            if not boss.alive:  # a counter can knock it out mid-sweep
                break
            hit(boss, target, lines, share=share, verb=verb)
            if target.alive and counter and rng.random() < counter:
                hit(target, boss, lines, verb="riposte sur")

    def snapshot(number: int, lines: list[str]) -> None:
        result.rounds.append(Round(number, lines, [f.hp for f in team], boss.hp))

    first = bool(lvl("vif"))
    if lvl("vif") == 2:
        lines = ["⚡ Attaque éclair de l'équipe !"]
        team_turn(lines)
        snapshot(0, lines)
    for number in range(1, MAX_ROUNDS + 1):
        if not boss.alive or not any(f.alive for f in team):
            break
        lines: list[str] = []
        if first:
            team_turn(lines)
            boss_turn(number, lines)
        else:
            boss_turn(number, lines)
            if any(f.alive for f in team):
                team_turn(lines)
        snapshot(number, lines)
    result.won = not boss.alive
    return result
