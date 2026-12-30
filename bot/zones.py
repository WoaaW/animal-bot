"""The fights of world 2 (bot/bestiary.py): ZONES of FIGHTS_PER_ZONE fights
each, won one after the other. The first six of a zone are against animals players can
roll, alone or in groups; the last is its boss, an animal set apart
(`Animal.boss`, never rolled), alone or with others. The bosses that aren't
used here are kept for the group raids planned once the last zone is won.

A player's progress is one number, the last level won (PlayerState.zone_level,
1 to LAST_LEVEL): they can fight any level up to the next one, as often as
they like. Losing costs nothing. The first win of a level pays its berries
and an item (two, and twice the berries, for a boss); winning again pays
REPLAY_BERRIES_PCT of the berries and an item, REPLAY_WINS times a day.

`hp` and `damage` multiply the enemies' own numbers (combat.enemy_fighter).
They come from `python -m bot.zone_tuning`, to run again when the fight's
rules, the stats or the enemies change."""

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import case, or_, select, update

from .bestiary import WORLD, ZONES as ZONE_PLACES
from .combat import Fighter, FightResult, enemy_fighter, simulate, team_fighter
from .economy import SPECIAL_ROLL_TZ, add_points
from .items import ITEM_RARITIES, give_item
from .models import Animal, Item, PlayerState

FIGHTS_PER_ZONE = 7
REPLAY_WINS = 3  # rewarded wins on levels already won, per day (in Belgium)
REPLAY_BERRIES_PCT = 50
BOSS_ITEMS, BOSS_BERRIES = 2, 2  # a boss's first win: items, and times the berries
# A boss among others has more hit points and hits harder than they do.
BOSS_HP, BOSS_DAMAGE = 2.0, 1.3


@dataclass(frozen=True)
class Fight:
    # Scientific names, in the order the team attacks them; a boss fight's
    # boss is the zone's.
    enemies: tuple[str, ...]
    hp: float
    damage: float


@dataclass(frozen=True)
class Zone:
    name: str
    emoji: str
    boss: str  # scientific name
    berries: int  # a level's first win
    drops: dict[str, int]  # chance (%) of each item rarity, in rising order
    fights: tuple[Fight, ...]


def _habitat(key: str, boss: str, berries: int, drops: dict[str, int], fights: tuple[Fight, ...]) -> Zone:
    place = ZONE_PLACES[key]
    return Zone(place.label, place.emoji, boss, berries, drops, fights)


ZONES = (
    _habitat("foret", "Jubokko", 300, {"common": 75, "uncommon": 20, "rare": 5}, (
        Fight(("Noxluff",), 0.0539, 5.94),
        Fight(("Fangrot",), 0.185, 1.91),
        Fight(("Catermoth",), 0.111, 1.91),
        Fight(("Mobun", "Mobun"), 0.089, 1.52),
        Fight(("Duskhorn",), 0.0964, 3.41),
        Fight(("Bramblewisp", "Uzu"), 0.0987, 4.19),
        Fight(("Jubokko",), 0.154, 3.33),
    )),
    _habitat("montagne", "Daidarabotchi", 500, {"common": 35, "uncommon": 45, "rare": 15, "epic": 5}, (
        Fight(("Spiralback",), 0.231, 15.3),
        Fight(("Quickpaw", "Woolhorn"), 0.207, 8.04),
        Fight(("Greyfang",), 0.504, 3.58),
        Fight(("Grumblebeak", "Grumblebeak"), 0.173, 4.29),
        Fight(("Argus",), 0.728, 8.79),
        Fight(("Bristletusk", "Greathorn"), 0.169, 3.19),
        Fight(("Woolhorn", "Daidarabotchi", "Woolhorn"), 0.0967, 2.3),
    )),
    _habitat("mer", "Leviathan", 1000, {"common": 10, "uncommon": 35, "rare": 40, "epic": 13, "legendary": 2}, (
        Fight(("Pinchling", "Pinchling", "Pinchling"), 0.168, 16.7),
        Fight(("Tortoad",), 0.49, 21.9),
        Fight(("Stingveil", "Lickitoad"), 0.537, 8.76),
        Fight(("Hydra",), 0.367, 7.39),
        Fight(("Piranos", "Piranos", "Piranos"), 0.456, 5.21),
        Fight(("Spheria", "Razormaw"), 0.591, 5.15),
        Fight(("Leviathan",), 0.509, 3.65),
    )),
    _habitat("desert", "Tremorak", 2000, {"uncommon": 15, "rare": 40, "epic": 37, "legendary": 8}, (
        Fight(("Cactrio",), 0.953, 55.7),
        Fight(("Flinthare", "Flinthare", "Flinthare"), 1.38, 23.6),
        Fight(("Petsuchos",), 0.83, 14.5),
        Fight(("Dunegrasp", "Sandmaw"), 0.868, 11.3),
        Fight(("Scopus",), 0.66, 33.3),
        Fight(("Khepri", "Uraeus"), 0.862, 14.6),
        Fight(("Sickle Mantis", "Tremorak"), 0.753, 6.28),
    )),
    _habitat("glace", "Ymir", 4000, {"rare": 30, "epic": 45, "legendary": 25}, (
        Fight(("Snugbear", "Scarfwaddle"), 0.994, 48.2),
        Fight(("Winterfang", "Winterfang", "Winterfang"), 1.44, 18.5),
        Fight(("Cryomantis",), 3.36, 23.7),
        Fight(("Glacierback", "Rimehorn"), 1.02, 23.3),
        Fight(("Frosty", "Sir Thaw", "Frosty"), 1.91, 54.6),
        Fight(("Yeti", "Frostmane"), 1.47, 13.9),
        Fight(("Glacierback", "Ymir", "Glacewing"), 0.688, 13.1),
    )),
    _habitat("volcan", "Moltenbrood", 8000, {"rare": 15, "epic": 45, "legendary": 35, "mythic": 5}, (
        Fight(("Lavashell", "Magmahorn"), 1.52, 79.3),
        Fight(("Cinderbat",) * 4, 2.86, 32.4),
        Fight(("Sabreflare", "Pyrachnid"), 3.08, 24.9),
        Fight(("Basaltor", "Rocktail"), 1.43, 58.7),
        Fight(("Hellmane", "Hellmane", "Pyrape"), 2.01, 18.7),
        Fight(("Scarlet Wyrm", "Inferni"), 2.29, 16.9),
        Fight(("Moltenbrood",), 2.84, 12.4),
    )),
    _habitat("abime", "Shaccad'Yoggoth", 15000, {"epic": 35, "legendary": 57, "mythic": 8}, (
        Fight(("Bonehare", "Ghostus", "Lick O'Wisp", "Hexcat"), 2.54, 64.5),
        Fight(("Mimic", "Gigaraven"), 4.18, 116.0),
        Fight(("Carrionfang",) * 3, 2.77, 22.4),
        Fight(("Merem", "Velz"), 2.17, 46.6),
        Fight(("Atrox", "Spectrula", "Tenteye"), 3.49, 59.7),
        Fight(("Ossuarion", "Drakenvamp", "Cerberus"), 1.53, 10.9),
        Fight(("Merem", "Shaccad'Yoggoth", "Drakenvamp"), 1.32, 12.4),
    )),
)
LAST_LEVEL = len(ZONES) * FIGHTS_PER_ZONE

for _zone in ZONES:
    assert len(_zone.fights) == FIGHTS_PER_ZONE, f"{_zone.name}: {FIGHTS_PER_ZONE} fights"
    assert _zone.boss in _zone.fights[-1].enemies, f"{_zone.name}: the last fight is the boss's"
    assert sum(_zone.drops.values()) == 100, f"{_zone.name}: drop chances must add up to 100"
    assert list(_zone.drops) == sorted(_zone.drops, key=ITEM_RARITIES.index), f"{_zone.name}: rarities in rising order"


# ---------------------------------------------------------------- levels


def place(level: int) -> tuple[int, int]:
    """A level's zone and fight numbers, both from 1."""
    return (level - 1) // FIGHTS_PER_ZONE + 1, (level - 1) % FIGHTS_PER_ZONE + 1


def level_of(zone: int, number: int) -> int | None:
    if not (1 <= zone <= len(ZONES) and 1 <= number <= FIGHTS_PER_ZONE):
        return None
    return (zone - 1) * FIGHTS_PER_ZONE + number


def code(level: int) -> str:
    """"3-7", as players see and type it."""
    return "{}-{}".format(*place(level))


def parse_level(text: str) -> int | None:
    """"3-7", "3.7" or "3 7" → the level."""
    parts = re.findall(r"\d+", text)
    return level_of(int(parts[0]), int(parts[1])) if len(parts) == 2 else None


def zone_of(level: int) -> Zone:
    return ZONES[place(level)[0] - 1]


def fight_of(level: int) -> Fight:
    return zone_of(level).fights[place(level)[1] - 1]


def is_boss(level: int) -> bool:
    return place(level)[1] == FIGHTS_PER_ZONE


async def zone_animals(session) -> dict[str, Animal]:
    """Every animal of the zones, by scientific name."""
    names = {n for z in ZONES for f in z.fights for n in f.enemies}
    rows = await session.scalars(select(Animal).where(Animal.world == WORLD, Animal.scientific_name.in_(names)))
    return {a.scientific_name: a for a in rows}


def enemies_text(level: int, animals: dict[str, Animal]) -> str:
    """"Loup sinistre ×3", "Glyptodon + 👑 Megatherium"."""
    boss = zone_of(level).boss if is_boss(level) else None
    return " + ".join(
        ("👑 " if n == boss else "") + (animals[n].name if n in animals else n) + (f" ×{count}" if count > 1 else "")
        for n, count in Counter(fight_of(level).enemies).items()
    )


def enemies_of(level: int, animals: dict[str, Animal]) -> list[Fighter]:
    """The fighters of a level, those of the same species numbered."""
    fight, boss = fight_of(level), zone_of(level).boss if is_boss(level) else None
    counts, seen, fighters = Counter(fight.enemies), Counter(), []
    for n in fight.enemies:
        seen[n] += 1
        # Alone, the fight's numbers are already the boss's.
        extra = n == boss and len(fight.enemies) > 1
        fighters.append(enemy_fighter(
            animals[n], fight.hp * (BOSS_HP if extra else 1), fight.damage * (BOSS_DAMAGE if extra else 1),
            name=f"{animals[n].name} {seen[n]}" if counts[n] > 1 else None, boss=n == boss,
        ))
    return fighters


# ---------------------------------------------------------------- fighting


@dataclass
class FightOutcome:
    level: int
    result: FightResult
    first: bool = False  # the level's first win
    items: list[Item] = field(default_factory=list)
    berries: int = 0
    replays_left: int = 0  # rewarded wins left today on levels already won


def today() -> int:
    return datetime.now(SPECIAL_ROLL_TZ).date().toordinal()


async def progress(session, scope: int, user_id: int) -> tuple[int, int]:
    """(last level won, rewarded replays left today)."""
    row = (await session.execute(
        select(PlayerState.zone_level, PlayerState.replay_wins, PlayerState.replay_day)
        .where(PlayerState.guild_id == scope, PlayerState.user_id == user_id)
    )).first()
    if row is None:
        return 0, REPLAY_WINS
    return row.zone_level, REPLAY_WINS - (row.replay_wins if row.replay_day == today() else 0)


async def set_progress(session, scope: int, user_id: int, won: int) -> None:
    """For /admin: the last level won, with today's replays back. Doesn't commit."""
    await add_points(session, scope, user_id, 0)  # creates the row
    await session.execute(
        update(PlayerState).where(PlayerState.guild_id == scope, PlayerState.user_id == user_id)
        .values(zone_level=won, replay_wins=0, replay_day=0).execution_options(synchronize_session=False)
    )


def drop_rarity(zone: Zone, rng: random.Random | None = None) -> str:
    return (rng or random).choices(list(zone.drops), weights=list(zone.drops.values()))[0]


async def fight(session, scope: int, user_id: int, team, level: int,
                rng: random.Random | None = None) -> FightOutcome | None:
    """Fight a level with `team` (teams.fighting_team's, whose lock makes the
    progress read here still true at the commit). None if the level is still
    locked. Commits."""
    won, _ = await progress(session, scope, user_id)
    animals = await zone_animals(session)
    if not 1 <= level <= min(won + 1, LAST_LEVEL) or any(n not in animals for n in fight_of(level).enemies):
        await session.rollback()
        return None
    zone = zone_of(level)
    result = simulate([team_fighter(r, a, r.team, items) for r, a, items in team], enemies_of(level, animals), rng)
    outcome = FightOutcome(level, result)
    mine = (PlayerState.guild_id == scope, PlayerState.user_id == user_id)
    if result.won:
        gained = await session.execute(
            update(PlayerState).where(*mine, PlayerState.zone_level == level - 1).values(zone_level=level)
            .execution_options(synchronize_session=False)
        )
        outcome.first = gained.rowcount == 1
        items = 0
        if outcome.first:
            boss = is_boss(level)
            outcome.berries = zone.berries * (BOSS_BERRIES if boss else 1)
            items = BOSS_ITEMS if boss else 1
        else:
            day = today()
            counted = await session.execute(
                update(PlayerState)
                .where(*mine, or_(PlayerState.replay_day != day, PlayerState.replay_wins < REPLAY_WINS))
                .values(replay_wins=case((PlayerState.replay_day == day, PlayerState.replay_wins + 1), else_=1),
                        replay_day=day)
                .execution_options(synchronize_session=False)
            )
            if counted.rowcount == 1:
                outcome.berries = zone.berries * REPLAY_BERRIES_PCT // 100
                items = 1
        outcome.berries = round(outcome.berries * (1 + result.berries))  # Gulpwing's ability
        if outcome.berries:
            await add_points(session, scope, user_id, outcome.berries)
        for _ in range(items):
            outcome.items.append(await give_item(session, scope, user_id, drop_rarity(zone, rng)))
    outcome.replays_left = (await progress(session, scope, user_id))[1]
    await session.commit()
    return outcome
