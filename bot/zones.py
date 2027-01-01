"""The fights of world 2 (bot/bestiary.py): ZONES of FIGHTS_PER_ZONE fights
each, won one after the other. The first six of a zone are against animals players can
roll, alone or in groups; the last is its boss, an animal set apart
(`Animal.boss`, never rolled), alone or with others. The bosses that aren't
used here are kept for the group raids planned once the last zone is won.

A player's progress is one number, the last level won (PlayerState.zone_level,
1 to LAST_LEVEL): they can fight any level up to the next one. The next one
closes until the following day after DAILY_TRIES defeats, so that a team too
weak can't be thrown at it until luck lets it through; winning it opens the
following one with all its tries. Losing costs nothing else, and the levels
already won are fought as often as they like. The first win of a level pays its berries
and an item (two, and twice the berries, for a boss); winning again pays
REPLAY_BERRIES_PCT of the berries and an item, REPLAY_WINS times a day.

`hp` and `damage` multiply the enemies' own numbers (combat.enemy_fighter).
They come from `python -m bot.zone_tuning`, to run again when the fight's
rules, the stats or the enemies change."""

import random
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import NamedTuple

from sqlalchemy import case, or_, select, update

from .bestiary import WORLD, ZONES as ZONE_PLACES
from .combat import BACK, FRONT, MAX_ENEMY_ROW, Fighter, FightResult, enemy_fighter, simulate, team_fighter
from .economy import SPECIAL_ROLL_TZ, add_points
from .items import ITEM_RARITIES, give_item
from .models import Animal, Item, PlayerState

FIGHTS_PER_ZONE = 7
REPLAY_WINS = 3  # rewarded wins on levels already won, per day (in Belgium)
REPLAY_BERRIES_PCT = 50
DAILY_TRIES = 3  # defeats on the next level before it closes until tomorrow
BOSS_ITEMS, BOSS_BERRIES = 2, 2  # a boss's first win: items, and times the berries
# A boss among others has more hit points and hits harder than they do.
BOSS_HP, BOSS_DAMAGE = 2.0, 1.3


@dataclass(frozen=True)
class Fight:
    # Scientific names, MAX_ENEMY_ROW at most in each row; a boss fight's boss
    # is the zone's.
    front: tuple[str, ...]
    back: tuple[str, ...]
    hp: float
    damage: float

    @property
    def enemies(self) -> tuple[str, ...]:
        return self.front + self.back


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
        Fight(("Noxluff",), (), 0.0629, 5.82),
        Fight(("Nipwing",), (), 0.187, 2.15),
        Fight(("Catermoth",), (), 0.109, 1.99),
        Fight(("Mobun", "Mobun"), (), 0.0869, 1.64),
        Fight(("Duskhorn",), (), 0.0915, 3.61),
        Fight(("Mandrake",), ("Bramblewisp",), 0.103, 3.82),
        Fight(("Jubokko",), (), 0.163, 3.13),
    )),
    _habitat("montagne", "Daidarabotchi", 500, {"common": 35, "uncommon": 45, "rare": 15, "epic": 5}, (
        Fight(("Spiralback",), (), 0.247, 14.9),
        Fight(("Woolhorn",), ("Quickpaw",), 0.221, 7.82),
        Fight(("Greyfang",), (), 0.522, 3.53),
        Fight(("Grumblehorn", "Grumblehorn"), (), 0.177, 4.38),
        Fight(("Argus",), (), 0.738, 8.24),
        Fight(("Bristletusk", "Greathorn"), (), 0.168, 3.13),
        Fight(("Woolhorn", "Woolhorn"), ("Daidarabotchi",), 0.0994, 2.22),
    )),
    _habitat("mer", "Leviathan", 1000, {"common": 10, "uncommon": 35, "rare": 40, "epic": 13, "legendary": 2}, (
        Fight(("Pinchling", "Pinchling", "Pinchling"), (), 0.177, 16.9),
        Fight(("Tortoad",), (), 0.537, 21.1),
        Fight(("Lickitoad",), ("Stingveil",), 0.555, 8.31),
        Fight(("Hydra",), (), 0.388, 7.15),
        Fight(("Piranos", "Piranos", "Piranos"), (), 0.458, 4.81),
        Fight(("Razormaw",), ("Spheria",), 0.554, 5.24),
        Fight(("Leviathan",), (), 0.487, 3.7),
    )),
    _habitat("desert", "Tremorak", 2000, {"uncommon": 15, "rare": 40, "epic": 37, "legendary": 8}, (
        Fight(("Quillback",), (), 0.883, 57.6),
        Fight(("Flinthare", "Flinthare"), ("Flinthare",), 1.29, 23.3),
        Fight(("Petsuchos",), (), 0.772, 14.8),
        Fight(("Dunestrider",), ("Sandmaw",), 0.824, 11.8),
        Fight(("Manticore",), (), 0.649, 35.8),
        Fight(("Khepri",), ("Uraeus",), 0.862, 14.5),
        Fight(("Sickle Mantis",), ("Tremorak",), 0.743, 6.52),
    )),
    _habitat("glace", "Ymir", 4000, {"rare": 30, "epic": 45, "legendary": 25}, (
        Fight(("Snugbear",), ("Scarfwaddle",), 0.963, 51.6),
        Fight(("Winterfang", "Winterfang"), ("Winterfang",), 1.37, 18.7),
        Fight(("Rimetalon",), (), 3.33, 22.7),
        Fight(("Glacierback", "Rimehorn"), (), 0.987, 24.7),
        Fight(("Frosty", "Frosty"), ("Sir Thaw",), 1.81, 51.0),
        Fight(("Yeti",), ("Frostmane",), 1.39, 13.6),
        Fight(("Glacierback", "Ymir"), ("Glacewing",), 0.679, 12.6),
    )),
    _habitat("volcan", "Moltenbrood", 8000, {"rare": 15, "epic": 45, "legendary": 35, "mythic": 5}, (
        Fight(("Lavashell", "Magmahorn"), (), 1.42, 76.4),
        Fight(("Cinderbat", "Cinderbat"), ("Cinderbat", "Cinderbat"), 2.74, 28.8),
        Fight(("Sabreflare",), ("Pyrachnid",), 2.85, 25.8),
        Fight(("Basaltor", "Rocktail"), (), 1.37, 57.1),
        Fight(("Hellmane", "Hellmane"), ("Pyrape",), 1.89, 18.5),
        Fight(("Inferni",), ("Scarlet Wyrm",), 2.21, 16.6),
        # Her young come and stand in front of her.
        Fight((), ("Moltenbrood",), 2.82, 12.4),
    )),
    _habitat("abime", "Shaccad'Yoggoth", 15000, {"epic": 35, "legendary": 57, "mythic": 8}, (
        Fight(("Bonehusk", "Ghostus"), ("Lick O'Wisp", "Hexcat"), 2.41, 61.4),
        Fight(("Mimic",), ("Gigaraven",), 3.94, 113.0),
        Fight(("Carrionfang", "Carrionfang"), ("Carrionfang",), 2.66, 21.0),
        Fight(("Merem",), ("Velz",), 2.12, 46.3),
        Fight(("Atrox",), ("Spectrula", "Tenteye"), 3.44, 59.2),
        Fight(("Ossuarion", "Cerberus"), ("Drakenvamp",), 1.59, 10.8),
        Fight(("Merem", "Drakenvamp"), ("Shaccad'Yoggoth",), 1.37, 12.7),
    )),
)
LAST_LEVEL = len(ZONES) * FIGHTS_PER_ZONE

for _zone in ZONES:
    assert len(_zone.fights) == FIGHTS_PER_ZONE, f"{_zone.name}: {FIGHTS_PER_ZONE} fights"
    assert _zone.boss in _zone.fights[-1].enemies, f"{_zone.name}: the last fight is the boss's"
    assert all(len(row) <= MAX_ENEMY_ROW for f in _zone.fights for row in (f.front, f.back)), f"{_zone.name}: rows too long"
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
    """"Pinchling ×3", "Sickle Mantis, derrière : 👑 Tremorak"."""
    boss = zone_of(level).boss if is_boss(level) else None
    rows = [
        " + ".join(
            ("👑 " if n == boss else "") + (animals[n].name if n in animals else n) + (f" ×{count}" if count > 1 else "")
            for n, count in Counter(row).items()
        )
        for row in (fight_of(level).front, fight_of(level).back) if row
    ]
    return ", derrière : ".join(rows)


def enemies_of(level: int, animals: dict[str, Animal]) -> list[Fighter]:
    """The fighters of a level, front row first, those of the same species numbered."""
    fight, boss = fight_of(level), zone_of(level).boss if is_boss(level) else None
    counts, seen, fighters = Counter(fight.enemies), Counter(), []
    for position, n in enumerate(fight.enemies):
        seen[n] += 1
        # Alone, the fight's numbers are already the boss's.
        extra = n == boss and len(fight.enemies) > 1
        fighters.append(enemy_fighter(
            animals[n], fight.hp * (BOSS_HP if extra else 1), fight.damage * (BOSS_DAMAGE if extra else 1),
            name=f"{animals[n].name} {seen[n]}" if counts[n] > 1 else None, boss=n == boss,
            row=FRONT if position < len(fight.front) else BACK,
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
    tries_left: int | None = None  # after a defeat on the next level: today's tries left


def today() -> int:
    return datetime.now(SPECIAL_ROLL_TZ).date().toordinal()


def tomorrow() -> int:
    """Timestamp of the next midnight in Belgium, when replays and tries come back."""
    day = datetime.now(SPECIAL_ROLL_TZ).date() + timedelta(days=1)
    return int(datetime.combine(day, time(), tzinfo=SPECIAL_ROLL_TZ).timestamp())


class Progress(NamedTuple):
    won: int = 0  # the last level won
    replays: int = REPLAY_WINS  # rewarded replays left today
    tries: int = DAILY_TRIES  # tries left today on the next level

    def is_open(self, level: int) -> bool:
        return 1 <= level <= min(self.won + 1, LAST_LEVEL) and (level <= self.won or self.tries > 0)


async def progress(session, scope: int, user_id: int) -> Progress:
    row = (await session.execute(
        select(PlayerState.zone_level, PlayerState.replay_wins, PlayerState.replay_day,
               PlayerState.zone_losses, PlayerState.zone_loss_day)
        .where(PlayerState.guild_id == scope, PlayerState.user_id == user_id)
    )).first()
    if row is None:
        return Progress()
    day = today()
    return Progress(row.zone_level, REPLAY_WINS - (row.replay_wins if row.replay_day == day else 0),
                    max(0, DAILY_TRIES - (row.zone_losses if row.zone_loss_day == day else 0)))


async def set_progress(session, scope: int, user_id: int, won: int) -> None:
    """For /admin: the last level won, with today's replays and tries back. Doesn't commit."""
    await add_points(session, scope, user_id, 0)  # creates the row
    await session.execute(
        update(PlayerState).where(PlayerState.guild_id == scope, PlayerState.user_id == user_id)
        .values(zone_level=won, replay_wins=0, replay_day=0, zone_losses=0, zone_loss_day=0).execution_options(synchronize_session=False)
    )


def drop_rarity(zone: Zone, rng: random.Random | None = None) -> str:
    return (rng or random).choices(list(zone.drops), weights=list(zone.drops.values()))[0]


async def fight(session, scope: int, user_id: int, team, level: int,
                rng: random.Random | None = None) -> FightOutcome | None:
    """Fight a level with `team` (teams.fighting_team's, whose lock makes the
    progress read here still true at the commit). None if the level is still
    locked, or closed until tomorrow. Commits."""
    before = await progress(session, scope, user_id)
    animals = await zone_animals(session)
    if not before.is_open(level) or any(n not in animals for n in fight_of(level).enemies):
        await session.rollback()
        return None
    zone = zone_of(level)
    result = simulate([team_fighter(r, a, r.team, items) for r, a, items in team], enemies_of(level, animals), rng)
    outcome = FightOutcome(level, result)
    mine = (PlayerState.guild_id == scope, PlayerState.user_id == user_id)
    if result.won:
        gained = await session.execute(
            update(PlayerState).where(*mine, PlayerState.zone_level == level - 1)
            .values(zone_level=level, zone_losses=0)  # the next level has all its tries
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
    else:
        day = today()
        await session.execute(
            update(PlayerState).where(*mine, PlayerState.zone_level == level - 1)  # not a level already won
            .values(zone_losses=case((PlayerState.zone_loss_day == day, PlayerState.zone_losses + 1), else_=1),
                    zone_loss_day=day)
            .execution_options(synchronize_session=False)
        )
    after = await progress(session, scope, user_id)
    outcome.replays_left = after.replays
    if not result.won and level > after.won:
        outcome.tries_left = after.tries
    await session.commit()
    return outcome
