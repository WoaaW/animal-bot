"""Fights (worlds past the first): a player's team against the enemies of a
zone's fight (bot/zones.py), one or several.

The team is chosen from the player's reserve (not the totems), as many
creatures as they have totem places, each in the front or the back row. Each
round the enemies act first, then the team. The enemies stand in two rows
too. Each side attacks someone at random in the other's front row, and in its
back row only once the front has fallen; a back row hits harder while its
front still stands. The whole team attacks a marked enemy (`mark`) wherever
it stands, until it falls.

Every creature has a speed: each round it adds it to a gauge and attacks once
per whole point there (0.25: once every four rounds; 2: twice a round), and
a crit chance. Each has its own ability (bot/abilities.py), called through
`_Fight.hooks`, and the items (bot/items.py) hook into the fight below. Among
the enemies, only the bosses use theirs.

`simulate` plays a whole fight at once and returns its rounds, for the
account (bot/cogs/fight_display.py).
"""

import random
from dataclasses import dataclass, field

from . import items as it
from .abilities import HOOKS, POWERS, Power
from .items import ITEM, named
from .stats import STATS, ability_level, profile_of, stat_of, stat_value

CRIT_MULT = 1.5
# What the Œil de Shaccad'Yoggoth may give: every ability but the zodiac's and the bosses'.
MUTATIONS = tuple(n for n, p in POWERS.items() if not p.sign and not p.boss and n != "Ophiuchus")


def working_abilities(names_by_member: list[tuple[str, ...]], levels: list[int] | None = None) -> list[tuple[str, ...]]:
    """The abilities that work, member by member (in fight order): two copies
    of a creature don't add up, only the one whose ability has grown the most
    (`levels`; the first among equals) uses its own. What a Coffret de Mimic gives
    (after the creature's own) always works."""
    levels = levels or [0] * len(names_by_member)
    best = {}
    for n, names in enumerate(names_by_member):
        if names and (names[0] not in best or levels[n] > levels[best[names[0]]]):
            best[names[0]] = n
    return [names if not names or best[names[0]] == n else names[1:] for n, names in enumerate(names_by_member)]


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
    """Places the members take: two for a giant (Sandale de Daidarabotchi)."""
    return sum(2 if "carbonifere" in kinds else 1 for kinds in kinds_by_member)


# ---------------------------------------------------------------- rules

FRONT, BACK = 1, 2  # Rescue.team values (0: not in the team)
ROW_LABEL = {FRONT: "Avant", BACK: "Arrière"}
MAX_BACK = 3              # the back row holds this many at most
MAX_ENEMY_ROW = 3         # and each of the enemies' rows
BACK_DAMAGE = 1.25        # the back row's damage while the front still stands
# A gauge worth an attack. Not quite 1: adding 0.60 five times gives
# 2.9999999999999996, which would cost the third attack.
FULL_GAUGE = 1 - 1e-9
MAX_DODGE = 600           # tenths of a percent
SWEEP_EVERY = 3           # every third round the opponent hits the whole team…
SWEEP_DAMAGE = 0.5        # …at this share of a normal hit
MIN_ATTACK = 0.4          # an enemy keeps at least this share of its attack…
MIN_DEFENSE = 0.2         # …and of its defense, whatever is taken from them
MAX_ROUNDS = 10           # a fight lasts this many rounds at most: a defeat if an enemy still stands
POOL_RESERVE = 10 ** 12   # pool mode: keeps the enemy standing once the pool is empty
# The enemies (bot/zones.py): their animal at this aura level (the middle of
# its bounds), their hit points and damage multiplied by the fight's own numbers.
ENEMY_LEVEL = 3


# ---------------------------------------------------------------- fighters


@dataclass
class Dose:
    """A poison (until the end) or a burn (until a round) on an enemy."""
    owner: "Fighter"
    source: object  # what gets the credit: an item's key or a Power
    value: float  # damage of one stack, at the end of each round
    stacks: int = 1
    growth: int = 0  # stacks gained each round
    until: int = 0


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
    row: int = FRONT  # FRONT or BACK
    items: tuple[str, ...] = ()  # kinds (bot/items.py)
    abilities: tuple[str, ...] = ()  # creatures' names (abilities.POWERS): its own first, then a Coffret de Mimic's
    level: int = 0  # its own ability's growth step, from its rank (stats.ability_level)
    tags: tuple[str, ...] = ()  # its zone, family and profile (bestiary.tags)
    hp: int = 0
    body_hp: int = 0  # an enemy's own hit points stat, for its clone
    # An enemy's damage multiplier (its fight's): it hits as its plain attack
    # would, times this, so the team's defense counts as in an even fight.
    damage_mult: float = 1.0
    summoned: bool = False  # the Reflet de Gemini's clone, a twin: no ability, no revival
    boss: bool = False  # the main enemy: it leads the sweeps, and the Reflet de Gemini clones it
    # Fight state.
    gauge: float = 0.0
    shield: int = 0
    attacks: int = 0
    atk_bonus: float = 0.0  # Fil de Spectrula
    flat_atk: float = 0.0  # Festin de Zeograth
    giant: bool = False  # Couronne de Bahamut triggered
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
    gaze_used: bool = False
    bubble: int = 0  # what's left in its shield of the Bulle de Bubbly's
    # An enemy's state: attack and defense lost (Ambre, Mâchoire), whether it
    # loses its next turn, then what the abilities do to it.
    enemy: bool = False
    slowed: float = 0.0
    softened: float = 0.0
    stunned: bool = False
    skipped_round: int = -9  # the last one it lost its turn, being stunned
    venom: dict[int, "Dose"] = field(default_factory=dict, compare=False, repr=False)  # by source
    burns: dict[object, "Dose"] = field(default_factory=dict, compare=False, repr=False)
    cuts: dict[int, float] = field(default_factory=dict)  # attack lost to abilities, by ability
    breaks: dict[int, float] = field(default_factory=dict)  # defense, likewise
    buried: bool = False  # can't be hit this round
    absent: bool = False  # not arrived yet (Moltenbrood's young)
    frozen: bool = False  # a team member losing its turn
    acted_round: int = 0  # Aries has already attacked this round
    image: str | None = None  # the animal's picture

    def __post_init__(self):
        self.hp = self.hp or self.max_hp

    @property
    def alive(self) -> bool:
        return self.hp > 0

    @property
    def ability(self) -> str | None:
        return self.abilities[0] if self.abilities else None

    def has(self, kind: str) -> bool:
        return kind in self.items


def team_fighter(rescue, animal, row: int, items=()) -> Fighter:
    """A copy of the reserve as a fighter, with its items (Item rows or
    (kind, engraved ability) pairs), before any bonus."""
    pairs = [(i.kind, i.ability) if hasattr(i, "kind") else tuple(i) for i in items]
    engraved = (name for k, name in pairs if k == "os_grave" and name in POWERS)
    return Fighter(
        animal.name, profile_of(animal).emoji,
        *(stat_of(rescue, animal, key) for key in ("hp", "attack", "defense", "dodge", "crit", "attack_speed")), row, tuple(k for k, _ in pairs), (animal.scientific_name, *engraved),
        ability_level(rescue, animal), tuple((animal.taxa or "").strip("|").split("|")), image=animal.image_url,
    )


def enemy_fighter(animal, hp_mult: float = 1.0, damage_mult: float = 1.0, *, name: str | None = None,
                  boss: bool = False, row: int = FRONT) -> Fighter:
    """An animal as an enemy. It acts once a round, and never lands critical hits."""
    own = {s.key: stat_value(animal, ENEMY_LEVEL, s.key) for s in STATS}
    return Fighter(
        name or animal.name, profile_of(animal).emoji, max(1, round(own["hp"] * hp_mult)),
        own["attack"], own["defense"], own["dodge"], row=row, abilities=(animal.scientific_name,),
        body_hp=own["hp"], damage_mult=damage_mult, boss=boss, image=animal.image_url,
    )


# ---------------------------------------------------------------- the fight


# What happened, for the display (bot/cogs/fight_display.py), which
# tells it. Kinds: "attack" / "crit" (the team hits an enemy),
# "hurt" (an enemy hits a team member), "dodge", "block" (a hit cancelled:
# shell, immunity, flight), "ko", "revive", "heal", "item" (an item or an
# ability doing something special), "effect" (damage ignoring defense: poison,
# thorns, impact), "sweep", "skip" (an enemy loses its turn), "fall" (an
# enemy is down), "mark" (an enemy is marked: the team attacks it).
EVENT_KINDS = ("attack", "crit", "hurt", "dodge", "block", "ko", "revive", "heal", "item", "effect",
               "sweep", "skip", "fall", "mark")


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
    enemy_hp: list[int]  # as FightResult.enemies; -1 for one not arrived yet
    team_max_hp: list[int] = field(default_factory=list)  # historical caps for the display

    @property
    def lines(self) -> list[str]:
        return [e.text for e in self.events if e.text]


@dataclass
class FightResult:
    won: bool  # every enemy fell (pool mode: the pool is empty)
    damage: int  # dealt to the enemies
    team: list[Fighter]
    enemies: list[Fighter]  # front row first
    rounds: list[Round] = field(default_factory=list)
    initial_team_hp: list[int] = field(default_factory=list)
    item_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    ability_stats: dict[str, dict[str, int]] = field(default_factory=dict)  # by "creature · ability"
    berries: float = 0.0  # added to the loot's, as a share of it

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
        enemies = sorted(enemies, key=lambda e: e.row)  # front row first (stable)
        self.rng, self.enemies, self.max_rounds = rng, enemies, max_rounds
        for e in enemies:
            e.enemy = True
        boss = self.strongest()
        self.marked: Fighter | None = None  # the enemy the whole team attacks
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
        self.number = 0
        self.taken = 0  # hit points really lost to the enemies
        self.absorbed = 0
        self.sacrificed = 0
        # The Dent de Razormaw's relay, and the Fulgurite des Dunes: once a round for the team.
        self.dent_round = -1
        self.dent_source = None
        self.fulgurite_round = -1
        self.hit_this_round: set[int] = set()  # enemies, by id
        self.silence_until = 0  # the boss's ability doesn't work until this round
        self.arrived = 0  # hit points of the enemies come during the fight
        self.events: list[Event] = []
        for f in order:
            if f.has("carbonifere"):
                f.max_hp, f.attack, f.defense = (round(x * it.CARBONIFERE_MULT) for x in (f.max_hp, f.attack, f.defense))
            hp_pct = it.MOELLE_HP * f.has("os_moelle") + it.CORNE_HP * f.has("corne_defi")
            f.max_hp = f.hp = round(f.max_hp * (1 + hp_pct))
            if f.has("bouclier_ecailles"):
                f.shield = round(f.max_hp * it.BOUCLIER_SHIELD)
        if "moustique" in self.held:
            clone = Fighter(
                f"Clone de {boss.name}", ITEM["moustique"].emoji, max(1, round(boss.body_hp * it.CLONE_PCT)),
                max(1, round(boss.attack * boss.damage_mult * it.CLONE_PCT)),
                max(1, round(boss.defense * it.CLONE_PCT)), 0,
                summoned=True, image=boss.image,
            )
            self.team.append(clone)
        self.result = FightResult(False, 0, self.team, self.enemies)
        self.powers: list[Power] = []
        self.hooks: dict[str, list] = {h: [] for h in HOOKS}
        at_work = [(f, [n for n in names if n in POWERS and not POWERS[n].boss])
                   for f, names in zip(list(order), working_abilities([f.abilities for f in order], [f.level for f in order]))]
        self.abilities = {n for _, names in at_work for n in names}  # for Ophiuchus
        for f, names in at_work:
            times = 1 + f.has("crane_ancetre") + ("pangee" in self.held)
            for name in names:
                for _ in range(times):
                    self.grant(f, name, start=False)
        for e in list(enemies):
            if e.boss and e.ability in POWERS and POWERS[e.ability].boss:
                self.grant(e, e.ability, start=False)
        self.result.initial_team_hp = [f.hp for f in self.team]

    # ------------------------------------------------ abilities (bot/abilities.py)

    def grant(self, owner: Fighter, name: str, start: bool = True) -> None:
        """Put an ability to work for `owner`, at the start or mid-fight."""
        power = POWERS[name](self, owner, owner.level if name == owner.ability else 0)
        self.powers.append(power)
        for hook in power.hooked:
            self.hooks[hook].append((power, getattr(power, hook)))
        if "prepare" in power.hooked:
            power.prepare()
        if start and "start" in power.hooked:
            power.start()

    def works(self, power: Power) -> bool:
        owner = power.owner
        if owner.enemy:
            return owner.alive and self.number > self.silence_until
        return owner.alive or power.posthumous

    def each(self, hook: str):
        """The working abilities' methods for this hook."""
        for power, call in tuple(self.hooks[hook]):
            if self.works(power):
                yield call

    def total(self, hook: str, *args) -> float:
        listed = self.hooks[hook]
        return sum(call(*args) for power, call in listed if self.works(power)) if listed else 0

    def twin(self, owner: Fighter, share: float) -> None:
        self.team.append(Fighter(
            f"Jumeau de {owner.name}", owner.emoji, *(max(1, round(x * share)) for x in (owner.max_hp, owner.attack, owner.defense)),
            owner.dodge, owner.crit, owner.speed, owner.row, summoned=True, image=owner.image,
        ))

    def enemy_reserve(self, boss: Fighter, name: str, hp: float, damage: float) -> Fighter:
        """An enemy that will come later, in the front row (`arrive`)."""
        young = Fighter(name, boss.emoji, max(1, round(boss.max_hp * hp)), boss.attack, boss.defense, 0,
                        damage_mult=boss.damage_mult * damage, enemy=True, absent=True, image=boss.image)
        young.hp = 0
        self.enemies.insert(sum(e.row == FRONT for e in self.enemies), young)
        return young

    def arrive(self, enemy: Fighter) -> None:
        enemy.absent, enemy.hp = False, enemy.max_hp
        self.arrived += enemy.max_hp

    def recharge(self) -> None:
        for power in self.powers:
            if not power.owner.enemy:
                power.used = False
        for call in self.each("recharge"):
            call()

    def mend(self, power: Power, f: Fighter, amount: float, quiet: bool = False) -> int:
        """Heal for an ability; returns the hit points really won back."""
        healed = self.heal(f, amount)
        if healed:
            self.credit(power, "PV soignés", healed)
            self.log("heal", "" if quiet else f"✨ {power.label} : {f.name} récupère {healed} PV.", power.owner, f, healed)
            self.after_heal(f, healed)
        return healed

    def raise_up(self, power: Power, f: Fighter, share: float, how: str = "se relève") -> None:
        f.hp = max(1, round(f.max_hp * share))
        self.credit(power, "résurrections", 1)
        self.log("revive", f"✨ {power.label} : {f.name} {how} !", power.owner, f)

    def crumble(self, f: Fighter) -> None:
        f.hp = 0
        self.log("ko", f"🦴 {f.name} retombe en poussière.", None, f)
        self.fallen(f)

    def stun(self, enemy: Fighter) -> bool:
        """The enemy loses its next turn, unless it lost one of its last two."""
        if not enemy.alive or enemy.stunned or self.number - enemy.skipped_round < 2:
            return False
        enemy.stunned = True
        return True

    def freeze(self, f: Fighter) -> bool:
        """A team member loses its turn this round."""
        if any(p.steady and p.owner is f for p in self.powers):
            return False
        f.frozen = True
        return True

    def poison(self, enemy: Fighter, owner: Fighter, source, value: float, cap: int = 1, growth: int = 0) -> None:
        """One more stack (up to `cap`): `value` hit points lost at the end of every round."""
        key = id(owner) if isinstance(source, str) else id(source)
        dose = enemy.venom.get(key)
        if dose is None:
            enemy.venom[key] = Dose(owner, source, value, growth=growth)
        else:
            dose.stacks, dose.value = min(cap, dose.stacks + 1), value

    def burn(self, enemy: Fighter, owner: Fighter, source: "str | Power", value: float, rounds: int) -> None:
        """`value` hit points lost at the end of this round and the next ones."""
        enemy.burns[(source, id(owner)) if isinstance(source, str) else id(source)] = Dose(owner, source, value, until=max(self.number, 1) + rounds - 1)

    def burning(self, enemy: Fighter) -> bool:
        return any(d.until >= self.number for d in enemy.burns.values())

    def dazed(self, enemy: Fighter) -> bool:
        """Stunned or frozen: from the hit to the end of the round it loses."""
        return (enemy.stunned or enemy.skipped_round == self.number
                or ("ere_glaciaire" in self.held and self.number % 2 == 0))

    def strongest(self) -> Fighter | None:
        foes = self.enemies_up()
        return next((e for e in foes if e.boss), max(foes, key=lambda e: e.attack * e.damage_mult, default=None))

    def friendly(self, power: Power, attacker: Fighter, f: Fighter, damage: float) -> None:
        """A team member hits another one, for a boss's ability."""
        self.lose(f, max(1, round(damage)), attacker, "frappe", f" · ✨ {power.label}")

    def log(self, kind: str, text: str, actor: Fighter | None = None, target: Fighter | None = None,
            amount: int = 0) -> None:
        hp = tuple(f.hp for f in self.team) + tuple(self.enemies_left())
        self.events.append(Event(kind, text, actor, target, amount, hp))

    def credit(self, source: "str | Power", metric: str, amount: int) -> None:
        """Count only measured, positive effects of an item (its key) or an
        ability; no counterfactual fight."""
        if amount > 0:
            if isinstance(source, str):
                stats = self.result.item_stats.setdefault(source, {})
            else:
                stats = self.result.ability_stats.setdefault(f"{source.owner.name} · {source.label}", {})
            stats[metric] = stats.get(metric, 0) + amount

    # ------------------------------------------------ effective values

    def standing(self) -> list[Fighter]:
        return [f for f in self.team if f.alive]

    def enemies_up(self) -> list[Fighter]:
        return [e for e in self.enemies if e.alive]

    def foes(self) -> list[Fighter]:
        """The enemies that can be hit."""
        return [e for e in self.enemies if self.within_reach(e)]

    @staticmethod
    def within_reach(enemy: Fighter | None) -> bool:
        return enemy is not None and enemy.alive and not enemy.buried

    def first_line(self) -> list[Fighter]:
        """Those the team reaches: the front row, then the back one."""
        foes = self.foes()
        return [e for e in foes if e.row == FRONT] or foes

    def behind(self) -> list[Fighter]:
        return [e for e in self.foes() if e.row == BACK]

    def target(self) -> Fighter | None:
        """Who the team attacks: the marked enemy, or one of the first line at random."""
        if self.within_reach(self.marked):
            return self.marked
        line = self.first_line()
        return self.rng.choice(line) if line else None

    def again(self, enemy: Fighter) -> Fighter | None:
        """Who a second hit goes to: the same enemy, or another if it fell."""
        return enemy if self.within_reach(enemy) else self.target()

    def mark(self, enemy: Fighter, source: "str | Power", owner: Fighter) -> None:
        """The whole team attacks it until it falls, or another is marked."""
        if enemy.alive and enemy is not self.marked:
            self.marked = enemy
            self.credit(source, "ennemis marqués", 1)
            by = named(source) if isinstance(source, str) else f"✨ {source.label}"
            self.log("mark", f"{by} : {enemy.name} est marqué !", owner, enemy)

    def has_mark(self) -> bool:
        return self.marked is not None and self.marked.alive

    def front_stands(self) -> bool:
        return any(f.alive and f.row == FRONT for f in self.team)

    def attack_of(self, f: Fighter) -> float:
        pct = self.total("attack_pct", f) + f.atk_bonus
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
        pct = self.total("defense_pct", f)
        pct += (it.CARAPACE_SHIELD_DEF if f.shield > 0 else it.CARAPACE_DEF) * f.has("eclat_carapace")
        pct += it.GALET_DEF * (f.has("galet") and f.row == FRONT)
        pct += it.CORNE_DEF * f.has("corne_defi")
        pct += it.HORDE_STEP * len(self.standing()) * f.has("instinct_horde")
        return f.defense * (1 + pct)

    def dodge_of(self, f: Fighter) -> float:
        if f.enemy:
            return f.dodge
        extra = it.DUVET_DODGE * f.has("duvet") + it.REFLET_DODGE * f.has("reflet_glace")
        return min(MAX_DODGE, f.dodge + self.total("dodge_pts", f) + extra)

    def crit_of(self, f: Fighter, enemy: Fighter) -> float:
        tenths = f.crit + it.OBSIDIENNE_CRIT * f.has("obsidienne") + it.DENT_CRIT * f.has("dent_requin")
        tenths += it.GRIFFE_CRIT * f.has("griffe_faucille")
        return tenths / 1000 + self.total("crit_pts", f, enemy)

    def speed_of(self, f: Fighter) -> float:
        speed = f.speed / 100 * max(0, 1 + it.TENDON_SPEED * f.has("tendon") + self.total("speed_pct", f))
        return speed * (it.PLUME_SPEED if f.has("plume_quetzal") and f.row == BACK else 1)

    def enemy_attack(self, enemy: Fighter) -> float:
        cut = enemy.slowed + (it.GLACIAIRE_ATK if "souffle_glaciaire" in self.held else 0)
        cut += sum(enemy.cuts.values()) + self.total("enemy_cut", enemy)
        return enemy.attack * max(MIN_ATTACK, 1 - cut)

    @staticmethod
    def enemy_defense(enemy: Fighter) -> float:
        return enemy.defense * max(MIN_DEFENSE, 1 - enemy.softened - sum(enemy.breaks.values()))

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
                self.log("item", f"{named('peinture')} prépare le prochain coup de {f.name}.", target=f)

    def check_root(self, f: Fighter) -> None:
        if f.alive and f.has("racine") and not f.root_used and f.hp < f.max_hp * it.RACINE_BELOW:
            f.root_used = True
            healed = self.heal(f, f.max_hp * it.RACINE_HEAL)
            self.credit("racine", "PV restaurés", healed)
            self.log("heal", f"{named('racine')} : {f.name} récupère {healed} PV.", f, f, healed)
            self.after_heal(f, healed)

    @staticmethod
    def poisoned(enemy: Fighter) -> bool:
        return bool(enemy.venom)

    def hit(self, attacker: Fighter, defender: Fighter, *, share: float = 1.0, mult: float = 1.0,
            verb: str = "attaque", free: bool = False, sweep: bool = False, source: "str | Power | None" = None,
            pierce: float = 0.0) -> bool:
        """One hit; True if it went through."""
        rng = self.rng
        ours = not attacker.enemy
        if not ours:
            for call in self.each("foil"):
                if why := call(attacker, defender, sweep):
                    self.log("block", f"🙈 {attacker.name} rate son coup : {why}.", attacker, defender)
                    return False
        sure = ours and self.hooks["sure_hit"] and any(call(attacker, defender) for call in self.each("sure_hit"))
        if not sure and rng.random() * 1000 < self.dodge_of(defender):
            self.log("dodge", f"🌀 {defender.name} esquive {attacker.name} !", attacker, defender)
            if not ours:
                if defender.has("duvet") and defender.duvet_round != self.number:
                    defender.duvet_round = self.number
                    defender.gauge += it.DUVET_GAUGE
                    self.credit("duvet", "gains de jauge", 1)
                    self.log("item", f"{named('duvet')} : {defender.name} gagne 0,25 de jauge.", defender)
                if defender.has("reflet_glace") and defender.reflet_round != self.number and attacker.alive:
                    defender.reflet_round = self.number
                    self.hit(defender, attacker, mult=it.REFLET_DMG, verb="contre-attaque", free=True, source="reflet_glace")
                for call in self.each("dodged"):
                    call(defender, attacker)
            return False
        if ours:
            a = self.attack_of(attacker)
            stone = (it.AIGUISER_POISON_PIERCE if self.poisoned(defender) else it.AIGUISER_PIERCE) if attacker.has("pierre_aiguiser") else 0
            kept = (1 - pierce) * (1 - min(1, self.total("pierce", attacker, defender)))
            d = self.enemy_defense(defender) * kept * (1 - stone)
        else:
            a, d = self.enemy_attack(attacker), self.defense_of(defender)
        damage = a * a / (a + max(d, 1)) * rng.uniform(0.9, 1.1) * share * mult * attacker.damage_mult
        crit = False
        if ours:
            if rng.random() < self.crit_of(attacker, defender):
                crit = True
                damage *= max(CRIT_MULT, it.GRIFFE_MULT if attacker.has("griffe_faucille") else 0,
                              *(call(attacker) for call in self.each("crit_mult")))
            if attacker.row == BACK and not attacker.summoned and self.front_stands():
                damage *= BACK_DAMAGE
            if attacker.has("croc_lait") and self.number <= it.CROC_LAIT_ROUNDS:
                damage *= it.CROC_LAIT_DMG
            if attacker.has("braise") and attacker.attacks == 1 and not free:
                damage *= it.BRAISE_FIRST
            if attacker.has("orbe_sang"):
                damage *= it.ORBE_DMG
            damage *= 1 + self.total("damage_pct", attacker, defender)
        else:
            if attacker.row == BACK and any(e.alive and e.row == FRONT for e in self.enemies):
                damage *= BACK_DAMAGE
            if sweep and defender.has("peau"):
                damage *= it.PEAU_SWEEP
            for call in self.each("taken_cut"):
                damage *= 1 - call(attacker, defender, sweep)
        if ours:
            for kind, factor, met in (("criniere", it.CRINIERE_DMG, self.burning), ("oeil_fetero", it.OEIL_DMG, self.dazed),
                                      ("encre", it.ENCRE_DMG, lambda e: e is self.marked)):
                if kind in self.held and met(defender):
                    before = min(defender.hp, max(1, round(damage)))
                    damage *= 1 + factor
                    self.credit(kind, "dégâts bonus", min(defender.hp, max(1, round(damage))) - before)
        notes = []
        if ours and stone > it.AIGUISER_PIERCE:
            normal_defense = self.enemy_defense(defender) * kept * (1 - it.AIGUISER_PIERCE)
            without_poison = damage * (a + max(d, 1)) / (a + max(normal_defense, 1))
            extra = min(defender.hp, max(1, round(damage))) - min(defender.hp, max(1, round(without_poison)))
            self.credit("pierre_aiguiser", "dégâts bonus (venin)", extra)
            notes.append(f"{named('pierre_aiguiser')} +{extra} dégâts (venin)")
        if ours and attacker.has("coeur_lave") and 2 * attacker.hp < attacker.max_hp:
            notes.append(f"{named('coeur_lave')} : blessé")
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
                notes.append(f"{named(kind)} +{extra} dégâts")
        damage = max(1, round(damage))
        if ours:
            if source:
                self.credit(source, "dégâts des attaques bonus", min(defender.hp, damage))
            self.wound_enemy(attacker, defender, damage, crit, verb, free, notes)
            return True
        return self.wound_team(attacker, defender, damage, verb, sweep)

    def wound_enemy(self, attacker: Fighter, enemy: Fighter, damage: int, crit: bool, verb: str, free: bool, notes=()) -> None:
        damage = min(damage, enemy.hp)
        enemy.hp -= damage
        line = f"{'🎯' if crit else '💥'} {attacker.name} {verb} {enemy.name} : -{damage}"
        if notes:
            line += " (" + " · ".join(notes) + ")"
        heals = []
        if attacker.has("resine") and self.standing():  # Bonehusk may strike after the last one's fall
            target = min(self.standing(), key=lambda g: g.hp / g.max_hp)
            healed = self.heal(target, target.max_hp * it.RESINE_HEAL)
            if healed:
                self.credit("resine", "PV restaurés", healed)
                line += f" ({ITEM['resine'].emoji} {target.name} +{healed})"
                heals.append((target, healed))
        self.log("crit" if crit else "attack", line, attacker, enemy, damage)
        for target, healed in heals:
            self.log("heal", "", attacker, target, healed)
            self.after_heal(target, healed)
        self.check_fall(enemy, attacker)
        self.after_team_damage(damage, attacker)
        if attacker.has("ambre_poisseuse"):
            poisoned = self.poisoned(enemy)
            before = enemy.slowed
            enemy.slowed = min(it.AMBRE_MAX, enemy.slowed + (it.AMBRE_POISON_STEP if poisoned else it.AMBRE_STEP))
            if poisoned and enemy.slowed > before:
                self.credit("ambre_poisseuse", "déclenchements renforcés", 1)
                self.log("item", f"{named('ambre_poisseuse')}, plus forte avec le venin : -{round(enemy.slowed * 100)} % d'Attaque pour {enemy.name}.", attacker)
        if attacker.has("machoire"):
            enemy.softened = min(it.MACHOIRE_MAX, enemy.softened + it.MACHOIRE_STEP)
        if attacker.has("dard"):
            self.poison(enemy, attacker, "dard", self.attack_of(attacker) * it.DARD_PCT, it.DARD_STACKS)
        if attacker.has("suie"):
            self.burn(enemy, attacker, "suie", self.attack_of(attacker) * it.SUIE_PCT, it.SUIE_ROUNDS)
        if attacker.has("encre") and not free and not self.has_mark():
            self.mark(enemy, "encre", attacker)
        if attacker.has("orbe_sang") and attacker.alive:
            before = attacker.hp
            attacker.hp = max(1, attacker.hp - round(attacker.max_hp * it.ORBE_COST))
            spent = before - attacker.hp
            if spent:
                self.sacrificed += spent
                self.credit("orbe_sang", "PV sacrifiés", spent)
                self.log("item", f"{named('orbe_sang')} : {attacker.name} sacrifie {spent} PV.", attacker, attacker, spent)
                self.check_root(attacker)
        for call in self.each("landed"):
            call(attacker, enemy, damage, crit, free)
        self.hit_this_round.add(id(enemy))
        if (crit and not free and not attacker.summoned and attacker.has("dent_requin")
                and self.dent_round != self.number and self.dent_source is None):
            self.dent_round = self.number
            self.dent_source = attacker
            self.log("item", f"{named('dent_requin')} : {attacker.name} prépare le coup d'un allié.", attacker)
        if (crit and "fulgurite" in self.held and not free and not attacker.summoned
                and self.fulgurite_round != self.number and self.foes()):
            others = [f for f in self.standing() if f is not attacker and not f.summoned]
            if others:
                self.fulgurite_round = self.number
                self.credit("fulgurite", "déclenchements", 1)
                self.log("item", f"{named('fulgurite')} : la foudre frappe !", attacker)
                for ally in self.rng.sample(others, min(it.FULGURITE_STRIKES, len(others))):
                    if target := self.target():
                        self.hit(ally, target, verb="foudroie", free=True, source="fulgurite")

    def after_team_damage(self, damage: int, actor: Fighter | None = None, shares=None) -> None:
        """Feed the chain from other allies, with a base-attack cap."""
        for f in self.team:
            if f.alive and f is not actor and f.has("chaine_alimentaire"):
                allied = damage * (1 - (shares or {}).get(id(f), 0))
                f.flat_atk = min(f.attack * it.CHAINE_CAP, f.flat_atk + allied * it.CHAINE_PCT)

    def direct(self, enemy: Fighter, damage: float, line: str, actor: Fighter | None = None,
               *, source: "str | Power | None" = None, shares=None) -> int:
        """Damage ignoring defense and dodge (poison, thorns, impact); returns it."""
        damage = min(max(1, round(damage)), enemy.hp)
        if damage <= 0:
            return 0
        enemy.hp -= damage
        if source:
            self.credit(source, "dégâts directs", damage)
        self.log("effect", f"{line} : -{damage}", actor, enemy, damage)
        self.check_fall(enemy, actor)
        self.after_team_damage(damage, actor, shares)
        return damage

    def wound_team(self, enemy: Fighter, f: Fighter, damage: int, verb: str, sweep: bool = False,
                   redirected: bool = False) -> bool:
        """An enemy's hit reaches `f`; True unless it was cancelled.
        `redirected`: an ability already moved it here from someone else."""
        if f.immune_until >= self.number:
            self.log("block", f"🛡️ {f.name} est intouchable !", f, f)
            return False
        if f.has("coquille_oeuf") and not f.shell_used:
            f.shell_used = True
            self.log("block", f"{named('coquille_oeuf')} : {f.name} ne sent rien.", f, f)
            return False
        if not redirected:
            for call in self.each("guard"):
                damage = call(enemy, f, damage, sweep)
                if damage <= 0 or not f.alive:
                    return False
        lost, absorbed = self.lose(f, damage, enemy, verb)
        if (lost or absorbed) and f.has("cuir_epineux") and enemy.alive:
            self.direct(enemy, lost * it.CUIR_REFLECT + absorbed * it.CUIR_SHIELD_REFLECT,
                        f"{named('cuir_epineux')} : {enemy.name} se pique sur {f.name}", f, source="cuir_epineux")
        if f.has("oeil_fetero") and not f.gaze_used and self.stun(enemy):
            f.gaze_used = True
            self.credit("oeil_fetero", "ennemis étourdis", 1)
            self.log("item", f"{named('oeil_fetero')} : {enemy.name} croise le regard de {f.name} et se fige.", f, enemy)
        for power, call in tuple(self.hooks["struck"]):
            # Its own fall doesn't stop what being hit triggers.
            if self.works(power) or power.owner is f:
                call(enemy, f, lost)
        self.check_root(f)
        if not f.alive:
            self.fallen(f)
        return True

    def lose(self, f: Fighter, damage: int, attacker: Fighter, verb: str, note: str = "") -> tuple[int, int]:
        """The team member's shield, then its hit points: (lost, absorbed)."""
        absorbed = min(f.shield, damage)
        f.shield -= absorbed
        damage -= absorbed
        saviour = None
        if damage >= f.hp:
            if ("sang_froid" in self.held and self.number <= it.SANG_FROID_ROUNDS
                    and not f.sang_froid_used and not f.summoned):
                f.sang_froid_used = True
                self.credit("sang_froid", "KO évités", 1)
                damage = f.hp - 1
                note += f" · {named('sang_froid')} : coup fatal évité"
            else:
                saviour = next((p for p, call in tuple(self.hooks["save"]) if self.works(p) and call(f)), None)
                if saviour:
                    damage = f.hp - 1
                    note += f" · ✨ {saviour.label} : coup fatal évité"
        damage = min(damage, f.hp)
        f.hp -= damage
        self.taken += damage
        self.absorbed += absorbed
        burst = min(absorbed, f.bubble)
        f.bubble -= burst
        self.credit("bulle", "dégâts absorbés", burst)
        if f.has("bouclier_ecailles"):
            self.credit("bouclier_ecailles", "dégâts absorbés", absorbed - burst)
        line = f"{attacker.emoji} {attacker.name} {verb} {f.name} : -{damage}" + (f" (🛡️ {absorbed} absorbés)" if absorbed else "")
        line += note
        if not f.alive:
            line += " · ☠️ KO"
        self.log("hurt", line, attacker, f, damage)
        if not f.alive:
            self.log("ko", "", attacker, f)
            if not attacker.enemy:
                self.fallen(f)
        elif saviour and saviour.left:
            self.mend(saviour, f, f.max_hp * saviour.left)
        return damage, absorbed

    def fallen(self, f: Fighter) -> None:
        if f.has("oeuf_fossile") and not f.egg_used:
            f.egg_used = True
            f.rebirth_pending = True
            f.hp = max(1, round(f.max_hp * it.OEUF_REVIVE))
            self.credit("oeuf_fossile", "résurrections", 1)
            self.log("revive", f"{named('oeuf_fossile')} : {f.name} renaît !", f, f)
            return
        if "lazare" in self.held and not f.lazarus_used and not f.summoned:
            f.lazarus_used = True
            f.hp = max(1, round(f.max_hp * it.LAZARE_REVIVE))
            self.credit("lazare", "résurrections", 1)
            self.log("revive", f"{named('lazare')} : {f.name} revient d'entre les morts !", f, f)
            return
        if f.summoned:
            return
        for call in self.each("revive"):
            if call(f):
                return
        for g in self.standing():
            if g.has("cri_ralliement"):
                before = g.atk_bonus
                g.atk_bonus = min(it.RALLIEMENT_MAX, g.atk_bonus + it.RALLIEMENT_ATK)
                if g.atk_bonus > before:
                    self.log("item", f"{named('cri_ralliement')} : {g.name} venge les siens (+{round(g.atk_bonus * 100)} % d'Attaque).", g)
        for call in self.each("ally_fell"):
            call(f)
        alive = [g for g in self.standing() if not g.summoned]
        if len(alive) == 1 and alive[0].has("dernier_geant") and not alive[0].giant:
            last = alive[0]
            last.giant = True
            last.immune_until = self.number + it.GEANT_ROUNDS - 1
            last.hp = last.max_hp
            self.log("item", f"{named('dernier_geant')} : {last.name} se dresse seul !", last)

    # ------------------------------------------------ turns

    def pick(self, f: Fighter) -> Fighter | None:
        """Who `f` attacks: a mark comes before its own choice."""
        if not self.within_reach(self.marked):
            if target := next((t for call in self.each("pick_target") if (t := call(f))), None):
                return target
        return self.target()

    def team_attack(self, f: Fighter) -> None:
        f.attacks += 1
        f.normal_this_round += 1
        target = self.pick(f)
        self.hit(f, target)
        if f.normal_this_round == 2 and not f.summoned:
            for g in self.standing():
                if g is not f and g.row == BACK and g.has("empreinte") and g.empreinte_round != self.number:
                    g.empreinte_round = self.number
                    if not g.empreinte_pending:
                        g.empreinte_pending = True
                        self.log("item", f"{named('empreinte')} : {f.name} prépare le prochain coup de {g.name}.", f, g)
        for call in self.each("followup"):
            call(f, target)
        if f.has("ammonite") and f.attacks % it.AMMONITE_EVERY == 0 and f.alive and (target := self.again(target)):
            self.hit(f, target, mult=it.AMMONITE_DMG, verb="frappe encore", free=True, source="ammonite")

    def act(self, f: Fighter) -> None:
        """A team member's turn: its attacks of the round."""
        if not f.alive or f.frozen or f.acted_round == self.number or not self.foes():
            return
        f.acted_round = self.number
        f.gauge += self.speed_of(f)
        while f.gauge >= FULL_GAUGE and f.alive and self.foes():
            f.gauge -= 1
            self.team_attack(f)

    def team_turn(self) -> None:
        for f in list(self.team):
            self.act(f)

    def enemies_turn(self) -> None:
        """Every enemy standing acts once; on a sweep round, only the boss
        (the first one standing without it) sweeps, the others hit as usual."""
        foes = self.enemies_up()
        leader = next((e for e in foes if e.boss), foes[0] if foes else None)
        sweeps = self.number % (SWEEP_EVERY + int(self.total("sweep_delay"))) == 0
        for enemy in foes:
            if enemy.alive and self.standing():
                self.enemy_turn(enemy, sweeps=enemy is leader and sweeps)

    def sweep_one(self, enemy: Fighter, target: Fighter) -> bool:
        share = next((call(enemy) for p, call in self.hooks["sweep_share"] if p.owner is enemy and self.works(p)), SWEEP_DAMAGE)
        return self.hit(enemy, target, share=share, verb="touche", sweep=True)

    def enemy_turn(self, enemy: Fighter, sweeps: bool) -> None:
        if "ere_glaciaire" in self.held and self.number % 2 == 0:
            self.log("skip", f"{named('ere_glaciaire')} : {enemy.name} est pris dans la glace.", enemy)
            return
        if enemy.stunned:
            enemy.stunned = False
            enemy.skipped_round = self.number
            self.log("skip", f"💫 {enemy.name} perd son tour.", enemy)
            return
        if enemy.buried:
            return
        if sweeps:
            self.sweep(enemy)
        else:
            alive = self.standing()
            hidden = [f for f in alive if self.hooks["hides"] and any(call(f) for call in self.each("hides"))]
            alive = [f for f in alive if not any(f is h for h in hidden)] or alive
            target = next((f for call in self.each("lure") if (f := call(enemy)) and f.alive), None)
            if target is None:
                taunts = [f for f in alive if f.has("corne_defi")]
                front = [f for f in alive if f.row == FRONT]
                target = self.rng.choice(taunts or front or alive)
            self.hit(enemy, target)
        for call in self.each("enemy_extra"):
            if enemy.alive and self.standing():
                call(enemy, sweeps)

    def sweep(self, enemy: Fighter) -> None:
        self.log("sweep", f"🌪️ {enemy.name} frappe toute l'équipe !", enemy)
        if not any(call(enemy) for call in self.each("sweep")):
            touched = []
            for target in self.standing():
                if not enemy.alive:  # a counter can knock it out mid-sweep
                    break
                if target.has("plume_quetzal"):
                    self.log("block", f"🪽 {target.name} s'envole au-dessus du coup.", target, target)
                    continue
                if target.alive and self.sweep_one(enemy, target):
                    touched.append(target)
            for power, call in tuple(self.hooks["swept"]):
                if self.works(power) and any(power.owner is f for f in touched):
                    call(enemy)
        for f in self.standing():
            if f.has("coeur_volcan") and enemy.alive:
                self.log("item", f"{named('coeur_volcan')} : {f.name} entre en éruption !", f)
                self.hit(f, enemy, mult=it.VOLCAN_DMG, verb="brûle", free=True, source="coeur_volcan")
                enemy.stunned = True

    def start_of_round(self) -> None:
        self.hit_this_round.clear()
        for f in self.team:
            f.normal_this_round = 0
        if "cambrien" in self.held:
            members = [f for f in self.standing() if not f.summoned]
            if members:
                f, name = self.rng.choice(members), self.rng.choice(MUTATIONS)
                self.log("item", f"{named('cambrien')} : {f.name} gagne « {POWERS[name].label} » !", f)
                self.credit("cambrien", "capacités gagnées", 1)
                self.grant(f, name)
        holder = next((f for f in self.standing() if f.has("fougere")), None)
        if holder:
            restored = [(g, self.heal(g, g.max_hp * it.FOUGERE_HEAL)) for g in self.standing()]
            healed = sum(amount for _, amount in restored)
            if healed:
                self.credit("fougere", "PV restaurés", healed)
                self.log("heal", f"{named('fougere')} : l'équipe récupère {healed} PV.", holder, None, healed)
                for g, amount in restored:
                    self.after_heal(g, amount)
        for call in self.each("round_start"):
            call()

    def end_of_round(self) -> None:
        for enemy in self.enemies_up():
            self.fester(enemy)
            burns = [d for d in enemy.burns.values() if d.until >= self.number]
            if burns and enemy.alive:
                self.wear(enemy, burns, f"🔥 {enemy.name} brûle")
        for f in self.standing():
            if f.has("baies"):
                healed = self.heal(f, f.max_hp * it.BAIES_HEAL)
                if healed:
                    self.credit("baies", "PV restaurés", healed)
                    self.log("heal", f"{named('baies')} : {f.name} récupère {healed} PV.", f, f, healed)
                    self.after_heal(f, healed)
        for call in self.each("round_end"):
            call()
        for f in self.team:
            f.frozen = False

    def fester(self, enemy: Fighter) -> None:
        doses = list(enemy.venom.values())
        if not doses:
            return
        if "souffle_glaciaire" in self.held:
            base = min(enemy.hp, max(1, round(sum(d.stacks * d.value for d in doses))))
            dealt = self.wear(enemy, doses, f"🦂 Le venin ronge {enemy.name}, plus fort avec {named('souffle_glaciaire')}",
                              1 + it.GLACIAIRE_POISON, base)
            self.credit("souffle_glaciaire", "dégâts bonus (venin)", dealt - base)
        else:
            self.wear(enemy, doses, f"🦂 Le venin ronge {enemy.name}")
        for dose in doses:
            dose.stacks += dose.growth

    def wear(self, enemy: Fighter, doses: list[Dose], line: str, mult: float = 1.0, credited: int | None = None) -> int:
        """The end of a round's poison or burns, one line for all, each source
        credited with its part."""
        total = sum(d.stacks * d.value for d in doses)
        shares: dict[int, float] = {}
        for d in doses:
            shares[id(d.owner)] = shares.get(id(d.owner), 0) + d.stacks * d.value / total
        dealt = self.direct(enemy, total * mult, line, shares=shares)
        for d in doses:
            part = round((dealt if credited is None else credited) * d.stacks * d.value / total)
            self.credit(d.source, "dégâts directs", part)
        return dealt

    def enemies_left(self) -> list[int]:
        """The enemies' hit points as shown: in pool mode, what's left of the pool."""
        return [-1 if e.absent else max(0, e.hp - self.reserve) for e in self.enemies]

    def check_fall(self, enemy: Fighter, killer: Fighter | None = None) -> None:
        if self.reserve:
            if not self.pool_fell and self.enemies_left() == [0]:
                self.pool_fell = True
                self.log("fall", f"☠️ **{enemy.name} tombe !** L'équipe continue de frapper pour le butin.", None, enemy)
        elif not enemy.alive:
            self.log("fall", f"☠️ **{enemy.name} tombe !**", None, enemy)
            for call in self.each("foe_fell"):
                call(enemy, killer)

    def snapshot(self, header: str) -> None:
        self.result.rounds.append(Round(header, self.events, [f.hp for f in self.team], self.enemies_left(),
                                        [f.max_hp for f in self.team]))
        self.events = []

    def unpack(self) -> None:
        """What the items do as the fight starts."""
        for f in list(self.team):
            # A boss's ability may have felled them all already.
            frail = min((g for g in self.standing() if not g.summoned), key=lambda g: g.hp, default=None)
            if frail and f.has("bulle"):
                amount = round(frail.max_hp * it.BULLE_SHIELD)
                frail.shield += amount
                frail.bubble += amount
                self.log("item", f"{named('bulle')} : une bulle protège {frail.name} ({amount} PV).", f, frail)
            if f.has("criniere") and (enemy := self.target()):
                self.burn(enemy, f, "criniere", self.attack_of(f) * it.CRINIERE_PCT, it.CRINIERE_ROUNDS)
                self.log("item", f"{named('criniere')} : {enemy.name} prend feu.", f, enemy)

    def play(self) -> FightResult:
        start_hp = sum(e.hp for e in self.enemies)
        self.pool_fell = bool(self.reserve) and self.enemies_left() == [0]  # already fallen: nothing to announce
        for power in tuple(self.powers):
            if "start" in power.hooked:
                power.start()
        self.unpack()
        for number in range(1, self.max_rounds + 1):
            if not self.enemies_up() or not self.standing():
                break
            self.number = number
            self.start_of_round()
            for call in self.each("before_enemies"):
                call()
            self.enemies_turn()
            self.team_turn()
            self.end_of_round()
            self.snapshot(f"**Tour {number}**")
        impact = (self.taken + self.absorbed) * it.METEORITE_PCT + self.sacrificed * it.METEORITE_SACRIFICE
        if "meteorite" in self.held and self.enemies_up() and impact:
            for enemy in self.enemies_up():  # what the first can't take falls on the next
                if impact > 0:
                    impact -= self.direct(enemy, impact, f"{named('meteorite')} : elle retombe sur {enemy.name}", source="meteorite")
            self.snapshot("**Impact !**")
        self.result.won = not any(hp > 0 for hp in self.enemies_left())
        self.result.damage = start_hp + self.arrived - sum(e.hp for e in self.enemies)
        for call in self.each("finish"):
            call(self.result.won)
        return self.result


def simulate(team: list[Fighter], enemies: list[Fighter] | Fighter, rng: random.Random | None = None,
             max_rounds: int = MAX_ROUNDS, pool: int | None = None) -> FightResult:
    """Play a fight to the end: every enemy falls (won), the team falls or
    `max_rounds` pass. The fighters are changed in place (bonuses, hit points); the
    result's team and enemies are in fight order, front row first, with the
    Reflet de Gemini's clone at the end. With `pool`, the only enemy starts with that many hit
    points but the attack goes on once they're gone: the result's damage
    counts it all, its rounds show the pool, and `won` says it's empty."""
    enemies = [enemies] if isinstance(enemies, Fighter) else list(enemies)
    return _Fight(list(team), enemies, rng or random.Random(), max_rounds, pool).play()
