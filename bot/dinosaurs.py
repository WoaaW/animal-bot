"""Dinosaurs: the tier above mythic, with bonuses of their own, and world 2's
zodiac, which has the same place there.

Nine dinosaurs in three groups of three, plus the Tyrannosaure, which only
enters a player's rolls once they own the other nine. Each group gives
bonuses by how many of its species the player owns (1, 2 or all 3). Like
collections, nothing is stored: bonuses follow the species currently owned,
so trading a dinosaur away hands its bonus over too.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Animal, Rescue

# Rarity key of the tier (see RARITY_ODDS in cogs/rolls.py).
DINO_TIER = "dinosaur"


@dataclass(frozen=True)
class DinoGroup:
    key: str
    label: str
    badge: str
    # Scientific names, as in animals.json.
    species: tuple[str, ...]
    # What owning 1, 2 and 3 of its species gives, as players read it.
    perks: tuple[str, str, str]

    def includes(self, animal) -> bool:
        return animal.scientific_name in self.species


# Bonuses. Théropodes: rolls.
THEROPOD_ROLLS = 5        # 1+: extra rolls per window, past the shop's cap
HUNT_WEIGHT = 10          # 2+: the hunted animal's weight within its tier (/hunt)
PACK_MIN_RARITY = "rare"  # 3: a full /rc 5 gets a free 6th animal, at least this rare
# Sauropodes: totems.
SAUROPOD_INCOME_PCT = 15  # 1+: added to the collection bonus
SAUROPOD_SLOTS = 1        # 2+: extra totem slots, past the shop's cap
HERD_PCT = 2              # 3: every non-totem copy earns this % of its totem income
# Cuirassés: their own perks, not shop upgrades.
# 1+: rescuing a species you already own pays this % of the player's hourly
# totem income (bonuses included), by the rarity of the animal rescued.
DUPLICATE_PCT = {"common": 5, "uncommon": 10, "rare": 15, "epic": 25, "legendary": 50, "mythic": 150, "dinosaur": 500}
FOSSIL_PRICE = 50_000     # 3: one fossil fragment in the shop, once a day
FOSSILS_PER_DINO = 10     # fragments that make a dinosaur of the chosen group

# Pity (for everyone, not a perk): the DINO_PITY-th regular roll in a row
# without a dinosaur, counted from luck 10 (when they're rollable), is one.
# Counted from the Roll log (rolls.py's dino_pity), from PITY_SINCE, the
# dinosaurs' release, so the rolls made since then count.
DINO_PITY = 5500
PITY_SINCE = datetime(2026, 11, 30)  # naive UTC, like Roll.rolled_at

DINO_GROUPS = (
    DinoGroup(
        "theropods", "Théropodes", "🦖",
        ("Velociraptor mongoliensis", "Spinosaurus aegyptiacus", "Allosaurus fragilis"),
        (
            f"+{THEROPOD_ROLLS} rolls par heure",
            f"`/hunt` : l'animal chassé sort ×{HUNT_WEIGHT} plus souvent dans sa rareté",
            "Chasse en meute : un `/rc 5` complet tire un 6ᵉ animal gratuit, rare ou mieux",
        ),
    ),
    DinoGroup(
        "sauropods", "Sauropodes", "🦕",
        ("Diplodocus hallorum", "Brachiosaurus altithorax", "Argentinosaurus huinculensis"),
        (
            f"+{SAUROPOD_INCOME_PCT} % de revenu des totems",
            f"+{SAUROPOD_SLOTS} place de totem",
            f"Le troupeau : chaque animal de ta réserve qui n'est pas totem rapporte {HERD_PCT} % de son revenu de totem",
        ),
    ),
    DinoGroup(
        "armored", "Cuirassés", "🛡️",
        ("Triceratops horridus", "Stegosaurus stenops", "Ankylosaurus magniventris"),
        (
            "Sauver un animal que tu as déjà rapporte une part de ton revenu de totem par heure, selon sa rareté "
            f"(de {DUPLICATE_PCT['common']} % pour un commun à {DUPLICATE_PCT['dinosaur']} % pour un dinosaure)",
            "`/refresh` : recharge tes rolls, tes claims et tes rolls spéciaux une fois par jour",
            f"Fouilles au `/shop` : {FOSSILS_PER_DINO} fragments de fossile font un dinosaure",
        ),
    ),
)
TREX = "Tyrannosaurus rex"
TREX_BADGE = "👑"


# World 2's own tier (bot/worlds.py): the zodiac, the same rarity, rollable and
# hatched the same way. Twelve signs in four groups of three, plus Ophiuchus,
# the thirteenth, which only enters a player's rolls once they own the twelve.
# The groups' perks aren't decided yet, so they give none. By name, as in
# data/bestiary.json.
ZODIAC_GROUPS = (
    DinoGroup("fire", "Signes de feu", "🔥", ("Aries", "Leo", "Sagittarius"), ()),
    DinoGroup("earth", "Signes de terre", "🪨", ("Taurus", "Virgo", "Capricorn"), ()),
    DinoGroup("air", "Signes d'air", "💨", ("Gemini", "Libra", "Aquarius"), ()),
    DinoGroup("water", "Signes d'eau", "💧", ("Cancer", "Scorpio", "Pisces"), ()),
)
OPHIUCHUS = "Ophiuchus"
SIGN_BADGES = {
    "Aries": "♈", "Taurus": "♉", "Gemini": "♊", "Cancer": "♋", "Leo": "♌", "Virgo": "♍", "Libra": "♎",
    "Scorpio": "♏", "Sagittarius": "♐", "Capricorn": "♑", "Aquarius": "♒", "Pisces": "♓", OPHIUCHUS: "⛎",
}
ZODIAC = tuple(s for g in ZODIAC_GROUPS for s in g.species)
# Each world's last one: only rollable with all the others, never hatched.
LAST_ONES = {1: TREX, 2: OPHIUCHUS}


@dataclass(frozen=True)
class TierWords:
    """What a world's players call its tier and the fragments that make one."""
    label: str      # the rarity's name
    emoji: str
    one: str
    without: str
    fragment: str
    fragments: str
    wake: str       # a verb: what FOSSILS_PER_DINO fragments let the player do
    dig: str        # the emoji of a fragment
    found: str      # a verb: how a fragment comes


WORDS = {
    1: TierWords("dinosaure", "🦴", "un dinosaure", "sans dinosaure", "fragment de fossile", "fragments de fossile",
                 "réveille", "⛏️", "déterrer"),
    2: TierWords("zodiaque", "🌌", "un signe du zodiaque", "sans signe du zodiaque", "fragment d'étoile",
                 "fragments d'étoile", "invoque", "💫", "trouver"),
}


def world_dinos(world: int) -> tuple[str, ...]:
    """A world's dinosaurs (or signs) that fragments can hatch: every one but
    its last (LAST_ONES)."""
    if world == 1:
        return tuple(s for g in DINO_GROUPS for s in g.species)
    return ZODIAC if world == 2 else ()


def group_of(animal) -> DinoGroup | None:
    return next((g for g in DINO_GROUPS if g.includes(animal)), None)


def is_trex(animal) -> bool:
    return animal.scientific_name == TREX


def badge_of(animal) -> str | None:
    if is_trex(animal):
        return TREX_BADGE
    if animal.scientific_name in SIGN_BADGES:
        return SIGN_BADGES[animal.scientific_name]
    group = group_of(animal)
    return group.badge if group else None


@dataclass(frozen=True)
class DinoBonus:
    """What a player's dinosaurs give them, from the species they own."""

    theropods: int = 0
    sauropods: int = 0
    armored: int = 0
    trex: bool = False
    zodiac: int = 0  # of the twelve signs (world 2), no perk yet

    def count(self, group: DinoGroup) -> int:
        return getattr(self, group.key)

    @property
    def all_nine(self) -> bool:
        return all(self.count(g) == len(g.species) for g in DINO_GROUPS)

    @property
    def all_signs(self) -> bool:
        return self.zodiac == len(ZODIAC)

    @property
    def extra_rolls(self) -> int:
        return THEROPOD_ROLLS if self.theropods >= 1 else 0

    @property
    def hunt(self) -> bool:
        return self.theropods >= 2

    @property
    def pack(self) -> bool:
        return self.theropods >= 3

    @property
    def income_pct(self) -> int:
        return SAUROPOD_INCOME_PCT if self.sauropods >= 1 else 0

    @property
    def extra_slots(self) -> int:
        return SAUROPOD_SLOTS if self.sauropods >= 2 else 0

    @property
    def herd_pct(self) -> int:
        return HERD_PCT if self.sauropods >= 3 else 0

    @property
    def duplicate_reward(self) -> bool:
        return self.armored >= 1

    @property
    def refresh(self) -> bool:
        return self.armored >= 2

    @property
    def fossils(self) -> bool:
        return self.armored >= 3


NO_DINOS = DinoBonus()


# A dinosaur received by trade gives its perks only this long after the trade,
# so players can't lend each other dinosaurs for a perk (the Cuirassés'
# fossils, say) and hand them back. Losing one by trade is immediate.
DINO_TRADE_DELAY = timedelta(hours=24)


def is_active(traded_at: datetime | None, at: datetime | None = None) -> bool:
    """Whether a copy traded at `traded_at` (naive UTC, None if never) gives
    its dinosaur perks at `at` (now by default)."""
    return traded_at is None or traded_at <= (at or datetime.utcnow()) - DINO_TRADE_DELAY


def dino_bonus(species) -> DinoBonus:
    """From a player's distinct species (anything with scientific_name)."""
    names = {a.scientific_name for a in species}
    counts = {g.key: sum(s in names for s in g.species) for g in DINO_GROUPS}
    return DinoBonus(**counts, trex=TREX in names, zodiac=sum(s in names for s in ZODIAC))


async def active_dinos(
    session: AsyncSession, guild_id: int, user_id: int, at: datetime | None = None
) -> list[Animal]:
    """The dinosaur species whose perks a player has at `at` (now by default):
    those they own a copy of that wasn't received by trade in the last
    DINO_TRADE_DELAY."""
    at = at or datetime.utcnow()
    return list(
        (
            await session.execute(
                select(Animal)
                .join(Rescue, Rescue.animal_id == Animal.id)
                .where(
                    Rescue.guild_id == guild_id, Rescue.user_id == user_id, Animal.rarity == DINO_TIER,
                    or_(Rescue.traded_at.is_(None), Rescue.traded_at <= at - DINO_TRADE_DELAY),
                )
                .distinct()
            )
        ).scalars()
    )


async def owned_dino_bonus(
    session: AsyncSession, guild_id: int, user_id: int, at: datetime | None = None
) -> DinoBonus:
    """dino_bonus with a light query: only the player's dinosaurs, and only
    those active at `at` (see active_dinos)."""
    return dino_bonus(await active_dinos(session, guild_id, user_id, at))


async def waking_dinos(session: AsyncSession, guild_id: int, user_id: int) -> dict[str, datetime]:
    """Dinosaur species a player owns only through a copy received by trade
    in the last DINO_TRADE_DELAY: scientific name → when its perks start."""
    now = datetime.utcnow()
    rows = (
        await session.execute(
            select(Animal.scientific_name, Rescue.traded_at)
            .join(Rescue, Rescue.animal_id == Animal.id)
            .where(Rescue.guild_id == guild_id, Rescue.user_id == user_id, Animal.rarity == DINO_TIER)
        )
    ).all()
    active = {name for name, traded_at in rows if is_active(traded_at, now)}
    waking: dict[str, datetime] = {}
    for name, traded_at in rows:
        if name not in active:
            ready = traded_at + DINO_TRADE_DELAY
            waking[name] = min(waking.get(name, ready), ready)
    return waking


def perk_changes(before, after) -> tuple[list[str], list[str]]:
    """The dinosaur perks gained and lost between two lists of a player's
    species (a trade), as lines like "🦕 **Sauropodes 2/3** : +1 place de totem"."""
    old, new = dino_bonus(before), dino_bonus(after)
    gained: list[str] = []
    lost: list[str] = []
    for group in DINO_GROUPS:
        size = len(group.species)
        for level in range(old.count(group) + 1, new.count(group) + 1):
            gained.append(f"{group.badge} **{group.label} {level}/{size}** : {group.perks[level - 1]}")
        for level in range(new.count(group) + 1, old.count(group) + 1):
            lost.append(f"{group.badge} **{group.label} {level}/{size}** : {group.perks[level - 1]}")
    if new.all_nine and not old.all_nine:
        gained.append(f"{TREX_BADGE} les neuf dinosaures réunis : le dixième peut apparaître dans ses rolls")
    if old.all_nine and not new.all_nine:
        lost.append(f"{TREX_BADGE} les neuf dinosaures réunis : le dixième ne peut plus apparaître dans ses rolls")
    badge = SIGN_BADGES[OPHIUCHUS]
    if new.all_signs and not old.all_signs:
        gained.append(f"{badge} les douze signes réunis : le treizième peut apparaître dans ses rolls")
    if old.all_signs and not new.all_signs:
        lost.append(f"{badge} les douze signes réunis : le treizième ne peut plus apparaître dans ses rolls")
    return gained, lost


def rollable(pool: list, bonus: DinoBonus) -> list:
    """The pool without the Tyrannosaure until the player owns the nine, nor
    Ophiuchus until they own the twelve signs."""
    locked = {name for name, open_ in ((TREX, bonus.all_nine), (OPHIUCHUS, bonus.all_signs)) if not open_}
    return [a for a in pool if a.scientific_name not in locked]
