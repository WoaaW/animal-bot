"""World 2's abilities, one per creature, as the fight engine (bot/combat.py)
plays them. Each `Power` holds everything about one: its name, its numbers,
the text players read (built from those numbers, so it can't lie) and what it
does, by overriding the hooks the engine calls (HOOKS).

An ability works while its creature stands; those acting as it falls are
`posthumous` and check by themselves. Two copies of a creature don't add up
(combat.working_abilities). Among the enemies only the bosses use theirs
(`boss = True`: made for that side, never given to a team).

Orders of magnitude, for the numbers: between equals a hit takes about 5 % of
the target's hit points, a fight lasts 5 to 10 rounds, and the enemies hit
much harder than the team. `python -m scripts.balance_abilities` measures what
each one is worth."""

import math
import string

# The hooks, in the order of a round. `f` is a member of the team; `enemy`
# one of the enemies, the one hitting or being hit.
HOOKS = (
    "prepare",        # () before the fight exists: summon, nothing logged
    "start",          # () the fight begins, or the ability has just been received
    "round_start", "before_enemies",  # ()
    # Values, added up for whoever they concern.
    "attack_pct", "defense_pct", "speed_pct",  # (f)
    "dodge_pts",      # (f) tenths of a percent
    "crit_pts",       # (f, enemy) share: 0.10 for 10 points
    "enemy_cut",      # (enemy) share of its attack lost
    "damage_pct",     # (f, enemy) added to what f's hit does
    "pierce",         # (f, enemy) share of the defense ignored
    "sure_hit",       # (f, enemy) → True: can't be dodged
    "crit_mult",      # (f) what its critical hits are multiplied by (the best counts)
    # The team's attacks.
    "pick_target",    # (f) → the enemy it attacks, unless one is marked
    "landed",         # (f, enemy, damage, crit, free) a hit went through
    "followup",       # (f, enemy) after a normal attack, dodged or not
    "foe_fell",       # (enemy, killer)
    # The enemies' attacks.
    "sweep_delay",    # () → rounds added between two sweeps
    "sweep",          # (enemy) → True: cancelled
    "swept",          # (enemy)
    "hides",          # (f) → True: enemies ignore it
    "lure",           # (enemy) → who it must attack
    "foil",           # (enemy, f, sweep) → why it misses
    "taken_cut",      # (enemy, f, sweep) share of the damage avoided
    "guard",          # (enemy, f, damage, sweep) → the damage left, 0 for a hit cancelled
    "save",           # (f) → True: a fatal hit leaves it 1 hit point
    "dodged", "struck",  # (f, enemy) / (enemy, f, damage): hit points lost
    "revive",         # (f) → True: it's back up
    "ally_fell",      # (f) for good
    "round_end", "recharge", "finish",  # () / () once-only uses given back / (won)
    # A boss's.
    "sweep_share",    # (enemy) → a sweep's share of a normal hit
    "enemy_extra",    # (enemy, sweeps) after its action
)


# How much more an ability does at each growth step, which its creature's rank
# gives (stats.RANK_ABILITY).
GROWTH = (0, 0.25, 0.5)


class _Text(string.Formatter):
    """{x:%} → "20 %", {x:p} → "20" (points), {x:pts} (tenths of a percent) →
    "8", {x:x} → "×2,5", {x:n} → "2,5", a multiplier too."""

    def format_field(self, value, spec):
        if spec == "%":
            value = f"{value * 100:g} %"
        elif spec == "p":
            value = f"{value * 100:g}"
        elif spec == "pts":
            value = f"{value / 10:g}"
        elif spec == "x":
            value = f"×{value:g}"
        elif spec == "n":
            value = f"{value:g}"
        return str(value).replace(".", ",")


def _grown(name: str, value, spec: str, more: float):
    """One number of an ability once it has grown, rounded to be readable."""
    if spec in ("x", "n"):  # a multiplier: only what it adds grows
        return round(1 + (value - 1) * (1 + more), 2)
    if spec == "pts":
        return 5 * round(value * (1 + more) / 5)
    # A cap on what's lost is better lower; a share avoided can't pass 100 %.
    value = value / (1 + more) if name == "cap" else value * (1 + more)
    if name in ("less", "chance"):
        value = min(value, 1)
    return round(value, 2 if value >= 0.1 else 3)


class Power:
    creature = label = text = ""
    # With its creature's rank, the text's shares, points and multipliers grow
    # by GROWTH, but the counts, durations and these: thresholds and prices.
    fixed: tuple[str, ...] = ("above", "below", "cost")
    # For those with nothing to grow, or not enough: numbers that are 0 at
    # first, with their value at each step, told by `more`.
    learned: dict[str, tuple[float, float]] = {}
    more = ""
    left = 0  # what a fatal hit it stops leaves, besides 1 hit point
    boss = False        # an enemy's: never works in a team
    posthumous = False  # its hooks are called even once its owner has fallen
    sign = False        # one of the zodiac's, for Ophiuchus
    steady = False      # its owner can't be frozen
    hooked: tuple[str, ...] = ()

    def __init_subclass__(cls):
        cls.hooked = tuple(h for h in HOOKS if hasattr(cls, h))

    def __init__(self, fight, owner, level: int = 0):
        self.fight, self.owner = fight, owner
        for name, value in self.growth(level).items():
            setattr(self, name, value)
        self.used = False  # "une fois par combat"
        self.count = 0

    @classmethod
    def growth(cls, level: int) -> dict[str, float]:
        """The numbers that change at this growth step, with their value."""
        if not level:
            return {}
        found = {
            name: _grown(name, getattr(cls, name), spec, GROWTH[level])
            for _, name, spec, _ in string.Formatter().parse(cls.text) if spec and name not in cls.fixed
        }
        return found | {name: steps[level - 1] for name, steps in cls.learned.items()}

    @classmethod
    def effect(cls, level: int = 0) -> str:
        values = {k: getattr(cls, k) for c in reversed(cls.__mro__) for k in vars(c) if not k.startswith("_")}
        text = f"{cls.text} {cls.more}" if level and cls.more else cls.text
        return _Text().format(text, **values | cls.growth(level))

    @classmethod
    def progress(cls, before: int, after: int) -> str:
        """What a growth step brings: "25 % → 31 % · Ses coups font …", empty
        if nothing changes."""
        if before == after:
            return ""
        old, new, shown = cls.growth(before), cls.growth(after), _Text()
        parts = [
            f"{shown.format_field(old.get(name, getattr(cls, name)), spec)} → {shown.format_field(new[name], spec)}"
            for _, name, spec, _ in string.Formatter().parse(cls.text) if spec and name in new
        ]
        if cls.more:
            parts.append(shown.format(cls.more, **new))
        return " · ".join(parts)

    # What they do, told and counted.

    def say(self, text: str, target=None, kind: str = "item") -> None:
        self.fight.log(kind, f"✨ {self.label} : {text}", self.owner, target)

    def once(self) -> bool:
        """True the first time (and again once recharged)."""
        if self.used:
            return False
        self.used = True
        self.fight.credit(self, "déclenchements", 1)
        return True

    def strike(self, enemy, mult: float, verb: str = "frappe encore", **kwargs) -> None:
        """A free hit, which never triggers another."""
        if enemy is not None and enemy.alive:
            self.fight.hit(self.owner, enemy, mult=mult, verb=verb, free=True, source=self, **kwargs)

    def strike_all(self, mult: float, verb: str = "frappe", **kwargs) -> None:
        for enemy in self.fight.foes():
            self.strike(enemy, mult, verb, **kwargs)

    def others(self, enemy) -> list:
        return [e for e in self.fight.foes() if e is not enemy]

    def mend(self, f, share: float) -> int:
        return self.fight.mend(self, f, f.max_hp * share)

    def mend_all(self, share: float) -> None:
        healed = sum(self.fight.mend(self, f, f.max_hp * share, quiet=True) for f in self.fight.standing())
        if healed:
            self.say(f"l'équipe récupère {healed} PV.")

    def shield(self, f, share: float) -> None:
        f.shield += round(f.max_hp * share)

    def poison(self, enemy, share: float, cap: int = 1, growth: int = 0) -> None:
        self.fight.poison(enemy, self.owner, self, self.fight.attack_of(self.owner) * share, cap, growth)

    def burn(self, enemy, share: float, rounds: int = 2) -> None:
        self.fight.burn(enemy, self.owner, self, self.fight.attack_of(self.owner) * share, rounds)

    def stun(self, enemy, why: str = "est étourdi") -> None:
        if self.fight.stun(enemy):
            self.fight.credit(self, "actions annulées", 1)
            self.say(f"{enemy.name} {why}.", enemy)

    def mark(self, enemy) -> None:
        self.fight.mark(enemy, self, self.owner)

    def cut(self, enemy, step: float, cap: float) -> None:
        """The enemy loses attack for good."""
        enemy.cuts[id(self)] = min(cap, enemy.cuts.get(id(self), 0) + step)

    def direct(self, enemy, damage: float, line: str) -> int:
        return self.fight.direct(enemy, damage, f"✨ {self.label} : {line}", self.owner, source=self)


POWERS: dict[str, type[Power]] = {}


def of(creature: str, label: str, text: str):
    def register(cls):
        cls.creature, cls.label, cls.text, cls.__name__ = creature, label, text, creature
        assert creature not in POWERS, creature
        POWERS[creature] = cls
        return cls
    return register


# ---------------------------------------------------------------- Forêt Murmurante


@of("Kawabun", "Gros câlin", "À la fin de chaque tour, soigne l'allié le plus blessé de {heal:%} de ses PV max.")
class _(Power):
    heal = 0.03

    def round_end(self):
        hurt = [f for f in self.fight.standing() if f.hp < f.max_hp]
        if hurt:
            self.mend(min(hurt, key=lambda f: f.hp / f.max_hp), self.heal)


@of("Mobun", "Petite sieste", "Dort au 1er tour, puis +{atk:%} d'Attaque jusqu'à la fin.")
class _(Power):
    atk = 0.25
    learned = {"atk": (0.29, 0.33)}

    def round_start(self):
        if self.fight.number == 1:
            self.owner.frozen = True
            self.say(f"{self.owner.name} dort…")

    def attack_pct(self, f):
        return self.atk if f is self.owner and self.fight.number > 1 else 0


@of("Noxluff", "Spores légères", "Le premier ennemi qui touche l'équipe est empoisonné : il perd {dose:%} de l'Attaque de Noxluff par tour.")
class _(Power):
    dose = 0.15

    def struck(self, enemy, f, damage):
        if enemy.alive and self.once():
            self.poison(enemy, self.dose)
            self.say(f"{enemy.name} est empoisonné.", enemy)


@of("Nipwing", "Croque-cheville", "+{dmg:%} de dégâts contre un ennemi qui a encore plus de {above:%} de ses PV.")
class _(Power):
    dmg, above = 0.25, 0.75

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and enemy.hp > enemy.max_hp * self.above else 0


@of("Loamy", "Motte de terre", "Commence avec un bouclier de {amount:%} de ses PV.")
class _(Power):
    amount = 0.20

    def start(self):
        self.shield(self.owner, self.amount)


@of("Catermoth", "Métamorphose", "Au {at}e tour, sort de son cocon : tous ses PV reviennent et +{speed:%} de Vitesse.")
class _(Power):
    at, speed, atk = 4, 0.10, 0
    learned, more = {"atk": (0.20, 0.40)}, "Et +{atk:%} d'Attaque."

    def attack_pct(self, f):
        return self.atk if f is self.owner and self.fight.number >= self.at else 0

    def round_start(self):
        if self.fight.number >= self.at and self.once():
            self.say(f"{self.owner.name} sort de son cocon !")
            self.mend(self.owner, 1)

    def speed_pct(self, f):
        return self.speed if f is self.owner and self.fight.number >= self.at else 0


@of("Mandrake", "Parfum hypnotique", "Chaque coup a {chance:%} de chances d'étourdir l'ennemi.")
class _(Power):
    chance = 0.15

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and self.fight.rng.random() < self.chance:
            self.stun(enemy, "s'endort")


@of("Duskhorn", "Bois protecteurs", "À l'avant, les alliés de l'arrière subissent {less:%} de dégâts en moins.")
class _(Power):
    less = 0.30

    def taken_cut(self, enemy, f, sweep):
        return self.less if self.owner.row == 1 and f.row == 2 else 0


@of("Bramblewisp", "Ronces", "Renvoie {back:%} des PV qu'il perd.")
class _(Power):
    back = 0.10

    def struck(self, enemy, f, damage):
        if f is self.owner and enemy.alive:
            self.direct(enemy, damage * self.back, f"{enemy.name} se pique")


@of("Blightmane", "Nuage toxique", "Au début du combat, empoisonne tous les ennemis : ils perdent {dose:%} de son Attaque par tour.")
class _(Power):
    dose = 0.15

    def start(self):
        for enemy in self.fight.foes():
            self.poison(enemy, self.dose)
        self.say("tous les ennemis sont empoisonnés.")


@of("Bao", "Patte lourde", "Un coup sur {every} étourdit l'ennemi.")
class _(Power):
    every, dmg = 3, 0
    learned, more = {"dmg": (0.10, 0.20)}, "+{dmg:%} de dégâts."

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.count += 1
            if self.count % self.every == 0 and enemy.alive:
                self.stun(enemy)


@of("Verdantmane", "Roi de la clairière", "+{atk:%} d'Attaque pour toute l'équipe par créature de la Forêt Murmurante qu'elle contient, lui compris.")
class _(Power):
    atk = 0.05

    def attack_pct(self, f):
        return self.atk * sum("foret" in g.tags for g in self.fight.team)


@of("Imperial Widow", "Toile impériale", "Prend l'ennemi le plus fort dans sa toile : il n'agit pas au 1er tour, puis perd {step:%} d'Attaque par tour (max. -{most:%}).")
class _(Power):
    step, most = 0.02, 0.10
    learned = {"step": (0.03, 0.04), "most": (0.15, 0.20)}

    def start(self):
        self.caught = self.fight.strongest()
        if self.caught:
            self.stun(self.caught, "est pris dans la toile")

    def enemy_cut(self, enemy):
        return min(self.most, self.step * (self.fight.number - 1)) if enemy is self.caught else 0


@of("Grovewarden", "Racines profondes", "Prend sur lui la moitié des dégâts destinés à l'allié qui a le moins de PV, et subit {less:%} de dégâts en moins.")
class _(Power):
    less = 0.35

    def taken_cut(self, enemy, f, sweep):
        return self.less if f is self.owner else 0

    def guard(self, enemy, f, damage, sweep):
        me = self.owner
        if f is me or damage < 2 or f is not min(self.fight.standing(), key=lambda g: g.hp):
            return damage
        half = damage // 2
        self.fight.credit(self, "dégâts détournés", half)
        self.fight.wound_team(enemy, me, max(1, round(half * (1 - self.less))), "touche", redirected=True)
        return damage - half


@of("Xinbal", "Danse féerique", "+{dodge:pts} points d'Esquive pour toute l'équipe ; chaque fois qu'un allié esquive, attaque gratuitement.")
class _(Power):
    dodge = 110

    def dodge_pts(self, f):
        return self.dodge

    def dodged(self, f, enemy):
        self.strike(self.fight.target(), 1, "danse et frappe")


@of("Carbuncle", "Rubis vivant", "Le premier balayage du combat ne touche personne : il frappe chaque ennemi à {mult:%} de l'Attaque de Carbuncle.")
class _(Power):
    mult, less = 1.2, 0
    learned, more = {"less": (0.20, 0.40)}, "Les suivants font {less:%} de dégâts en moins."

    def taken_cut(self, enemy, f, sweep):
        return self.less if sweep else 0

    def sweep(self, enemy):
        if not self.once():
            return False
        self.say("le balayage est renvoyé !")
        self.strike_all(self.mult, "renvoie le coup sur")
        return True


@of("Kitsune", "Neuf queues", "Neuf queues brûlent à la place de ses PV : chacune absorbe jusqu'à {each:%} de ses PV, puis frappe l'ennemi à {mult:%}.")
class _(Power):
    tails, each, mult = 9, 0.10, 0.95

    def guard(self, enemy, f, damage, sweep):
        if f is not self.owner or self.count >= self.tails:
            return damage
        size = max(1, f.max_hp * self.each)
        burnt = min(self.tails - self.count, math.ceil(damage / size))
        self.count += burnt
        absorbed = min(damage, round(burnt * size))
        self.fight.credit(self, "dégâts absorbés", absorbed)
        self.say(f"{burnt} queue{'s' * (burnt > 1)} de {f.name} brûle{'nt' * (burnt > 1)}, il en reste {self.tails - self.count}.", f, "block")
        for _ in range(burnt):
            self.strike(enemy, self.mult, "enflamme")
        return damage - absorbed


# ---------------------------------------------------------------- Pics Brisés


@of("Spiralback", "Rentré dans sa coquille", "Sous {below:%} de PV, Défense {times:x} mais Vitesse divisée par deux.")
class _(Power):
    below, times = 0.5, 3

    def _inside(self, f):
        return f is self.owner and f.hp < f.max_hp * self.below

    def defense_pct(self, f):
        return self.times - 1 if self._inside(f) else 0

    def speed_pct(self, f):
        return -0.5 if self._inside(f) else 0


@of("Quickpaw", "Premier bond", "Attaque deux fois au 1er tour.")
class _(Power):
    dmg = 0
    learned, more = {"dmg": (0.12, 0.25)}, "Ce tour-là, +{dmg:%} de dégâts."

    def round_start(self):
        if self.fight.number == 1:
            self.owner.gauge += 1

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and self.fight.number == 1 else 0


@of("Woolhorn", "Laine épaisse", "Subit {less:%} de dégâts en moins des balayages.")
class _(Power):
    less = 0.50

    def taken_cut(self, enemy, f, sweep):
        return self.less if sweep and f is self.owner else 0


@of("Grumblehorn", "Tête de mule", "Survit une fois à un coup fatal, avec 1 PV.")
class _(Power):
    learned, more = {"left": (0.08, 0.15)}, "Récupère alors {left:%} de ses PV."

    def save(self, f):
        return f is self.owner and self.once()


@of("Breezy", "Courant d'air", "+{dodge:pts} points d'Esquive.")
class _(Power):
    dodge = 130

    def dodge_pts(self, f):
        return self.dodge if f is self.owner else 0


@of("Bristletusk", "Charge", "Plus il lui reste de PV, plus il frappe fort (jusqu'à +{atk:%} d'Attaque).")
class _(Power):
    atk = 0.28

    def attack_pct(self, f):
        return self.atk * f.hp / f.max_hp if f is self.owner else 0


@of("Greyfang", "Instinct de meute", "+{atk:%} d'Attaque, et autant par autre créature à crocs dans l'équipe.")
class _(Power):
    atk = 0.12

    def attack_pct(self, f):
        return self.atk * max(1, sum("croc" in g.tags for g in self.fight.team)) if f is self.owner else 0


@of("Greathorn", "Coup de cornes", "Son tout premier coup sonne l'ennemi : au tour suivant, il fait {less:%} de dégâts en moins.")
class _(Power):
    less = 0.50
    dazed, until = None, 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and self.once():
            self.dazed, self.until = enemy, self.fight.number + 1
            self.say(f"{enemy.name} est sonné.", enemy)

    def taken_cut(self, enemy, f, sweep):
        return self.less if enemy is self.dazed and self.fight.number == self.until else 0


@of("Argus", "Cent yeux", "+{crit:p} points de Critique pour toute l'équipe pendant {rounds} tours.")
class _(Power):
    crit, rounds = 0.20, 3

    def crit_pts(self, f, enemy):
        return self.crit if self.fight.number <= self.rounds else 0


@of("Hornette", "Dard", "+{crit:p} points de Critique ; ses critiques empoisonnent : {dose:%} de son Attaque par tour, jusqu'à {cap} fois.")
class _(Power):
    crit, dose, cap = 0.12, 0.20, 5

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and crit and enemy.alive:
            self.poison(enemy, self.dose, self.cap)
            self.say(f"{enemy.name} est empoisonné.", enemy)


@of("Razortail", "Piqué", "Plonge derrière la première ligne : vise l'ennemi le plus faible de l'arrière, et fait +{dmg:%} de dégâts.")
class _(Power):
    dmg = 0.45

    def pick_target(self, f):
        return min(self.fight.behind(), key=lambda e: e.hp, default=None) if f is self.owner else None

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner else 0


@of("Ringhorn", "Barrissement", "Tant qu'il est debout, +{speed:%} de Vitesse pour l'arrière.")
class _(Power):
    speed = 0.14

    def speed_pct(self, f):
        return self.speed if f.row == 2 else 0


@of("Cairnbear", "Cristallisation", "Chaque coup reçu lui donne +{step:%} de Défense (max. +{most:%}).")
class _(Power):
    step, most = 0.60, 3.0

    def struck(self, enemy, f, damage):
        self.count += f is self.owner

    def defense_pct(self, f):
        return min(self.most, self.step * self.count) if f is self.owner else 0


@of("Fetero", "Regard pétrifiant", "Un ennemi qui l'attaque a {chance:%} de chances d'être étourdi.")
class _(Power):
    chance = 0.60

    def struck(self, enemy, f, damage):
        if f is self.owner and enemy.alive and self.fight.rng.random() < self.chance:
            self.stun(enemy, "est pétrifié")


@of("Chimera", "Trois natures", "Alterne à chaque attaque : griffes (+{claws:%} de dégâts), souffle (tous les ennemis à {breath:%}), venin ({dose:%} de son Attaque par tour).")
class _(Power):
    claws, breath, dose = 0.7, 0.7, 0.25

    def damage_pct(self, f, enemy):
        return self.claws if f is self.owner and self.count % 3 == 0 else 0

    def followup(self, f, enemy):
        if f is not self.owner:
            return
        self.count += 1
        if self.count % 3 == 2:
            self.strike_all(self.breath, "souffle sur")
        elif self.count % 3 == 0 and enemy.alive:
            self.poison(enemy, self.dose, 3)
            self.say(f"{enemy.name} est empoisonné.", enemy)


@of("Scarbear", "Vieilles cicatrices", "+{atk:%} d'Attaque pour chaque 1 % de PV perdu.")
class _(Power):
    atk = 0.022

    def attack_pct(self, f):
        return self.atk * 100 * (1 - f.hp / f.max_hp) if f is self.owner else 0


@of("Behemoth", "Séisme", "Quand un ennemi balaie, la terre tremble : l'équipe subit {less:%} de dégâts en moins et chaque ennemi est frappé à {mult:%}.")
class _(Power):
    less, mult = 0.50, 1.0

    def sweep(self, enemy):
        self.say("la terre tremble !")
        self.strike_all(self.mult, "écrase")
        return False

    def taken_cut(self, enemy, f, sweep):
        return self.less if sweep else 0


# ---------------------------------------------------------------- Mer sans Fond


@of("Inkfin", "Jet d'encre", "La première attaque ennemie du combat fait {less:%} de dégâts en moins.")
class _(Power):
    less = 0.50

    def taken_cut(self, enemy, f, sweep):
        if sweep or not self.once():
            return 0
        self.say(f"{enemy.name} est aveuglé.", enemy)
        return self.less


@of("Curlfin", "Petit courant", "L'allié le plus lent gagne +{speed:%} de Vitesse.")
class _(Power):
    speed, dmg = 0.25, 0
    learned, more = {"dmg": (0.08, 0.15)}, "Il fait aussi +{dmg:%} de dégâts."

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.slowest else 0

    def start(self):
        self.slowest = min(self.fight.standing(), key=lambda f: f.speed)

    def speed_pct(self, f):
        return self.speed if f is self.slowest else 0


@of("Pinchling", "Pince tenace", "Tient l'ennemi qu'il touche : le prochain allié qui attaque le vise et lui fait +{dmg:%} de dégâts.")
class _(Power):
    dmg = 0.22
    pinched = None

    def pick_target(self, f):
        return self.pinched if f is not self.owner and self.fight.within_reach(self.pinched) else None

    def damage_pct(self, f, enemy):
        return self.dmg if enemy is self.pinched and f is not self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.pinched = enemy
        elif enemy is self.pinched:
            self.pinched = None


@of("Gulpwing", "Bec plein", "En cas de victoire, le butin contient {berries:%} de runes en plus.")
class _(Power):
    posthumous = True
    berries = 0.10

    def finish(self, won):
        if won:
            self.fight.result.berries += self.berries


@of("Bubbly", "Bulle", "Une bulle absorbe jusqu'à {amount:%} de ses PV, et se reforme tous les {every} tours.")
class _(Power):
    amount, every = 0.08, 3

    def round_start(self):
        if self.fight.number % self.every == 1:
            self.owner.shield = max(self.owner.shield, round(self.owner.max_hp * self.amount))


@of("Piranos", "Frénésie", "+{dmg:%} de dégâts contre un ennemi sous {below:%} de PV.")
class _(Power):
    dmg, below = 0.45, 0.5

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and enemy.hp < enemy.max_hp * self.below else 0


@of("Lickitoad", "Langue collante", "L'ennemi qu'il touche l'attaque, lui, au tour suivant, et lui fait {less:%} de dégâts en moins.")
class _(Power):
    less = 0.30
    held = None

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.held = enemy

    def lure(self, enemy):
        return self.owner if enemy is self.held else None

    def taken_cut(self, enemy, f, sweep):
        return self.less if f is self.owner and enemy is self.held else 0


@of("Tortoad", "Contre-prise", "À l'avant, contre-attaque à {mult:%} quand il est touché, une fois par tour.")
class _(Power):
    mult = 0.6
    last = 0

    def struck(self, enemy, f, damage):
        if f is self.owner and f.alive and f.row == 1 and self.last != self.fight.number:
            self.last = self.fight.number
            self.strike(enemy, self.mult, "contre-attaque")


@of("Stingveil", "Filaments", "Empoisonne tout ennemi qui le touche : {dose:%} de son Attaque par tour, jusqu'à {cap} fois.")
class _(Power):
    dose, cap = 0.12, 3

    def struck(self, enemy, f, damage):
        if f is self.owner and enemy.alive:
            self.poison(enemy, self.dose, self.cap)


@of("Spheria", "Arc électrique", "Chaque attaque rebondit sur un autre ennemi à {second:%}, ou sur le même à {alone:%} s'il est seul.")
class _(Power):
    second, alone = 0.6, 0.35

    def followup(self, f, enemy):
        if f is self.owner:
            others = self.others(enemy)
            self.strike(self.fight.rng.choice(others) if others else enemy, self.second if others else self.alone, "électrise")


@of("Hydra", "Trois têtes", "Attaque trois fois de suite : un coup normal, puis deux à {mult:%}.")
class _(Power):
    mult = 0.22

    def followup(self, f, enemy):
        if f is self.owner:
            for _ in range(2):
                self.strike(self.fight.again(enemy), self.mult, "mord")


@of("Razormaw", "Odeur du sang", "+{atk:%} d'Attaque pour chaque ennemi KO ou sous la moitié de ses PV.")
class _(Power):
    atk = 0.35

    def attack_pct(self, f):
        if f is not self.owner:
            return 0
        return self.atk * sum(2 * e.hp < e.max_hp for e in self.fight.enemies if not e.absent)


@of("Electroctopus", "Huit bras", "Chaque attaque touche aussi tous les autres ennemis à {others_:%}, ou encore le même à {alone:%} s'il est seul.")
class _(Power):
    others_, alone = 0.65, 0.6

    def followup(self, f, enemy):
        if f is not self.owner:
            return
        others = self.others(enemy)
        for other in others:
            self.strike(other, self.others_, "fouette")
        if not others:
            self.strike(enemy, self.alone, "fouette")


@of("Lanternmaw", "Leurre", "Attire la moitié des attaques ennemies ; son Esquive est multipliée par {times:n}.")
class _(Power):
    times, less = 3, 0
    learned, more = {"less": (0.10, 0.20)}, "Subit {less:%} de dégâts en moins."

    def taken_cut(self, enemy, f, sweep):
        return self.less if f is self.owner else 0

    def lure(self, enemy):
        return self.owner if self.fight.rng.random() < 0.5 else None

    def dodge_pts(self, f):
        return f.dodge * (self.times - 1) if f is self.owner else 0


@of("Abismos", "Lame des abysses", "Ses coups ignorent {share:%} de la Défense.")
class _(Power):
    share, dmg = 1.0, 0
    fixed = ("share",)
    learned, more = {"dmg": (0.15, 0.30)}, "+{dmg:%} de dégâts."

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner else 0

    def pierce(self, f, enemy):
        return self.share if f is self.owner else 0


@of("Dragon Lamprey", "Siphon", "Se soigne de {steal:%} des dégâts qu'il inflige ; le surplus soigne l'allié le plus blessé.")
class _(Power):
    steal = 2.5

    def landed(self, f, enemy, damage, crit, free):
        if f is not self.owner or not f.alive:
            return
        amount = damage * self.steal
        left = amount - self.fight.mend(self, f, amount)
        hurt = [g for g in self.fight.standing() if g.hp < g.max_hp]
        if left >= 1 and hurt:
            self.fight.mend(self, min(hurt, key=lambda g: g.hp / g.max_hp), left)


@of("Urmica", "Raz-de-marée", "Au {at}e tour, une vague emporte {share:%} des PV max de chaque ennemi ({boss_share:%} pour un boss).")
class _(Power):
    at, share, boss_share = 4, 0.22, 0.13

    def round_start(self):
        if self.fight.number >= self.at and self.once():
            for enemy in self.fight.foes():
                self.direct(enemy, enemy.max_hp * (self.boss_share if enemy.boss else self.share),
                            f"la vague emporte {enemy.name}")


# ---------------------------------------------------------------- Dunes des Rois


@of("Flinthare", "Étincelles", "+{crit:p} points de Critique ; ses critiques brûlent l'ennemi : {dose:%} de son Attaque par tour, {rounds} tours.")
class _(Power):
    crit, dose, rounds = 0.08, 0.40, 2

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and crit and enemy.alive:
            self.burn(enemy, self.dose, self.rounds)
            self.say(f"{enemy.name} prend feu.", enemy)


@of("Sandcrown", "Enfoui", "Intouchable pendant le 1er tour, mais n'attaque qu'ensuite.")
class _(Power):
    atk = 0
    learned, more = {"atk": (0.08, 0.15)}, "+{atk:%} d'Attaque."

    def attack_pct(self, f):
        return self.atk if f is self.owner else 0

    def round_start(self):
        if self.fight.number == 1:
            self.owner.immune_until = max(self.owner.immune_until, 1)
            self.owner.frozen = True
            self.say(f"{self.owner.name} reste sous le sable.")


@of("Prickler", "Réserve d'eau", "La première fois qu'il passe sous la moitié de ses PV, se soigne de {heal:%}.")
class _(Power):
    heal = 0.20

    def struck(self, enemy, f, damage):
        if f is self.owner and f.alive and 2 * f.hp < f.max_hp and self.once():
            self.mend(f, self.heal)


@of("Slateback", "Peau d'ardoise", "Ne perd jamais plus de {cap:%} de ses PV en un seul coup.")
class _(Power):
    cap = 0.25
    learned = {"cap": (0.23, 0.21)}

    def guard(self, enemy, f, damage, sweep):
        return min(damage, max(1, round(f.max_hp * self.cap))) if f is self.owner else damage


@of("Zappy", "Électricité statique", "Une attaque sur {every} lance une étincelle gratuite à {mult:%}.")
class _(Power):
    every, mult = 3, 0.6

    def followup(self, f, enemy):
        if f is self.owner:
            self.count += 1
            if self.count % self.every == 0:
                self.strike(self.fight.again(enemy), self.mult, "électrise")


@of("Quillback", "Volée d'épines", "Quand il est touché, chaque ennemi perd {share:%} de son Attaque en PV.")
class _(Power):
    share = 0.15

    def struck(self, enemy, f, damage):
        if f is self.owner:
            for e in self.fight.foes():
                self.direct(e, self.fight.attack_of(f) * self.share, f"{e.name} se pique")


@of("Sandmaw", "Piège de sable", "L'ennemi qu'il touche ne peut plus esquiver et subit {dmg:%} de dégâts en plus.")
class _(Power):
    dmg = 0.05

    def start(self):
        self.trapped = set()

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.trapped.add(id(enemy))

    def sure_hit(self, f, enemy):
        return id(enemy) in self.trapped

    def damage_pct(self, f, enemy):
        return self.dmg if id(enemy) in self.trapped else 0


@of("Dunestrider", "Mirage", "Tant qu'il est debout, les ennemis balaient tous les 4 tours au lieu de 3.")
class _(Power):
    less = 0
    learned, more = {"less": (0.10, 0.20)}, "Leurs balayages font {less:%} de dégâts en moins."

    def sweep_delay(self):
        return 1

    def taken_cut(self, enemy, f, sweep):
        return self.less if sweep else 0


@of("Sickle Mantis", "Exécution", "Achève les ennemis sous {below:%} de PV ; contre un boss, +{dmg:%} de dégâts à la place.")
class _(Power):
    below, dmg = 0.08, 0.35

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and enemy.boss else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and not enemy.boss and enemy.hp < enemy.max_hp * self.below:
            self.direct(enemy, enemy.hp, f"{enemy.name} est achevé")


@of("Khepri", "Boule solaire", "Stocke {share:%} des PV perdus par l'équipe ; tous les {every} tours, la boule roule sur la première ligne ennemie, qui se les partage.")
class _(Power):
    share, every = 0.03, 3

    def struck(self, enemy, f, damage):
        self.count += damage * self.share

    def round_end(self):
        line = self.fight.first_line()
        if self.fight.number % self.every == 0 and self.count >= 1 and line:
            for enemy in line:
                self.direct(enemy, self.count / len(line), f"la boule roule sur {enemy.name}")
            self.count = 0


@of("Uraeus", "Crachat royal", "Chaque coup retire {step:%} d'Attaque à l'ennemi (max. -{most:%}).")
class _(Power):
    step, most = 0.06, 0.24

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.cut(enemy, self.step, self.most)


@of("Petsuchos", "Crocodile sacré", "Chaque allié KO lui donne +{atk:%} d'Attaque et le soigne de {heal:%}.")
class _(Power):
    atk, heal = 0.20, 0.15

    def ally_fell(self, f):
        if f is not self.owner:
            self.count += 1
            self.say(f"{self.owner.name} venge {f.name}.")
            self.mend(self.owner, self.heal)

    def attack_pct(self, f):
        return self.atk * self.count if f is self.owner else 0


@of("Manticore", "Dard de minuit", "Ses coups empoisonnent ({dose:%} de son Attaque par tour), et ce poison augmente d'autant à chaque tour.")
class _(Power):
    dose = 0.10

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and id(self) not in enemy.venom:
            self.poison(enemy, self.dose, 1, 1)
            self.say(f"{enemy.name} est empoisonné.", enemy)


@of("Sunjackal", "Course du soleil", "+{speed:%} de Vitesse à chaque tour.")
class _(Power):
    speed = 0.15

    def speed_pct(self, f):
        return self.speed * self.fight.number if f is self.owner else 0


@of("Hieracosphinx", "Énigme", "Tant qu'il est debout, l'ennemi le plus fort fait {less:%} de dégâts en moins.")
class _(Power):
    less = 0.25

    def taken_cut(self, enemy, f, sweep):
        return self.less if enemy is self.fight.strongest() else 0


@of("Death Worm", "Engloutir", "Une fois par combat, avale un ennemi ordinaire tombé sous {below:%} de PV ; contre un boss, frappe à {mult:%}.")
class _(Power):
    below, mult = 0.40, 6.0

    def followup(self, f, enemy):
        if f is not self.owner or not enemy.alive or self.used:
            return
        if enemy.boss:
            self.once()
            self.strike(enemy, self.mult, "engloutit à moitié")
        elif enemy.hp < enemy.max_hp * self.below:
            self.once()
            self.direct(enemy, enemy.hp, f"{enemy.name} est avalé")


@of("Zeograth", "Superprédateur", "+{dmg:%} de dégâts ; prend la capacité de l'ennemi ordinaire le plus fort, puis de chaque ennemi ordinaire qui tombe.")
class _(Power):
    dmg = 0.50

    def start(self):
        self.taken = set()
        first = max((e for e in self.fight.foes() if not e.boss), key=lambda e: e.attack * e.damage_mult, default=None)
        if first:
            self._take(first)

    def _take(self, enemy):
        name = enemy.ability
        cls = POWERS.get(name)
        # "prepare" adds fighters, which only works before the fight.
        if enemy.boss or cls is None or cls.boss or "prepare" in cls.hooked or cls is type(self) or name in self.taken:
            return
        self.taken.add(name)
        self.say(f"{self.owner.name} s'empare de « {cls.label} ».")
        self.fight.grant(self.owner, name)

    def foe_fell(self, enemy, killer):
        self._take(enemy)

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner else 0


# ---------------------------------------------------------------- Toundra de Verre


@of("Snobros", "Tous pour un", "Attaque en trois fois : un coup normal, puis deux à {mult:%} qui peuvent aussi être critiques.")
class _(Power):
    mult = 0.10

    def followup(self, f, enemy):
        if f is self.owner:
            for _ in range(2):
                self.strike(self.fight.again(enemy), self.mult, "cogne")


@of("Frostling", "Souffle froid", "Tant qu'il est debout, la première ligne ennemie perd {less:%} d'Attaque.")
class _(Power):
    less = 0.04

    def enemy_cut(self, enemy):
        return self.less if any(enemy is e for e in self.fight.first_line()) else 0


@of("Scarfwaddle", "Glissade", "Évite toujours le premier balayage.")
class _(Power):
    less = 0
    learned, more = {"less": (0.30, 0.60)}, "Les suivants lui font {less:%} de dégâts en moins."

    def taken_cut(self, enemy, f, sweep):
        return self.less if sweep and f is self.owner else 0

    def foil(self, enemy, f, sweep):
        return f"{f.name} glisse sous le coup" if sweep and f is self.owner and self.once() else None


@of("Chillwing", "Écho", "+{dodge:pts} points d'Esquive pour toute la ligne arrière.")
class _(Power):
    dodge = 130

    def dodge_pts(self, f):
        return self.dodge if f.row == 2 else 0


@of("Frosty", "Givre", "L'ennemi qui le touche perd {step:%} d'Attaque (max. -{most:%}).")
class _(Power):
    step, most = 0.03, 0.15

    def struck(self, enemy, f, damage):
        if f is self.owner:
            self.cut(enemy, self.step, self.most)


@of("Snugbear", "Fourrure chaude", "Au début du combat, donne à l'allié qui a le moins de PV un bouclier de {amount:%} de ses PV max.")
class _(Power):
    amount = 0.40

    def start(self):
        weakest = min(self.fight.standing(), key=lambda f: f.hp)
        self.shield(weakest, self.amount)
        self.say(f"{weakest.name} est bien au chaud.", weakest)


@of("Glacewing", "Aiguilles de glace", "À l'arrière, +{dmg:%} de dégâts tant que l'avant tient.")
class _(Power):
    dmg = 0.30

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and f.row == 2 and self.fight.front_stands() else 0


@of("Sir Thaw", "Fonte", "+{first:%} d'Attaque, de Défense et de Vitesse au 1er tour, puis {step:%} de moins à chaque tour.")
class _(Power):
    first, step = 0.20, 0.04

    def attack_pct(self, f):
        return max(0, self.first - self.step * max(0, self.fight.number - 1)) if f is self.owner else 0

    defense_pct = speed_pct = attack_pct


@of("Winterfang", "Chasse blanche", "Suit la meute : vise l'ennemi qu'un allié vient de frapper ce tour-ci, avec +{crit:p} points de Critique.")
class _(Power):
    crit = 0.40
    prey = None

    def landed(self, f, enemy, damage, crit, free):
        self.prey = enemy

    def pick_target(self, f):
        fresh = id(self.prey) in self.fight.hit_this_round
        return self.prey if f is self.owner and fresh and self.fight.within_reach(self.prey) else None

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner and id(enemy) in self.fight.hit_this_round else 0


@of("Glacierback", "Mur de glace", "Encaisse seul le premier balayage, à la place de l'équipe, mais à pleine puissance.")
class _(Power):
    mult = 0
    learned, more = {"mult": (1.0, 2.0)}, "Riposte alors à {mult:%}."

    def sweep(self, enemy):
        if not self.once():
            return False
        self.say(f"{self.owner.name} se dresse devant l'équipe.")
        self.fight.hit(enemy, self.owner, verb="touche", sweep=True)
        if self.mult and self.owner.alive:
            self.strike(enemy, self.mult, "riposte sur")
        return True


@of("Rimetalon", "Double faux", "Frappe deux fois ; le 2e coup, à {mult:%}, ignore la Défense.")
class _(Power):
    mult = 0.15

    def followup(self, f, enemy):
        if f is self.owner:
            self.strike(self.fight.again(enemy), self.mult, "tranche", pierce=1.0)


@of("Rimehorn", "Charge gelée", "+{crit:p} points de Critique ; ses critiques étourdissent.")
class _(Power):
    crit = 0.22

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and crit and enemy.alive:
            self.stun(enemy, "est gelé")


@of("Frostmane", "Rugissement polaire", "Tous les ennemis perdent {less:%} d'Attaque pendant 2 tours sur 4, dès le premier.")
class _(Power):
    less = 0.17

    def enemy_cut(self, enemy):
        return self.less if (self.fight.number - 1) % 4 < 2 else 0


@of("Yeti", "Avalanche", "S'acharne sur sa cible jusqu'à ce qu'elle tombe : +{step:%} de dégâts à chaque coup d'affilée (max. +{most:%}).")
class _(Power):
    step, most = 0.60, 1.8
    aimed = None

    def pick_target(self, f):
        return self.aimed if f is self.owner and self.fight.within_reach(self.aimed) else None

    def damage_pct(self, f, enemy):
        return min(self.most, self.step * self.count) if f is self.owner and enemy is self.aimed else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.count = self.count + 1 if enemy is self.aimed else 1
            self.aimed = enemy


@of("Amarok", "Éclat pur", "Intouchable un tour sur trois, dès le premier ; ces tours-là, +{atk:%} d'Attaque.")
class _(Power):
    atk, low = 0.80, 0
    learned, more = {"low": (0.15, 0.30)}, "Les autres tours, +{low:%}."

    def round_start(self):
        if self.fight.number % 3 == 1:
            self.owner.immune_until = max(self.owner.immune_until, self.fight.number)

    def attack_pct(self, f):
        return (self.atk if self.fight.number % 3 == 1 else self.low) if f is self.owner else 0


@of("Helida", "Dernier hiver", "Tant qu'elle est debout, tous les ennemis perdent {less:%} d'Attaque ; quand elle tombe, ils sont gelés pendant un tour.")
class _(Power):
    posthumous = True
    less = 0.10
    learned = {"less": (0.15, 0.20)}

    def enemy_cut(self, enemy):
        return self.less if self.owner.alive else 0

    def ally_fell(self, f):
        if f is self.owner:
            for enemy in self.fight.foes():
                self.stun(enemy, "est gelé")


@of("Alicorn", "Miracle", "Une fois par combat, quand un 2e allié tombe ou quand elle tombe, relève tous les KO à {share:%} de PV.")
class _(Power):
    posthumous = True
    share = 0.30
    learned = {"share": (0.45, 0.60)}

    def revive(self, f):
        fallen = [g for g in self.fight.team if not g.alive and not g.summoned]
        if self.used or not (f is self.owner or self.owner.alive and len(fallen) >= 2):
            return False
        self.once()
        self.say("un miracle se produit !")
        for g in fallen:
            self.fight.raise_up(self, g, self.share)
        return True


# ---------------------------------------------------------------- Forge du Volcan


@of("Volkid", "Petite éruption", "Explose quand il tombe : chaque ennemi de la première ligne perd {mult:%} de son Attaque en PV.")
class _(Power):
    posthumous = True
    mult = 1.3

    def ally_fell(self, f):
        if f is self.owner:
            for enemy in self.fight.first_line():
                self.direct(enemy, self.fight.attack_of(f) * self.mult, f"{f.name} explose sur {enemy.name}")


@of("Pumiwool", "Toison de pierre", "Le premier coup reçu est réduit de {less:%}.")
class _(Power):
    less = 0.70

    def taken_cut(self, enemy, f, sweep):
        return self.less if f is self.owner and not self.used else 0

    def struck(self, enemy, f, damage):
        if f is self.owner:
            self.once()


@of("Cinderbat", "Morsure chaude", "Se soigne de {steal:%} des dégâts qu'il inflige.")
class _(Power):
    steal = 0.5

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and f.alive:
            self.fight.mend(self, f, damage * self.steal)


@of("Magmatoad", "Gobe-braises", "Se soigne de {each:%} de ses PV à chaque tour, et de {fall:%} quand un ennemi tombe.")
class _(Power):
    each, fall = 0.015, 0.06

    def round_end(self):
        self.mend(self.owner, self.each)

    def foe_fell(self, enemy, killer):
        self.mend(self.owner, self.fall)


@of("Scorchy", "Flammèche", "Ses coups brûlent l'ennemi : {dose:%} de son Attaque par tour, {rounds} tours.")
class _(Power):
    dose, rounds = 0.08, 2

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive:
            self.burn(enemy, self.dose, self.rounds)


@of("Ashvulture", "Charognard", "+{dmg:%} de dégâts contre un ennemi sous {below:%} de PV ; quand un ennemi tombe, en attaque aussitôt un autre.")
class _(Power):
    dmg, below = 0.40, 0.4

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and enemy.hp < enemy.max_hp * self.below else 0

    def foe_fell(self, enemy, killer):
        self.strike(self.fight.target(), 1, "fond sur")


@of("Lavashell", "Rempart de lave", "À l'avant, +{armor:%} de Défense pour toute l'équipe.")
class _(Power):
    armor = 0.10

    def defense_pct(self, f):
        return self.armor if self.owner.row == 1 else 0


@of("Pyrape", "Lancer de braises", "Au début du combat, brûle chaque ennemi : {dose:%} de son Attaque par tour, {rounds} tours.")
class _(Power):
    dose, rounds = 0.20, 3

    def start(self):
        for enemy in self.fight.foes():
            self.burn(enemy, self.dose, self.rounds)
        self.say("les braises pleuvent !")


@of("Magmahorn", "Rage rouge", "Chaque coup reçu lui donne +{step:%} d'Attaque (max. +{most:%}).")
class _(Power):
    step, most = 0.15, 0.75

    def struck(self, enemy, f, damage):
        self.count += f is self.owner

    def attack_pct(self, f):
        return min(self.most, self.step * self.count) if f is self.owner else 0


@of("Pyrachnid", "Toile ardente", "Une attaque sur deux brûle l'ennemi ({dose:%} de son Attaque, {rounds} tours) ; les ennemis qui brûlent subissent {dmg:%} de dégâts en plus.")
class _(Power):
    dose, rounds, dmg = 0.10, 2, 0.08

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and not free:
            self.count += 1
            if self.count % 2 and enemy.alive:
                self.burn(enemy, self.dose, self.rounds)

    def damage_pct(self, f, enemy):
        return self.dmg if self.fight.burning(enemy) else 0


@of("Sabreflare", "Crocs chauffés", "+{crit:p} points de Critique, et ses critiques font {times:x} au lieu de ×1,5.")
class _(Power):
    crit, times = 0.15, 2.4

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner else 0

    def crit_mult(self, f):
        return self.times if f is self.owner else 0


@of("Rocktail", "Démolition", "Chaque coup casse {step:%} de la Défense de l'ennemi (max. -{most:%}).")
class _(Power):
    step, most = 0.08, 0.40

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            enemy.breaks[id(self)] = min(self.most, enemy.breaks.get(id(self), 0) + self.step)


@of("Hellmane", "Crinière d'enfer", "+{atk:%} d'Attaque à chaque tour, mais perd {cost:%} de ses PV à la fin de chacun.")
class _(Power):
    atk, cost = 0.14, 0.03

    def attack_pct(self, f):
        return self.atk * self.fight.number if f is self.owner else 0

    def round_end(self):
        me, before = self.owner, self.owner.hp
        me.hp = max(1, me.hp - round(me.max_hp * self.cost))
        if me.hp < before:
            self.say(f"{me.name} se consume : -{before - me.hp}", me)


@of("Basaltor", "Noyau instable", "Touché par un balayage, il riposte sur tous les ennemis à {mult:%}.")
class _(Power):
    mult = 1.5

    def swept(self, enemy):
        self.say(f"le noyau de {self.owner.name} éclate !")
        self.strike_all(self.mult, "brûle")


@of("Inferni", "Meute infernale", "+{crit:p} points de Critique ; chaque critique lui donne une attaque de plus ({most} par tour au maximum).")
class _(Power):
    crit, most = 0.25, 2

    def round_start(self):
        self.count = 0

    def crit_pts(self, f, enemy):
        return self.crit if f is self.owner else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and crit and not free and self.count < self.most:
            self.count += 1
            f.gauge += 1
            self.fight.credit(self, "attaques gagnées", 1)


@of("Scarlet Wyrm", "Souffle écarlate", "Un tour sur deux, crache du feu sur tous les ennemis à {mult:%} et les brûle ({dose:%} de son Attaque, {rounds} tours).")
class _(Power):
    mult, dose, rounds = 0.85, 0.15, 2

    def round_start(self):
        if self.fight.number % 2 == 0:
            self.strike_all(self.mult, "crache du feu sur")
            for enemy in self.fight.foes():
                self.burn(enemy, self.dose, self.rounds)


@of("Garunix", "Renaissance", "Renaît une fois avec tous ses PV, et brûle alors tous les ennemis ({dose:%} de son Attaque, {rounds} tours).")
class _(Power):
    posthumous = True
    dose, rounds = 0.40, 3
    learned = {"dose": (0.70, 1.00)}

    def revive(self, f):
        if f is not self.owner or not self.once():
            return False
        self.fight.raise_up(self, f, 1)
        for enemy in self.fight.foes():
            self.burn(enemy, self.dose, self.rounds)
        return True


# ---------------------------------------------------------------- L'Abîme


@of("Bonehusk", "Déjà mort", "Une fois KO, attaque encore une dernière fois, à {mult:%}.")
class _(Power):
    posthumous = True
    mult = 1.8

    def ally_fell(self, f):
        if f is self.owner:
            self.strike(self.fight.target(), self.mult, "frappe d'outre-tombe")


@of("Ghostus", "Frayeur", "Chaque ennemi qui le touche perd {less:%} d'Attaque, une seule fois.")
class _(Power):
    less = 0.06

    def struck(self, enemy, f, damage):
        if f is self.owner:
            self.cut(enemy, self.less, self.less)


@of("Lick O'Wisp", "Coup de langue", "Chaque coup a {chance:%} de chances d'étourdir l'ennemi… de dégoût.")
class _(Power):
    chance = 0.10

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and self.fight.rng.random() < self.chance:
            self.stun(enemy, "est dégoûté")


@of("Hexcat", "Malchance", "L'ennemi touché a {chance:%} de chances de rater sa prochaine attaque.")
class _(Power):
    chance = 0.10

    def start(self):
        self.cursed = set()

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and self.fight.rng.random() < self.chance:
            self.cursed.add(id(enemy))

    def foil(self, enemy, f, sweep):
        if sweep or id(enemy) not in self.cursed:
            return None
        self.cursed.discard(id(enemy))
        self.fight.credit(self, "attaques ratées", 1)
        return "quelle malchance"


@of("Gloomy", "Ombre collante", "Chaque coup vole {step:%} d'Attaque à l'ennemi (max. {most:%}).")
class _(Power):
    step, most = 0.01, 0.08

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner:
            self.count += 1
            self.cut(enemy, self.step, self.most)

    def attack_pct(self, f):
        return min(self.most, self.step * self.count) if f is self.owner else 0


@of("Eyewing", "Œil grand ouvert", "Marque l'ennemi le plus faible au début du combat. Un ennemi marqué ne peut plus esquiver et subit {dmg:%} de dégâts en plus.")
class _(Power):
    dmg = 0.03
    learned = {"dmg": (0.05, 0.08)}

    def start(self):
        if not self.fight.has_mark() and (foes := self.fight.foes()):
            self.mark(min(foes, key=lambda e: e.hp))

    def sure_hit(self, f, enemy):
        return enemy is self.fight.marked

    def damage_pct(self, f, enemy):
        return self.dmg if enemy is self.fight.marked else 0


@of("Tenteye", "Tentacules curieux", "Son 1er coup empoisonne ({dose:%} de son Attaque par tour) ; attaque une 2e fois, à {mult:%}, une cible empoisonnée ou brûlée.")
class _(Power):
    dose, mult = 0.08, 0.20

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive and self.once():
            self.poison(enemy, self.dose)

    def followup(self, f, enemy):
        if f is self.owner and enemy.alive and (self.fight.poisoned(enemy) or self.fight.burning(enemy)):
            self.strike(enemy, self.mult, "tâte")


@of("Mimic", "Surprise !", "Ignoré par les ennemis pendant {rounds} tours, puis sa première morsure fait {times:x}.")
class _(Power):
    rounds, times = 2, 3

    def hides(self, f):
        return f is self.owner and self.fight.number <= self.rounds

    def damage_pct(self, f, enemy):
        return self.times - 1 if f is self.owner and not self.used and self.fight.number > self.rounds else 0

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and self.fight.number > self.rounds:
            self.once()


@of("Gigaraven", "Mauvais présage", "Un ennemi que l'équipe fait passer sous {below:%} de PV est marqué, et subit {dmg:%} de dégâts en plus.")
class _(Power):
    below, dmg = 0.4, 0.20

    def start(self):
        self.doomed = set()

    def landed(self, f, enemy, damage, crit, free):
        if enemy.alive and enemy.hp < enemy.max_hp * self.below and id(enemy) not in self.doomed:
            self.doomed.add(id(enemy))
            self.mark(enemy)

    def damage_pct(self, f, enemy):
        return self.dmg if enemy.hp < enemy.max_hp * self.below else 0


@of("Spectrula", "Fil spectral", "{share:%} des dégâts faits à un ennemi en blessent aussi un autre ; un ennemi seul subit {alone:%} de dégâts en plus.")
class _(Power):
    share, alone = 0.20, 0.10

    def damage_pct(self, f, enemy):
        return self.alone if len(self.fight.foes()) == 1 else 0

    def landed(self, f, enemy, damage, crit, free):
        others = self.others(enemy)
        if others and damage * self.share >= 1:
            other = self.fight.rng.choice(others)
            self.direct(other, damage * self.share, f"le fil blesse {other.name}")


@of("Atrox", "Statue", "Une fois, sous {below:%} de PV, se change en pierre : intouchable pendant {rounds} tours.")
class _(Power):
    below, rounds, heal = 0.4, 2, 0
    learned, more = {"heal": (0.20, 0.40)}, "Se soigne alors de {heal:%}."

    def struck(self, enemy, f, damage):
        if f is self.owner and f.alive and f.hp < f.max_hp * self.below and self.once():
            f.immune_until = max(f.immune_until, self.fight.number + self.rounds)
            self.say(f"{f.name} se change en pierre.", f)
            if self.heal:
                self.mend(f, self.heal)


@of("Carrionfang", "Faim sans fin", "Chaque KO, allié ou ennemi, le soigne de {heal:%} et lui donne +{atk:%} d'Attaque.")
class _(Power):
    heal, atk = 0.10, 0.12

    def _feast(self):
        self.count += 1
        self.mend(self.owner, self.heal)

    def foe_fell(self, enemy, killer):
        self._feast()

    def ally_fell(self, f):
        if f is not self.owner:
            self._feast()

    def attack_pct(self, f):
        return self.atk * self.count if f is self.owner else 0


@of("Velz", "Triple rayon", "Chaque attaque tire aussi deux rayons à {mult:%}, sur d'autres ennemis s'il y en a.")
class _(Power):
    mult = 0.35

    def followup(self, f, enemy):
        if f is self.owner:
            for i in range(2):
                others = self.others(enemy)
                self.strike(others[i % len(others)] if others else self.fight.again(enemy), self.mult, "irradie")


@of("Merem", "Regard du vide", "Pendant les {rounds} premiers tours, le boss perd sa capacité et l'ennemi le plus fort {less:%} de son Attaque.")
class _(Power):
    rounds, less = 3, 0.12

    def start(self):
        if self.fight.number <= self.rounds:
            self.fight.silence_until = max(self.fight.silence_until, self.rounds)

    def enemy_cut(self, enemy):
        return self.less if self.fight.number <= self.rounds and enemy is self.fight.strongest() else 0


@of("Drakenvamp", "Nuit de sang", "Toute l'équipe se soigne de {steal:%} des dégâts qu'elle inflige.")
class _(Power):
    steal = 1.0

    def landed(self, f, enemy, damage, crit, free):
        if f.alive:
            self.fight.mend(self, f, damage * self.steal, quiet=True)


@of("Ossuarion", "Armée des os", "Chaque allié KO se relève une fois en squelette, à {share:%} de ses PV, jusqu'à la fin du tour suivant.")
class _(Power):
    share, dmg = 0.17, 0
    learned, more = {"dmg": (0.40, 0.80)}, "Les squelettes font +{dmg:%} de dégâts."

    def start(self):
        self.risen = {}

    def damage_pct(self, f, enemy):
        return self.dmg if id(f) in self.risen else 0

    def revive(self, f):
        if f is self.owner or f.summoned or id(f) in self.risen:
            return False
        self.risen[id(f)] = (f, self.fight.number + 1)
        self.fight.raise_up(self, f, self.share, "se relève en squelette")
        return True

    def round_end(self):
        for f, until in list(self.risen.values()):
            if f.alive and self.fight.number == until:
                self.fight.crumble(f)

    def recharge(self):
        self.risen = {key: (f, until) for key, (f, until) in self.risen.items() if f.alive}


@of("Cerberus", "Gardien des enfers", "Tant qu'il est debout, chaque allié survit une fois à un coup fatal, avec 1 PV.")
class _(Power):
    learned, more = {"left": (0.20, 0.40)}, "Il récupère alors {left:%} de ses PV."

    def start(self):
        self.saved = set()

    def save(self, f):
        if f.summoned or id(f) in self.saved:
            return False
        self.saved.add(id(f))
        self.fight.credit(self, "KO évités", 1)
        return True

    def recharge(self):
        self.saved.clear()


# ---------------------------------------------------------------- the zodiac


class _Sign(Power):
    sign = True


@of("Aries", "Bélier de feu", "Attaque avant les ennemis, avec +{dmg:%} de dégâts ; quand sa cible tombe, il en charge une autre.")
class _(_Sign):
    dmg = 0.80

    def before_enemies(self):
        self.fight.act(self.owner)

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner else 0

    def foe_fell(self, enemy, killer):
        if killer is self.owner:
            self.strike(self.fight.target(), 1, "charge")


@of("Leo", "Roi des étoiles", "+{base:%} d'Attaque pour toute l'équipe, ou +{front:%} s'il est à l'avant.")
class _(_Sign):
    base, front = 0.28, 0.46

    def attack_pct(self, f):
        return self.front if self.owner.row == 1 else self.base


@of("Sagittarius", "Flèche céleste", "À l'arrière, ses coups ignorent la Défense et l'Esquive, et font +{dmg:%} de dégâts.")
class _(_Sign):
    dmg = 0.20

    def damage_pct(self, f, enemy):
        return self.dmg if f is self.owner and f.row == 2 else 0

    def pierce(self, f, enemy):
        return 1.0 if f is self.owner and f.row == 2 else 0

    def sure_hit(self, f, enemy):
        return f is self.owner and f.row == 2


@of("Taurus", "Force tranquille", "+{atk:%} d'Attaque ; gagne à chaque tour un bouclier de {amount:%} de ses PV et ne peut pas être gelé.")
class _(_Sign):
    atk = 0.35

    def attack_pct(self, f):
        return self.atk if f is self.owner else 0

    steady = True
    amount = 0.24

    def round_start(self):
        self.shield(self.owner, self.amount)


@of("Virgo", "Moisson", "À la fin de chaque tour, soigne toute l'équipe de {heal:%} de ses PV ; le surplus devient un bouclier.")
class _(_Sign):
    heal = 0.09

    def round_end(self):
        healed = 0
        for f in self.fight.standing():
            amount = round(f.max_hp * self.heal)
            got = self.fight.mend(self, f, amount, quiet=True)
            f.shield += amount - got
            healed += got
        self.say(f"l'équipe récupère {healed} PV.")


@of("Capricorn", "Ascension", "+{step:%} d'Attaque, de Défense et de Vitesse à chaque tour, sans limite.")
class _(_Sign):
    step = 0.15

    def attack_pct(self, f):
        return self.step * self.fight.number if f is self.owner else 0

    defense_pct = speed_pct = attack_pct


@of("Gemini", "Dédoublement", "Son jumeau combat à ses côtés, avec {share:%} de ses PV, de son Attaque et de sa Défense.")
class _(_Sign):
    share = 1.0

    def prepare(self):
        self.fight.twin(self.owner, self.share)


@of("Libra", "Équilibre", "À la fin de chaque tour, répartit les PV de l'équipe à parts égales et en rend {heal:%}.")
class _(_Sign):
    heal = 0.08

    def round_end(self):
        team = [f for f in self.fight.standing() if not f.summoned]
        share = sum(f.hp for f in team) / sum(f.max_hp for f in team)
        for f in team:
            f.hp = max(1, round(f.max_hp * share))
        self.mend_all(self.heal)


@of("Aquarius", "Source sans fond", "Tous les {every} tours, soigne l'équipe de {heal:%} et recharge ses capacités qui ne servent qu'une fois.")
class _(_Sign):
    every, heal = 3, 0.30

    def round_end(self):
        if self.fight.number % self.every == 0:
            self.mend_all(self.heal)
            self.fight.recharge()


@of("Cancer", "Carapace stellaire", "Aucun allié ne perd plus de {cap:%} de ses PV en un coup.")
class _(_Sign):
    cap = 0.30

    def guard(self, enemy, f, damage, sweep):
        most = max(1, round(f.max_hp * self.cap))
        if damage > most:
            self.fight.credit(self, "dégâts évités", damage - most)
        return min(damage, most)


@of("Scorpio", "Venin d'étoile", "Chaque coup empoisonne : {dose:%} de son Attaque par tour, cumulable sans limite.")
class _(_Sign):
    dose = 0.55

    def landed(self, f, enemy, damage, crit, free):
        if f is self.owner and enemy.alive:
            self.poison(enemy, self.dose, 999)


@of("Pisces", "Flux et reflux", "Tours impairs : +{atk:%} d'Attaque pour toute l'équipe. Tours pairs : la soigne de {heal:%}.")
class _(_Sign):
    atk, heal = 0.40, 0.10

    def attack_pct(self, f):
        return self.atk if self.fight.number % 2 else 0

    def round_end(self):
        if self.fight.number % 2 == 0:
            self.mend_all(self.heal)


@of("Ophiuchus", "Treizième signe", "Possède en même temps les capacités de tous les signes de ton équipe ; +{atk:%} d'Attaque par signe, lui compris.")
class _(Power):
    atk = 0.10

    def prepare(self):
        self.signs = [n for n in self.fight.abilities if POWERS[n].sign]
        for name in self.signs:
            self.fight.grant(self.owner, name, start=False)

    def attack_pct(self, f):
        return self.atk * (len(self.signs) + 1) if f is self.owner else 0


# ---------------------------------------------------------------- the bosses


class _Boss(Power):
    boss = True


@of("Jubokko", "Sève de sang", "Se soigne de {heal:%} de ses PV max à chaque coup réussi.")
class _(_Boss):
    heal = 0.03

    def struck(self, enemy, f, damage):
        me = self.owner
        if enemy is me and me.alive and (healed := self.fight.heal(me, me.max_hp * self.heal)):
            self.say(f"{me.name} récupère {healed} PV.", me)


@of("Daidarabotchi", "Pas de géant", "Ses balayages frappent à pleine puissance au lieu de la moitié.")
class _(_Boss):
    def sweep_share(self, enemy):
        return 1.0


@of("Leviathan", "Déluge", "À chaque attaque, une vague touche aussi une créature de l'arrière, à {mult:%}.")
class _(_Boss):
    mult = 0.6

    def enemy_extra(self, enemy, sweeps):
        back = [f for f in self.fight.standing() if f.row == 2]
        if enemy is self.owner and not sweeps and back and self.fight.front_stands():
            self.fight.hit(enemy, self.fight.rng.choice(back), mult=self.mult, verb="submerge")


@of("Tremorak", "Sous le sable", "S'enterre un tour sur trois : intouchable, il n'attaque pas, puis balaie {more:%} plus fort.")
class _(_Boss):
    more = 0.5

    def round_start(self):
        me = self.owner
        me.buried = self.fight.number % 3 == 2
        if me.buried:
            self.say(f"{me.name} disparaît sous le sable.")

    def sweep_share(self, enemy):
        return 0.5 * (1 + self.more)


@of("Ymir", "Blizzard", "Un tour sur trois, gèle une de tes créatures : elle n'attaque pas ce tour-là.")
class _(_Boss):
    def before_enemies(self):
        team = [f for f in self.fight.standing() if not f.summoned]
        if self.fight.number % 3 == 2 and team:
            victim = self.fight.rng.choice(team)
            if self.fight.freeze(victim):
                self.say(f"{victim.name} est gelé.", victim)
            else:
                self.say(f"{victim.name} résiste au froid.", victim)


@of("Moltenbrood", "Couvée", "Tous les 3 tours, appelle un petit qui se place à l'avant, devant elle ({hp:%} de ses PV, {dmg:%} de ses dégâts).")
class _(_Boss):
    hp, dmg = 0.12, 0.4

    def prepare(self):
        self.young = [self.fight.enemy_reserve(self.owner, f"Petit de {self.owner.name}", self.hp, self.dmg)
                      for _ in range(3)]

    def round_start(self):
        if self.fight.number % 3 == 0 and self.young:
            young = self.young.pop(0)
            self.fight.arrive(young)
            self.say(f"un petit de {self.owner.name} surgit !", young)


@of("Shaccad'Yoggoth", "Folie", "À chaque tour, {chance:%} de chances qu'une de tes créatures frappe un allié ({share:%} de ses PV) au lieu d'attaquer.")
class _(_Boss):
    chance, share = 0.6, 0.12

    def before_enemies(self):
        team = [f for f in self.fight.standing() if not f.summoned]
        if len(team) < 2 or self.fight.rng.random() >= self.chance:
            return
        mad, victim = self.fight.rng.sample(team, 2)
        if self.fight.freeze(mad):
            self.fight.friendly(self, mad, victim, victim.max_hp * self.share)
