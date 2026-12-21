"""Fights (worlds past the first): a player's team against the server's
raid boss of the day (bot/raids.py).

The team is chosen from the player's reserve (not the totems), as many
animals as they have totem places, each in the front or the back row. The
boss hits the front row first, the back row only once the front has fallen;
the back row hits harder while the front still stands. Every species has a
trait (`Animal.trait`): two animals of different species sharing one
activate its bonus for the whole team, three or more double it.

`simulate` plays a whole attack at once and returns its rounds, for the
cog's animation (cogs/raids.py).
"""

import random
from dataclasses import dataclass, field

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
RAID_ROUNDS = 10          # one attack lasts this many rounds at most
# The raid boss: its animal at this aura level (the middle of that aura's
# bounds), attack ×RAID_MULT[rarity] (defense and dodge untouched); its hit
# points are the raid's shared pool (bot/raids.py). Set by simulation so that
# a well-built team of the boss's rarity, ★★★, of the size a player has by
# then (1 animal for commons, 2, 3, 4, then 5 from legendary) lasts about
# 7.5 of the RAID_ROUNDS on average. (Uncommon is above rare: the team
# doubles from commons to uncommons.)
RAID_LEVEL = 3
RAID_MULT = {
    "common": 2.73,
    "uncommon": 6.98,
    "rare": 5.03,
    "epic": 8.79,
    "legendary": 8.35,
    "mythic": 8.07,
    "dinosaur": 12.35,
}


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


def raid_boss_fighter(animal, hp: int, max_hp: int) -> Fighter:
    """The raid boss with `hp` of its shared pool of `max_hp` left."""
    mid = {s.key: sum(stat_bounds(animal, RAID_LEVEL, s)) / 2 for s in STATS}
    return Fighter(
        animal.name, profile_of(animal).emoji, max_hp,
        round(mid["attack"] * RAID_MULT[animal.rarity]), round(mid["defense"]), round(mid["dodge"]), hp=hp,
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
    won: bool  # the boss fell
    damage: int  # dealt to the boss
    team: list[Fighter]
    boss: Fighter
    traits: dict[str, int]
    rounds: list[Round] = field(default_factory=list)


def simulate(team: list[Fighter], boss: Fighter, rng: random.Random | None = None,
             max_rounds: int = RAID_ROUNDS) -> FightResult:
    """Play an attack to the end: the boss falls, the team falls or
    `max_rounds` pass. `team`'s fighters are changed in place (trait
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
    start_hp = boss.hp
    result = FightResult(False, 0, team, boss, levels)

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
    for number in range(1, max_rounds + 1):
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
    result.damage = start_hp - boss.hp
    return result
