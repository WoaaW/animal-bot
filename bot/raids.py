"""The server's raid boss (worlds past the first): one per scope and per day
(in Belgium, like the special rolls), an animal set apart for it
(`Animal.boss`, never rolled) of the day's rarity, from common on Monday to
dinosaur on Sunday (DAY_RARITY), picked at random among that rarity's.

Every player of the world attacks it once a day with their team
(bot/combat.py: up to RAID_ROUNDS rounds); the damage goes into a shared pool
of hit points, RAID_HP_PER_PLAYER[rarity] × the players active then. Every
attack pays berries (raid_berries) and drops an item (bot/items.py), so
nobody leaves empty-handed, and once the boss falls every participant gets a
bonus item and berries (kill_berries), those who attack it later too (it can still be attacked once dead). The item's rarity is drawn
from the boss's DROP_TABLE, bent by the player's contribution (drop_odds):
dealing less than one's share lowers the odds of the rarer items.
"""

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert

from . import worlds
from .combat import FightResult, raid_boss_fighter, simulate, team_fighter
from .config import RAID_BOSS_RARITY, RAID_REPEAT
from .economy import SPECIAL_ROLL_TZ, add_points
from .items import give_item
from .models import Animal, Item, RaidAttack, RaidBoss, Roll

RAID_TZ = SPECIAL_ROLL_TZ
DAY_RARITY = ("common", "uncommon", "rare", "epic", "legendary", "mythic", "dinosaur")  # Monday first
# A ★★★ well-built team of the boss's rarity, of the size a player has by
# then, deals about this much in an attack (simulated with combat.RAID_MULT):
# the boss falls if the active players do as well on average.
RAID_HP_PER_PLAYER = {
    "common": 70,
    "uncommon": 130,
    "rare": 300,
    "epic": 500,
    "legendary": 930,
    "mythic": 1190,
    "dinosaur": 1590,
}
# Chance (%) of each rarity for an item a boss of each rarity drops, at a
# full contribution, rarities in rising order. Mythic items only come from
# the mythic and dinosaur bosses.
DROP_TABLE = {
    "common": {"common": 75, "uncommon": 20, "rare": 5},
    "uncommon": {"common": 35, "uncommon": 45, "rare": 15, "epic": 5},
    "rare": {"common": 10, "uncommon": 35, "rare": 40, "epic": 13, "legendary": 2},
    "epic": {"uncommon": 15, "rare": 40, "epic": 37, "legendary": 8},
    "legendary": {"rare": 30, "epic": 45, "legendary": 25},
    "mythic": {"rare": 15, "epic": 45, "legendary": 35, "mythic": 5},
    "dinosaur": {"epic": 35, "legendary": 57, "mythic": 8},
}
ITEM_RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic")
for _boss, _table in DROP_TABLE.items():
    assert sum(_table.values()) == 100, f"{_boss}: drop chances must add up to 100"
    assert list(_table) == sorted(_table, key=ITEM_RARITIES.index), f"{_boss}: rarities in rising order"
    assert _boss in ("mythic", "dinosaur") or "mythic" not in _table, "mythic items only from the top two bosses"
# Contribution: the damage of the attack (the kill bonus: of the day) over
# the player's share of the boss (RAID_HP_PER_PLAYER, what its hit points
# give each active player), capped at 1: doing more than one's share gives
# nothing more, so the strongest don't run away with the rare items. The
# luck factor is its square root, at least MIN_DROP_LUCK, and each rarity
# above the table's lowest weighs that factor once more (drop_odds).
MIN_DROP_LUCK = 0.25


def contribution(damage: int, boss_rarity: str) -> float:
    return min(1.0, damage / RAID_HP_PER_PLAYER[boss_rarity])


def drop_odds(boss_rarity: str, share: float = 1.0) -> dict[str, float]:
    """Chance (%) of each item rarity for a contribution `share` (0 to 1)."""
    luck = max(MIN_DROP_LUCK, math.sqrt(share))
    weights = {r: p * luck ** i for i, (r, p) in enumerate(DROP_TABLE[boss_rarity].items())}
    total = sum(weights.values())
    return {r: 100 * w / total for r, w in weights.items()}


# Berries every attack pays, by the boss's rarity, at a full contribution:
# RAID_BERRIES_FLOOR of it whatever the damage, the rest in proportion to the
# contribution (half a share: 62,5 %). Flat amounts, the same for everyone,
# so they matter most to those who are behind; no milestone bonus.
RAID_BERRIES = {
    "common": 300,
    "uncommon": 500,
    "rare": 1000,
    "epic": 2000,
    "legendary": 4000,
    "mythic": 8000,
    "dinosaur": 15000,
}
RAID_BERRIES_FLOOR = 0.25
# When the boss falls, every participant (and every later attacker) also
# gets this share of RAID_BERRIES, the same for all whatever their damage:
# bringing it down is the server's goal.
KILL_BERRIES_PCT = 50


def kill_berries(boss_rarity: str) -> int:
    return RAID_BERRIES[boss_rarity] * KILL_BERRIES_PCT // 100


def raid_berries(boss_rarity: str, share: float = 1.0) -> int:
    """Berries for an attack with contribution `share` (0 to 1)."""
    return round(RAID_BERRIES[boss_rarity] * (RAID_BERRIES_FLOOR + (1 - RAID_BERRIES_FLOOR) * share))


def drop_rarity(boss_rarity: str, damage: int, rng: random.Random | None = None) -> str:
    odds = drop_odds(boss_rarity, contribution(damage, boss_rarity))
    return (rng or random).choices(list(odds), weights=list(odds.values()))[0]


ACTIVE_DAYS = 3  # a player who rolled in the scope within this many days counts for the hit points


def raid_day(now: datetime | None = None) -> date:
    return (now or datetime.now(RAID_TZ)).date()


def next_reset(now: datetime | None = None) -> int:
    """Unix time of the next midnight in Belgium (through timestamps, as
    subtracting aware datetimes ignores DST)."""
    now = now or datetime.now(RAID_TZ)
    return int(datetime.combine(now.date() + timedelta(days=1), clock_time(0), tzinfo=RAID_TZ).timestamp())


async def active_players(session, scope: int) -> int:
    since = datetime.utcnow() - timedelta(days=ACTIVE_DAYS)
    return await session.scalar(
        select(func.count(func.distinct(Roll.user_id))).where(Roll.guild_id == scope, Roll.rolled_at >= since)
    ) or 0


async def todays_raid(session, scope: int) -> tuple[RaidBoss, Animal] | None:
    """Today's raid boss of a scope, created on the first look (commits it);
    None if the world has no opponents."""
    day = raid_day()
    stmt = (
        select(RaidBoss, Animal).join(Animal, Animal.id == RaidBoss.animal_id)
        .where(RaidBoss.guild_id == scope, RaidBoss.day == day.toordinal())
    )
    row = (await session.execute(stmt)).first()
    if row and RAID_BOSS_RARITY and row[1].rarity != RAID_BOSS_RARITY:
        # Test bot: the forced rarity changed, today's boss starts over.
        await session.execute(delete(RaidAttack).where(RaidAttack.raid_id == row[0].id))
        await session.execute(delete(RaidBoss).where(RaidBoss.id == row[0].id))
        await session.commit()
        row = None
    if row:
        return row.tuple()
    world = await worlds.world_of(session, scope)
    bosses = list(
        (await session.execute(select(Animal).where(worlds.animals_of(world), Animal.boss).order_by(Animal.id))).scalars()
    )
    if not bosses:
        return None
    rarity = RAID_BOSS_RARITY or DAY_RARITY[day.weekday()]
    candidates = [b for b in bosses if b.rarity == rarity] or bosses
    animal = random.Random(f"{scope}:{day.toordinal()}").choice(candidates)
    hp = RAID_HP_PER_PLAYER.get(animal.rarity, RAID_HP_PER_PLAYER["common"]) * max(1, await active_players(session, scope))
    await session.execute(
        insert(RaidBoss).values(guild_id=scope, day=day.toordinal(), animal_id=animal.id, max_hp=hp)
        .on_conflict_do_nothing()
    )
    await session.commit()
    return (await session.execute(stmt)).first().tuple()


async def attacks_of(session, raid_id: int) -> list[RaidAttack]:
    return list(
        (
            await session.execute(
                select(RaidAttack).where(RaidAttack.raid_id == raid_id).order_by(RaidAttack.damage.desc())
            )
        ).scalars()
    )


@dataclass
class AttackOutcome:
    result: FightResult
    animal: Animal
    max_hp: int
    hp_before: int  # left in the shared pool before the attack (0: already fallen)
    hp_after: int
    killed: bool  # this attack brought it down
    items: list[Item] = field(default_factory=list)  # the attacker's loot
    share: float = 0.0  # the attack's contribution (see contribution)
    berries: int = 0
    kill_berries: int = 0  # the attacker's share of the kill bonus, if they got it now
    bonus_users: list[int] = field(default_factory=list)  # others who got the kill bonus now


async def attack(session, scope: int, user_id: int, team, rng: random.Random | None = None) -> AttackOutcome | None:
    """The player's attack of the day on today's boss with `team` (copy,
    animal and its equipped items; each copy's `team` is its row). None if they already
    attacked today. Commits."""
    raid, animal = await todays_raid(session, scope)
    claimed = await session.execute(
        insert(RaidAttack).values(raid_id=raid.id, user_id=user_id).on_conflict_do_nothing()
    )
    if claimed.rowcount != 1 and not RAID_REPEAT:
        await session.rollback()
        return None
    # The insert takes SQLite's write lock; another player may have attacked
    # since todays_raid loaded this ORM instance.
    await session.refresh(raid)
    left = max(0, raid.max_hp - raid.damage)
    # The attack goes on past the pool's end (pool mode), so the damage, and
    # the loot odds, don't depend on what the others left of it; once fallen
    # it can still be attacked.
    boss = raid_boss_fighter(animal, raid.max_hp, raid.max_hp)
    result = simulate([team_fighter(r, a, r.team, items) for r, a, items in team], boss, rng, pool=left)
    damage = result.damage
    await session.execute(
        update(RaidAttack).where(RaidAttack.raid_id == raid.id, RaidAttack.user_id == user_id)
        .values(damage=RaidAttack.damage + damage)
        .execution_options(synchronize_session=False)
    )
    killed = False
    if left:
        await session.execute(
            update(RaidBoss).where(RaidBoss.id == raid.id)
            .values(damage=func.min(RaidBoss.max_hp, RaidBoss.damage + min(damage, left)))
            # `raid` is still used below: SQLAlchemy must not expire it.
            .execution_options(synchronize_session=False)
        )
        killed = (
            await session.execute(
                update(RaidBoss)
                .where(RaidBoss.id == raid.id, RaidBoss.killed_at.is_(None), RaidBoss.damage >= RaidBoss.max_hp)
                .values(killed_at=datetime.utcnow())
                .execution_options(synchronize_session=False)
            )
        ).rowcount == 1
    outcome = AttackOutcome(result, animal, raid.max_hp, left, max(0, left - damage) if left else 0, killed)
    outcome.share = contribution(damage, animal.rarity)
    outcome.berries = raid_berries(animal.rarity, outcome.share)
    await add_points(session, scope, user_id, outcome.berries)
    outcome.items.append(await give_item(session, scope, user_id, drop_rarity(animal.rarity, damage)))
    fallen = await session.scalar(select(RaidBoss.killed_at).where(RaidBoss.id == raid.id))
    if fallen:
        # The kill bonus, to every participant who hasn't had it (all of them
        # for the killing blow, the attacker alone afterwards).
        # Each draws with their own damage of the day.
        winners = (
            await session.execute(
                update(RaidAttack).where(RaidAttack.raid_id == raid.id, ~RaidAttack.bonus)
                .values(bonus=True).returning(RaidAttack.user_id, RaidAttack.damage)
                .execution_options(synchronize_session=False)
            )
        ).all()
        bonus_berries = kill_berries(animal.rarity)
        for winner, their_damage in winners:
            item = await give_item(session, scope, winner, drop_rarity(animal.rarity, their_damage))
            await add_points(session, scope, winner, bonus_berries)
            if winner == user_id:
                outcome.items.append(item)
                outcome.kill_berries = bonus_berries
            else:
                outcome.bonus_users.append(winner)
    await session.commit()
    return outcome
