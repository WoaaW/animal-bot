"""Fights (worlds past the first): a player's team against the enemies of a
zone's fight (bot/zones.py), one or several.

The team is chosen from the player's reserve (not the totems), as many
animals as they have totem places, each in the front or the back row. The
enemies hit the front row first, the back row only once the front has
fallen; the back row hits harder while the front still stands. The team
attacks the enemies one after the other, in their order. Every species has a
trait (`Animal.trait`): two animals of different species sharing one
activate its bonus for the whole team, three or more double it.

Every animal has a speed: each round it adds it to a gauge and attacks once
per whole point there (0.25: once every four rounds; 2: twice a round), and
a crit chance. Items (bot/items.py) hook into the fight below.

`simulate` plays a whole fight at once and returns its rounds, for the
animation (bot/cogs/fight_display.py).
"""

import random
from dataclasses import dataclass, field

from . import emojis, items as it
from .items import ITEM
from .stats import STATS, profile_of, stat_bounds

# ---------------------------------------------------------------- traits


@dataclass(frozen=True)
class Trait:
    key: str
    label: str
    standard_emoji: str
    # What it gives with 2 animals sharing it (doubled with 3 or more).
    description: str

    @property
    def emoji(self) -> str:
        return emojis.get(f"trait_{self.key}", self.standard_emoji)


TRAITS = (
    Trait("feroce", "Féroce", "🔥", "+15 % d'Attaque"),
    Trait("robuste", "Robuste", "🪨", "+15 % de Défense"),
    Trait("increvable", "Increvable", "🫀", "+15 % de PV"),
    Trait("insaisissable", "Insaisissable", "🌫️", "+5 points d'Esquive"),
    Trait("vampirique", "Vampirique", "🩸", "soigne 10 % des dégâts infligés"),
    Trait("vif", "Vif", "🏃", "l'équipe frappe en premier (×2 : une attaque gratuite au début)"),
    Trait("precis", "Précis", "🦅", "+15 points de Critique"),
    Trait("rancunier", "Rancunier", "🔁", "20 % de chances de riposter quand on est touché"),
)
TRAIT = {t.key: t for t in TRAITS}

TRAIT_STEP = 0.15         # feroce, robuste, increvable: per level
DODGE_STEP = 50           # insaisissable, in tenths of a percent, per level
LIFESTEAL_STEP = 0.10     # vampirique
CRIT_STEP = 0.15          # precis
CRIT_MULT = 1.5
COUNTER_STEP = 0.20       # rancunier


def team_traits(members) -> dict[str, float]:
    """Active traits and their strength, from the team's members: pairs of
    (species name, traits of the copy, item kinds of the copy). A species
    counts once per trait (two copies of an animal don't pair); a trait two
    species share is active (1), three or more double it (2). The Crâne de
    l'ancêtre counts its holder's own trait (the first) twice and multiplies
    its strength by CRANE_BOOST; the Pangée (when it's the team's working
    mythic, see working_items) lights every trait present and raises the
    others a level."""
    by_species: dict[str, set[str]] = {}
    boosted: set[str] = set()
    pangee = False
    for species, traits, kinds in members:
        by_species.setdefault(species, set()).update(t for t in traits if t)
        if "crane_ancetre" in kinds and traits and traits[0]:
            boosted.add(traits[0])
        pangee = pangee or "pangee" in kinds
    counts: dict[str, int] = {}
    for traits in by_species.values():
        for t in traits:
            counts[t] = counts.get(t, 0) + 1
    for t in boosted:
        counts[t] = counts.get(t, 0) + 1
    strengths = {}
    for t, n in counts.items():
        level = 2 if n >= 3 else 1 if n >= 2 else 0
        if pangee:
            level = min(3, level + it.PANGEE_LEVEL)
        if level:
            strengths[t] = level * (it.CRANE_BOOST if t in boosted else 1)
    return strengths


def working_items(kinds_by_member: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    """The items that work, member by member (in fight order): every one but
    the mythics past the team's first."""
    seen = False
    result = []
    for kinds in kinds_by_member:
        kept = []
        for k in kinds:
            if ITEM.get(k) and ITEM[k].rarity == "mythic":
                if seen:
                    continue
                seen = True
            kept.append(k)
        result.append(tuple(kept))
    return result


def team_slots(kinds_by_member: list[tuple[str, ...]]) -> int:
    """Places the members take: two for a giant (Atmosphère du Carbonifère)."""
    return sum(2 if "carbonifere" in kinds else 1 for kinds in kinds_by_member)


# ---------------------------------------------------------------- rules

FRONT, BACK = 1, 2  # Rescue.team values (0: not in the team)
ROW_LABEL = {FRONT: "Avant", BACK: "Arrière"}
MAX_BACK = 3              # the back row holds this many at most
BACK_DAMAGE = 1.25        # the back row's damage while the front still stands
# A gauge worth an attack. Not quite 1: adding 0.60 five times gives
# 2.9999999999999996, which would cost the third attack.
FULL_GAUGE = 1 - 1e-9
MAX_DODGE = 600           # tenths of a percent
SWEEP_EVERY = 3           # every third round the opponent hits the whole team…
SWEEP_DAMAGE = 0.5        # …at this share of a normal hit
MAX_ROUNDS = 10           # a fight lasts this many rounds at most: a defeat if an enemy still stands
POOL_RESERVE = 10 ** 12   # pool mode: keeps the enemy standing once the pool is empty
# The enemies (bot/zones.py): their animal at this aura level (the middle of
# its bounds), their hit points and damage multiplied by the fight's own numbers.
ENEMY_LEVEL = 3


# ---------------------------------------------------------------- fighters


@dataclass
class Fighter:
    name: str
    emoji: str  # the profile's
    max_hp: int
    attack: int
    defense: int
    dodge: int  # tenths of a percent
    crit: int = 0  # tenths of a percent
    speed: int = 100  # hundredths of an attack per round
    row: int = FRONT  # FRONT or BACK; the boss's is FRONT
    traits: tuple[str, ...] = ()  # the species' first, then an Os gravé's
    items: tuple[str, ...] = ()  # kinds (bot/items.py)
    hp: int = 0
    body_hp: int = 0  # an enemy's own hit points stat, for its clone
    # An enemy's damage multiplier (its fight's): it hits as its plain attack
    # would, times this, so the team's defense counts as in an even fight.
    damage_mult: float = 1.0
    summoned: bool = False  # the Moustique's clone: no trait, no revival
    boss: bool = False  # the main enemy: it leads the sweeps, and the Moustique clones it
    # Fight state.
    gauge: float = 0.0
    shield: int = 0
    attacks: int = 0
    atk_bonus: float = 0.0  # Cri de ralliement
    flat_atk: float = 0.0  # Chaîne alimentaire
    giant: bool = False  # Dernier des géants triggered
    immune_until: int = 0
    shell_used: bool = False
    root_used: bool = False
    egg_used: bool = False
    lazarus_used: bool = False
    # Turn-limited triggers and pending single-use attack bonuses.
    normal_this_round: int = 0
    duvet_round: int = -1
    reflet_round: int = -1
    peinture_round: int = -1
    empreinte_round: int = -1
    peinture_pending: bool = False
    empreinte_pending: bool = False
    rebirth_pending: bool = False
    sang_froid_used: bool = False
    # An enemy's state: attack and defense lost (Ambre, Mâchoire), whether it
    # loses its next turn, and the Dard venimeux's (stacks, damage of one) by holder.
    enemy: bool = False
    slowed: float = 0.0
    softened: float = 0.0
    stunned: bool = False
    venom: dict[int, tuple[int, float]] = field(default_factory=dict)
    image: str | None = None  # the animal's picture, for the animations

    def __post_init__(self):
        self.hp = self.hp or self.max_hp

    @property
    def alive(self) -> bool:
        return self.hp > 0

    @property
    def species(self) -> str:
        return self.name

    def has(self, kind: str) -> bool:
        return kind in self.items


def team_fighter(rescue, animal, row: int, items=()) -> Fighter:
    """A copy of the reserve as a fighter, with its items (Item rows or
    (kind, trait) pairs), before any bonus."""
    pairs = [(i.kind, i.trait) if hasattr(i, "kind") else tuple(i) for i in items]
    traits = (animal.trait, *(t for k, t in pairs if k == "os_grave" and t))
    return Fighter(
        animal.name, profile_of(animal).emoji, rescue.hp, rescue.attack, rescue.defense, rescue.dodge,
        rescue.crit, rescue.attack_speed or 100, row, traits, tuple(k for k, _ in pairs), image=animal.image_url,
    )


def enemy_fighter(animal, hp_mult: float = 1.0, damage_mult: float = 1.0, *, name: str | None = None,
                  boss: bool = False) -> Fighter:
    """An animal as an enemy. It acts once a round, and never lands critical hits."""
    mid = {s.key: sum(stat_bounds(animal, ENEMY_LEVEL, s)) / 2 for s in STATS}
    return Fighter(
        name or animal.name, profile_of(animal).emoji, max(1, round(mid["hp"] * hp_mult)),
        round(mid["attack"]), round(mid["defense"]), round(mid["dodge"]),
        body_hp=round(mid["hp"]), damage_mult=damage_mult, boss=boss, image=animal.image_url,
    )


# ---------------------------------------------------------------- the fight


# What happened, for the animations (bot/cogs/fight_display.py), which each
# show it their own way. Kinds: "attack" / "crit" (the team hits an enemy),
# "hurt" (an enemy hits a team member), "dodge", "block" (a hit cancelled:
# shell, immunity, flight), "ko", "revive", "heal", "item" (an item or trait
# doing something special), "effect" (damage ignoring defense: poison,
# thorns, impact), "sweep", "skip" (an enemy loses its turn), "fall" (an
# enemy is down).
EVENT_KINDS = ("attack", "crit", "hurt", "dodge", "block", "ko", "revive", "heal", "item", "effect",
               "sweep", "skip", "fall")


@dataclass
class Event:
    kind: str
    text: str  # its line in the fight's log; "" for a detail already in another event's line
    actor: Fighter | None = None
    target: Fighter | None = None
    amount: int = 0
    hp: tuple[int, ...] = ()  # every fighter's hit points just after, as FightResult.fighters (enemies: as shown)


@dataclass
class Round:
    header: str
    events: list[Event]
    team_hp: list[int]
    enemy_hp: list[int]  # as FightResult.enemies
    team_max_hp: list[int] = field(default_factory=list)  # historical caps for the display

    @property
    def lines(self) -> list[str]:
        return [e.text for e in self.events if e.text]


@dataclass
class FightResult:
    won: bool  # every enemy fell (pool mode: the pool is empty)
    damage: int  # dealt to the enemies
    team: list[Fighter]
    # In the order the team attacks them.
    enemies: list[Fighter]
    traits: dict[str, float]
    rounds: list[Round] = field(default_factory=list)
    initial_team_hp: list[int] = field(default_factory=list)
    item_stats: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def boss(self) -> Fighter:
        """The main enemy: the boss, or the first one."""
        return next((e for e in self.enemies if e.boss), self.enemies[0])

    @property
    def fighters(self) -> list[Fighter]:
        return self.team + self.enemies


class _Fight:
    def __init__(self, team: list[Fighter], enemies: list[Fighter], rng: random.Random, max_rounds: int,
                 pool: int | None = None):
        self.rng, self.enemies, self.max_rounds = rng, enemies, max_rounds
        for e in enemies:
            e.enemy = True
        boss = next((e for e in enemies if e.boss), enemies[0])
        # Pool mode (one enemy; for the group raids planned, unused for now):
        # the enemy's hit points are what's left of a shared pool,
        # but the attack goes on once it's empty (hit points kept above 0 by
        # this reserve), so the damage measures the whole attack whatever the
        # pool held: arriving last costs nothing in loot odds.
        self.reserve = POOL_RESERVE if pool is not None else 0
        if pool is not None:
            boss.hp = pool + self.reserve
        self.pool_fell = False
        order = sorted(team, key=lambda f: f.row)  # front row first (stable)
        for f, kinds in zip(order, working_items([f.items for f in order])):
            f.items = kinds
        self.team = order
        self.held = {k for f in order for k in f.items}
        self.traits = team_traits([(f.species, f.traits, f.items) for f in order])
        self.number = 0
        self.taken = 0  # hit points really lost to the enemies
        self.absorbed = 0
        self.sacrificed = 0
        # The Dent de requin's relay, and the Fulgurite: once a round for the team.
        self.dent_round = -1
        self.dent_source = None
        self.fulgurite_round = -1
        self.events: list[Event] = []
        for f in order:
            if f.has("carbonifere"):
                f.max_hp, f.attack, f.defense = (round(x * it.CARBONIFERE_MULT) for x in (f.max_hp, f.attack, f.defense))
            hp_pct = TRAIT_STEP * self.s("increvable") + it.MOELLE_HP * f.has("os_moelle") + it.CORNE_HP * f.has("corne_defi")
            f.max_hp = f.hp = round(f.max_hp * (1 + hp_pct))
            if f.has("bouclier_ecailles"):
                f.shield = round(f.max_hp * it.BOUCLIER_SHIELD)
        if "moustique" in self.held:
            clone = Fighter(
                f"Clone de {boss.name}", "🦟", max(1, round(boss.body_hp * it.CLONE_PCT)),
                max(1, round(boss.attack * boss.damage_mult * it.CLONE_PCT)),
                max(1, round(boss.defense * it.CLONE_PCT)), 0,
                summoned=True, image=boss.image,
            )
            self.team.append(clone)
        self.result = FightResult(False, 0, self.team, self.enemies, self.traits,
                                  initial_team_hp=[f.hp for f in self.team])

    def log(self, kind: str, text: str, actor: Fighter | None = None, target: Fighter | None = None,
            amount: int = 0) -> None:
        hp = tuple(f.hp for f in self.team) + tuple(self.enemies_left())
        self.events.append(Event(kind, text, actor, target, amount, hp))

    def credit(self, kind: str, metric: str, amount: int) -> None:
        """Count only measured, positive effects; no counterfactual fight."""
        if amount > 0:
            stats = self.result.item_stats.setdefault(kind, {})
            stats[metric] = stats.get(metric, 0) + amount

    # ------------------------------------------------ effective values

    def s(self, trait: str) -> float:
        return self.traits.get(trait, 0)

    def standing(self) -> list[Fighter]:
        return [f for f in self.team if f.alive]

    def foes(self) -> list[Fighter]:
        return [e for e in self.enemies if e.alive]

    def target(self) -> Fighter | None:
        """Who the team attacks: the first enemy standing, in their order."""
        return next((e for e in self.enemies if e.alive), None)

    def front_stands(self) -> bool:
        return any(f.alive and f.row == FRONT for f in self.team)

    def attack_of(self, f: Fighter) -> float:
        pct = TRAIT_STEP * self.s("feroce") + f.atk_bonus
        pct += it.SILEX_ATK * f.has("silex")
        pct += it.EMPREINTE_ATK * (f.has("empreinte") and f.row == BACK)
        pct += it.LAVE_STEP * self.number * f.has("coeur_lave")
        pct += it.HORDE_STEP * len(self.standing()) * f.has("instinct_horde")
        if any(g.alive and g.has("peinture") for g in self.team):
            pct += it.PEINTURE_ATK
        pct += it.LAVE_WOUNDED_ATK * (f.has("coeur_lave") and 2 * f.hp < f.max_hp)
        if "hurlement" in self.held and self.number <= it.HURLEMENT_ROUNDS:
            pct += it.HURLEMENT_ATK
        value = f.attack * (1 + pct) + f.flat_atk
        return value * (it.GEANT_ATK if f.giant else 1)

    def defense_of(self, f: Fighter) -> float:
        pct = TRAIT_STEP * self.s("robuste")
        pct += (it.CARAPACE_SHIELD_DEF if f.shield > 0 else it.CARAPACE_DEF) * f.has("eclat_carapace")
        pct += it.GALET_DEF * (f.has("galet") and f.row == FRONT)
        pct += it.CORNE_DEF * f.has("corne_defi")
        pct += it.HORDE_STEP * len(self.standing()) * f.has("instinct_horde")
        return f.defense * (1 + pct)

    def dodge_of(self, f: Fighter) -> float:
        if f.enemy:
            return f.dodge
        extra = it.DUVET_DODGE * f.has("duvet") + it.REFLET_DODGE * f.has("reflet_glace")
        return min(MAX_DODGE, f.dodge + DODGE_STEP * self.s("insaisissable") + extra)

    def crit_of(self, f: Fighter) -> float:
        tenths = f.crit + it.OBSIDIENNE_CRIT * f.has("obsidienne") + it.DENT_CRIT * f.has("dent_requin")
        tenths += it.GRIFFE_CRIT * f.has("griffe_faucille")
        return tenths / 1000 + CRIT_STEP * self.s("precis")

    def speed_of(self, f: Fighter) -> float:
        speed = f.speed / 100 * (1 + it.TENDON_SPEED * f.has("tendon"))
        return speed * (it.PLUME_SPEED if f.has("plume_quetzal") and f.row == BACK else 1)

    def enemy_attack(self, enemy: Fighter) -> float:
        cut = enemy.slowed + (it.GLACIAIRE_ATK if "souffle_glaciaire" in self.held else 0)
        return enemy.attack * max(0.1, 1 - cut)

    # ------------------------------------------------ hits

    def heal(self, f: Fighter, amount: float) -> int:
        healed = min(f.max_hp - f.hp, round(amount))
        f.hp += max(0, healed)
        return max(0, healed)

    def after_heal(self, f: Fighter, healed: int) -> None:
        if (healed > 0 and not f.summoned and f.peinture_round != self.number
                and any(g.alive and g.has("peinture") for g in self.team)):
            f.peinture_round = self.number
            if not f.peinture_pending:
                f.peinture_pending = True
                self.log("item", f"🎨 Peinture rupestre prépare le prochain coup de {f.name}.", target=f)

    def check_root(self, f: Fighter) -> None:
        if f.alive and f.has("racine") and not f.root_used and f.hp < f.max_hp * it.RACINE_BELOW:
            f.root_used = True
            healed = self.heal(f, f.max_hp * it.RACINE_HEAL)
            self.credit("racine", "PV restaurés", healed)
            self.log("heal", f"🍂 {f.name} mâche sa racine : +{healed}", f, f, healed)
            self.after_heal(f, healed)

    @staticmethod
    def poisoned(enemy: Fighter) -> bool:
        return bool(enemy.venom)

    def hit(self, attacker: Fighter, defender: Fighter, *, share: float = 1.0, mult: float = 1.0,
            verb: str = "attaque", free: bool = False, sweep: bool = False, source_item: str | None = None) -> None:
        rng = self.rng
        ours = not attacker.enemy
        if rng.random() * 1000 < self.dodge_of(defender):
            self.log("dodge", f"🌀 {defender.name} esquive {attacker.name} !", attacker, defender)
            if not ours:
                if defender.has("duvet") and defender.duvet_round != self.number:
                    defender.duvet_round = self.number
                    defender.gauge += it.DUVET_GAUGE
                    self.credit("duvet", "gains de jauge", 1)
                    self.log("item", f"🪶 Duvet : {defender.name} gagne 0,25 de jauge.", defender)
                if defender.has("reflet_glace") and defender.reflet_round != self.number and attacker.alive:
                    defender.reflet_round = self.number
                    self.hit(defender, attacker, mult=it.REFLET_DMG, verb="contre-attaque", free=True, source_item="reflet_glace")
            return
        if ours:
            a = self.attack_of(attacker)
            pierce = (it.AIGUISER_POISON_PIERCE if self.poisoned(defender) else it.AIGUISER_PIERCE) if attacker.has("pierre_aiguiser") else 0
            d = defender.defense * (1 - defender.softened) * (1 - pierce)
        else:
            a, d = self.enemy_attack(attacker), self.defense_of(defender)
        damage = a * a / (a + max(d, 1)) * rng.uniform(0.9, 1.1) * share * mult * attacker.damage_mult
        crit = False
        if ours:
            if rng.random() < self.crit_of(attacker):
                crit = True
                damage *= it.GRIFFE_MULT if attacker.has("griffe_faucille") else CRIT_MULT
            if attacker.row == BACK and not attacker.summoned and self.front_stands():
                damage *= BACK_DAMAGE
            if attacker.has("croc_lait") and self.number <= it.CROC_LAIT_ROUNDS:
                damage *= it.CROC_LAIT_DMG
            if attacker.has("braise") and attacker.attacks == 1 and not free:
                damage *= it.BRAISE_FIRST
            if attacker.has("orbe_sang"):
                damage *= it.ORBE_DMG
        elif sweep and defender.has("peau"):
            damage *= it.PEAU_SWEEP
        notes = []
        if ours and pierce > it.AIGUISER_PIERCE:
            normal_defense = defender.defense * (1 - defender.softened) * (1 - it.AIGUISER_PIERCE)
            without_poison = damage * (a + max(d, 1)) / (a + max(normal_defense, 1))
            extra = min(defender.hp, max(1, round(damage))) - min(defender.hp, max(1, round(without_poison)))
            self.credit("pierre_aiguiser", "dégâts bonus (venin)", extra)
            notes.append(f"🔪 Pierre à aiguiser +{extra} dégâts (venin)")
        if ours and attacker.has("coeur_lave") and 2 * attacker.hp < attacker.max_hp:
            notes.append("🌋 Cœur de lave : blessé")
        if ours and not free and not attacker.summoned:
            boosts = []
            if self.dent_source is not None and self.dent_source is not attacker:
                boosts.append(("dent_requin", it.DENT_RELAY))
                self.dent_source = None
            for flag, label, factor in (
                ("peinture_pending", "peinture", it.PEINTURE_RELAY),
                ("empreinte_pending", "empreinte", it.EMPREINTE_RELAY),
                ("rebirth_pending", "oeuf_fossile", it.OEUF_REBIRTH_DMG),
            ):
                if getattr(attacker, flag):
                    setattr(attacker, flag, False)
                    boosts.append((label, factor))
            for kind, factor in boosts:
                before = min(defender.hp, max(1, round(damage)))
                damage *= 1 + factor
                extra = min(defender.hp, max(1, round(damage))) - before
                self.credit(kind, "dégâts bonus", extra)
                notes.append(f"{ITEM[kind].emoji} {ITEM[kind].label} +{extra} dégâts")
        damage = max(1, round(damage))
        if ours:
            if source_item:
                self.credit(source_item, "dégâts des attaques bonus", min(defender.hp, damage))
            self.wound_enemy(attacker, defender, damage, crit, verb, free, notes)
        else:
            self.wound_team(attacker, defender, damage, verb)

    def wound_enemy(self, attacker: Fighter, enemy: Fighter, damage: int, crit: bool, verb: str, free: bool, notes=()) -> None:
        damage = min(damage, enemy.hp)
        enemy.hp -= damage
        line = f"{'🎯' if crit else '💥'} {attacker.name} {verb} {enemy.name} : -{damage}"
        if notes:
            line += " (" + " · ".join(notes) + ")"
        heals = []
        steal = LIFESTEAL_STEP * self.s("vampirique")
        if steal and not attacker.summoned:
            healed = self.heal(attacker, damage * steal)
            if healed:
                line += f" (🩸 +{healed})"
                heals.append((attacker, healed))
        if attacker.has("resine"):
            target = min(self.standing(), key=lambda g: g.hp / g.max_hp)
            healed = self.heal(target, target.max_hp * it.RESINE_HEAL)
            if healed:
                self.credit("resine", "PV restaurés", healed)
                line += f" (🌲 {target.name} +{healed})"
                heals.append((target, healed))
        self.log("crit" if crit else "attack", line, attacker, enemy, damage)
        for target, healed in heals:
            self.log("heal", "", attacker, target, healed)
            self.after_heal(target, healed)
        self.check_fall(enemy)
        self.after_team_damage(damage, attacker)
        if attacker.has("ambre_poisseuse"):
            poisoned = self.poisoned(enemy)
            before = enemy.slowed
            enemy.slowed = min(it.AMBRE_MAX, enemy.slowed + (it.AMBRE_POISON_STEP if poisoned else it.AMBRE_STEP))
            if poisoned and enemy.slowed > before:
                self.credit("ambre_poisseuse", "déclenchements renforcés", 1)
                self.log("item", f"🍯 Ambre poisseuse renforcée par le venin : -{round(enemy.slowed * 100)} % d'Attaque pour {enemy.name}.", attacker)
        if attacker.has("machoire"):
            enemy.softened = min(it.MACHOIRE_MAX, enemy.softened + it.MACHOIRE_STEP)
        if attacker.has("dard"):
            stacks, _ = enemy.venom.get(id(attacker), (0, 0.0))
            enemy.venom[id(attacker)] = (min(it.DARD_STACKS, stacks + 1), self.attack_of(attacker) * it.DARD_PCT)
        if attacker.has("orbe_sang") and attacker.alive:
            before = attacker.hp
            attacker.hp = max(1, attacker.hp - round(attacker.max_hp * it.ORBE_COST))
            spent = before - attacker.hp
            if spent:
                self.sacrificed += spent
                self.credit("orbe_sang", "PV sacrifiés", spent)
                self.log("item", f"🩸 Orbe de sang : {attacker.name} sacrifie {spent} PV.", attacker, attacker, spent)
                self.check_root(attacker)
        if (crit and not free and not attacker.summoned and attacker.has("dent_requin")
                and self.dent_round != self.number and self.dent_source is None):
            self.dent_round = self.number
            self.dent_source = attacker
            self.log("item", f"🦈 Dent de requin : {attacker.name} prépare le coup d'un allié.", attacker)
        if (crit and "fulgurite" in self.held and not free and not attacker.summoned
                and self.fulgurite_round != self.number and self.target()):
            others = [f for f in self.standing() if f is not attacker and not f.summoned]
            if others:
                self.fulgurite_round = self.number
                self.credit("fulgurite", "déclenchements", 1)
                self.log("item", "⚡ La foudre de la fulgurite frappe !", attacker)
                for ally in self.rng.sample(others, min(it.FULGURITE_STRIKES, len(others))):
                    if target := self.target():
                        self.hit(ally, target, verb="foudroie", free=True, source_item="fulgurite")

    def after_team_damage(self, damage: int, actor: Fighter | None = None, shares=None) -> None:
        """Feed the chain from other allies, with a base-attack cap."""
        for f in self.team:
            if f.alive and f is not actor and f.has("chaine_alimentaire"):
                allied = damage * (1 - (shares or {}).get(id(f), 0))
                f.flat_atk = min(f.attack * it.CHAINE_CAP, f.flat_atk + allied * it.CHAINE_PCT)

    def direct(self, enemy: Fighter, damage: float, line: str, actor: Fighter | None = None,
               *, source_item: str | None = None, shares=None) -> int:
        """Damage ignoring defense and dodge (poison, thorns, impact); returns it."""
        damage = min(max(1, round(damage)), enemy.hp)
        if damage <= 0:
            return 0
        enemy.hp -= damage
        if source_item:
            self.credit(source_item, "dégâts directs", damage)
        self.log("effect", f"{line} : -{damage}", actor, enemy, damage)
        self.check_fall(enemy)
        self.after_team_damage(damage, actor, shares)
        return damage

    def wound_team(self, enemy: Fighter, f: Fighter, damage: int, verb: str) -> None:
        if f.immune_until >= self.number:
            self.log("block", f"🦕 {f.name} est intouchable !", f, f)
            return
        if f.has("coquille_oeuf") and not f.shell_used:
            f.shell_used = True
            self.log("block", f"🥚 La coquille de {f.name} encaisse le coup.", f, f)
            return
        absorbed = min(f.shield, damage)
        f.shield -= absorbed
        damage -= absorbed
        saved = ("sang_froid" in self.held and self.number <= it.SANG_FROID_ROUNDS
                 and not f.sang_froid_used and damage >= f.hp and not f.summoned)
        if saved:
            f.sang_froid_used = True
            self.credit("sang_froid", "KO évités", 1)
            damage = f.hp - 1
        damage = min(damage, f.hp)
        f.hp -= damage
        self.taken += damage
        self.absorbed += absorbed
        self.credit("bouclier_ecailles", "dégâts absorbés", absorbed)
        line = f"{enemy.emoji} {enemy.name} {verb} {f.name} : -{damage}" + (f" (🛡️ {absorbed} absorbés)" if absorbed else "")
        if saved:
            line += " · 🩸 Sang-froid : coup fatal évité"
        if not f.alive:
            line += " · ☠️ KO"
        self.log("hurt", line, enemy, f, damage)
        if not f.alive:
            self.log("ko", "", enemy, f)
        if (damage or absorbed) and f.has("cuir_epineux") and enemy.alive:
            self.direct(enemy, damage * it.CUIR_REFLECT + absorbed * it.CUIR_SHIELD_REFLECT,
                        f"🌵 Les épines de {f.name} blessent {enemy.name}", f, source_item="cuir_epineux")
        self.check_root(f)
        counter = COUNTER_STEP * self.s("rancunier")
        if f.alive and counter and not f.summoned and enemy.alive and self.rng.random() < counter:
            self.hit(f, enemy, verb="riposte sur", free=True)
        if not f.alive:
            self.fallen(f)

    def fallen(self, f: Fighter) -> None:
        if f.has("oeuf_fossile") and not f.egg_used:
            f.egg_used = True
            f.rebirth_pending = True
            f.hp = max(1, round(f.max_hp * it.OEUF_REVIVE))
            self.credit("oeuf_fossile", "résurrections", 1)
            self.log("revive", f"🥚 {f.name} renaît de son œuf fossile !", f, f)
            return
        if "lazare" in self.held and not f.lazarus_used and not f.summoned:
            f.lazarus_used = True
            f.hp = max(1, round(f.max_hp * it.LAZARE_REVIVE))
            self.credit("lazare", "résurrections", 1)
            self.log("revive", f"🐟 Taxon Lazare : {f.name} revient d'entre les disparus !", f, f)
            return
        if f.summoned:
            return
        for g in self.standing():
            if g.has("cri_ralliement"):
                before = g.atk_bonus
                g.atk_bonus = min(it.RALLIEMENT_MAX, g.atk_bonus + it.RALLIEMENT_ATK)
                if g.atk_bonus > before:
                    self.log("item", f"📯 {g.name} : Cri de ralliement (+{round(g.atk_bonus * 100)} % d'Attaque).", g)
        alive = [g for g in self.standing() if not g.summoned]
        if len(alive) == 1 and alive[0].has("dernier_geant") and not alive[0].giant:
            last = alive[0]
            last.giant = True
            last.immune_until = self.number + it.GEANT_ROUNDS - 1
            last.hp = last.max_hp
            self.log("item", f"🦕 {last.name}, dernier des géants, se dresse seul !", last)

    # ------------------------------------------------ turns

    def team_attack(self, f: Fighter) -> None:
        f.attacks += 1
        f.normal_this_round += 1
        self.hit(f, self.target())
        if f.normal_this_round == 2 and not f.summoned:
            for g in self.standing():
                if g is not f and g.row == BACK and g.has("empreinte") and g.empreinte_round != self.number:
                    g.empreinte_round = self.number
                    if not g.empreinte_pending:
                        g.empreinte_pending = True
                        self.log("item", f"🐾 Empreinte : {f.name} prépare le prochain coup de {g.name}.", f, g)
        if f.has("ammonite") and f.attacks % it.AMMONITE_EVERY == 0 and f.alive and (target := self.target()):
            self.hit(f, target, mult=it.AMMONITE_DMG, verb="frappe encore", free=True, source_item="ammonite")

    def team_turn(self) -> None:
        for f in list(self.team):
            if not f.alive or not self.target():
                continue
            f.gauge += self.speed_of(f)
            while f.gauge >= FULL_GAUGE and f.alive and self.target():
                f.gauge -= 1
                self.team_attack(f)

    def enemies_turn(self) -> None:
        """Every enemy standing acts once; on a sweep round, only the boss
        (the first one standing without it) sweeps, the others hit as usual."""
        foes = self.foes()
        leader = next((e for e in foes if e.boss), foes[0] if foes else None)
        for enemy in foes:
            if enemy.alive and self.standing():
                self.enemy_turn(enemy, sweeps=enemy is leader and self.number % SWEEP_EVERY == 0)

    def enemy_turn(self, enemy: Fighter, sweeps: bool) -> None:
        if "ere_glaciaire" in self.held and self.number % 2 == 0:
            self.log("skip", f"🧊 {enemy.name} est pris dans la glace.", enemy)
            return
        if enemy.stunned:
            enemy.stunned = False
            self.log("skip", f"💫 {enemy.name} est étourdi.", enemy)
            return
        if sweeps:
            self.log("sweep", f"🌪️ {enemy.name} frappe toute l'équipe !", enemy)
            for target in self.standing():
                if not enemy.alive:  # a counter can knock it out mid-sweep
                    break
                if target.has("plume_quetzal"):
                    self.log("block", f"🪽 {target.name} s'envole au-dessus du coup.", target, target)
                    continue
                self.hit(enemy, target, share=SWEEP_DAMAGE, verb="touche", sweep=True)
            for f in self.standing():
                if f.has("coeur_volcan") and enemy.alive:
                    self.log("item", f"🌋 {f.name} entre en éruption !", f)
                    self.hit(f, enemy, mult=it.VOLCAN_DMG, verb="brûle", free=True, source_item="coeur_volcan")
                    enemy.stunned = True
            return
        alive = self.standing()
        taunts = [f for f in alive if f.has("corne_defi")]
        front = [f for f in alive if f.row == FRONT]
        self.hit(enemy, self.rng.choice(taunts or front or alive))

    def lightning(self) -> None:
        """Vif ×2: a free attack of the whole team."""
        self.log("item", "🏃 Attaque éclair de l'équipe !")
        for f in list(self.team):
            if f.alive and (target := self.target()):
                self.hit(f, target, free=True)

    def start_of_round(self) -> None:
        for f in self.team:
            f.normal_this_round = 0
        if "cambrien" in self.held:
            trait = self.rng.choice(TRAITS)
            before = self.traits.get(trait.key, 0)
            after = max(before, 2)
            if after != before:
                self.traits[trait.key] = after
                if trait.key == "increvable":
                    for f in self.team:
                        extra = round(f.max_hp * TRAIT_STEP * (after - before) / (1 + TRAIT_STEP * before))
                        f.max_hp += extra
                        if f.alive:
                            f.hp += extra
                self.log("item", f"💥 Explosion cambrienne : {trait.emoji} {trait.label} !")
                if trait.key == "vif":  # drawn mid-fight, its free attack comes now
                    self.lightning()
        holder = next((f for f in self.standing() if f.has("fougere")), None)
        if holder:
            restored = [(g, self.heal(g, g.max_hp * it.FOUGERE_HEAL)) for g in self.standing()]
            healed = sum(amount for _, amount in restored)
            if healed:
                self.credit("fougere", "PV restaurés", healed)
                self.log("heal", f"🌿 La fougère géante soigne l'équipe : +{healed}", holder, None, healed)
                for g, amount in restored:
                    self.after_heal(g, amount)

    def end_of_round(self) -> None:
        for enemy in self.foes():
            # In the team's order, as floats don't add up the same in another.
            venom = [(id(f), stacks * value) for f in self.team for stacks, value in [enemy.venom.get(id(f), (0, 0.0))]]
            poison = sum(n for _, n in venom)
            if not poison:
                continue
            shares = {who: n / poison for who, n in venom}
            base = min(enemy.hp, max(1, round(poison)))
            if "souffle_glaciaire" in self.held:
                dealt = self.direct(enemy, poison * (1 + it.GLACIAIRE_POISON),
                                    f"🦂 Le venin renforcé par Souffle glaciaire ronge {enemy.name}", shares=shares)
                self.credit("souffle_glaciaire", "dégâts bonus (venin)", dealt - base)
                self.credit("dard", "dégâts directs", base)
            else:
                self.direct(enemy, poison, f"🦂 Le venin ronge {enemy.name}", source_item="dard", shares=shares)
        for f in self.standing():
            if f.has("baies"):
                healed = self.heal(f, f.max_hp * it.BAIES_HEAL)
                if healed:
                    self.credit("baies", "PV restaurés", healed)
                    self.log("heal", f"🌿 Les baies soignent {f.name} : +{healed} PV.", f, f, healed)
                    self.after_heal(f, healed)

    def enemies_left(self) -> list[int]:
        """The enemies' hit points as shown: in pool mode, what's left of the pool."""
        return [max(0, e.hp - self.reserve) for e in self.enemies]

    def check_fall(self, enemy: Fighter) -> None:
        if self.reserve:
            if not self.pool_fell and self.enemies_left() == [0]:
                self.pool_fell = True
                self.log("fall", f"☠️ **{enemy.name} tombe !** L'équipe continue de frapper pour le butin.", None, enemy)
        elif not enemy.alive:
            self.log("fall", f"☠️ **{enemy.name} tombe !**", None, enemy)

    def snapshot(self, header: str) -> None:
        self.result.rounds.append(Round(header, self.events, [f.hp for f in self.team], self.enemies_left(),
                                        [f.max_hp for f in self.team]))
        self.events = []

    def play(self) -> FightResult:
        start_hp = sum(e.hp for e in self.enemies)
        self.pool_fell = bool(self.reserve) and self.enemies_left() == [0]  # already fallen: nothing to announce
        if self.s("vif") >= 2:
            self.lightning()
            self.snapshot("**Attaque éclair**")
        for number in range(1, self.max_rounds + 1):
            if not self.target() or not self.standing():
                break
            self.number = number
            self.start_of_round()
            if self.s("vif"):  # looked at every round: the Explosion cambrienne can give it
                self.team_turn()
                self.enemies_turn()
            else:
                self.enemies_turn()
                self.team_turn()
            self.end_of_round()
            self.snapshot(f"**Tour {number}**")
        impact = (self.taken + self.absorbed) * it.METEORITE_PCT + self.sacrificed * it.METEORITE_SACRIFICE
        if "meteorite" in self.held and self.target() and impact:
            for enemy in self.foes():  # what the first can't take falls on the next
                if impact > 0:
                    impact -= self.direct(enemy, impact, f"☄️ La météorite s'abat sur {enemy.name}", source_item="meteorite")
            self.snapshot("**Impact !**")
        self.result.won = not any(self.enemies_left())
        self.result.damage = start_hp - sum(e.hp for e in self.enemies)
        return self.result


def simulate(team: list[Fighter], enemies: list[Fighter] | Fighter, rng: random.Random | None = None,
             max_rounds: int = MAX_ROUNDS, pool: int | None = None) -> FightResult:
    """Play a fight to the end: every enemy falls (won), the team falls or
    `max_rounds` pass. The team attacks the enemies one after the other, in
    their order. The fighters are changed in place (bonuses, hit points); the
    result's team is in fight order, front row first, with the Moustique's
    clone at the end. With `pool`, the only enemy starts with that many hit
    points but the attack goes on once they're gone: the result's damage
    counts it all, its rounds show the pool, and `won` says it's empty."""
    enemies = [enemies] if isinstance(enemies, Fighter) else list(enemies)
    return _Fight(list(team), enemies, rng or random.Random(), max_rounds, pool).play()
