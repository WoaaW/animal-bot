"""The server's raid boss (worlds past the first): one per scope and per day
(in Belgium, like the special rolls), an animal set apart for it
(`Animal.boss`, never rolled) of the day's rarity, from common on Monday to
dinosaur on Sunday (DAY_RARITY), picked at random among that rarity's.

Every player of the world attacks it once a day with their team
(bot/combat.py: up to RAID_ROUNDS rounds); the damage goes into a shared pool
of hit points, RAID_HP_PER_PLAYER[rarity] × the players active then. Loot
goes by participation, not damage, so nobody is left out: every attack drops
an item (bot/items.py, rarity from drop_rarity), and once the boss falls every
participant gets a bonus item, those who attack it later too (it can still
be attacked once dead).
"""

import random
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert

from . import worlds
from .combat import FightResult, raid_boss_fighter, simulate, team_fighter
from .config import RAID_REPEAT
from .economy import SPECIAL_ROLL_TZ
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
# The rarity of the items dropped (bot/items.py): the boss's, except that a
# mythic item only comes from the kill bonus of the mythic and dinosaur
# bosses, or a DINO_MYTHIC_CHANCE of the dinosaur's attack items.
ATTACK_DROP = {"mythic": "epic", "dinosaur": "legendary"}
BONUS_DROP = {"dinosaur": "mythic"}
DINO_MYTHIC_CHANCE = 0.25


def drop_rarity(boss_rarity: str, bonus: bool, rng: random.Random | None = None) -> str:
    rng = rng or random
    if bonus:
        return BONUS_DROP.get(boss_rarity, boss_rarity)
    if boss_rarity == "dinosaur" and rng.random() < DINO_MYTHIC_CHANCE:
        return "mythic"
    return ATTACK_DROP.get(boss_rarity, boss_rarity)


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
    if row:
        return row.tuple()
    world = await worlds.world_of(session, scope)
    bosses = list(
        (await session.execute(select(Animal).where(worlds.animals_of(world), Animal.boss).order_by(Animal.id))).scalars()
    )
    if not bosses:
        return None
    rarity = DAY_RARITY[day.weekday()]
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
    left = max(0, raid.max_hp - raid.damage)
    # Once fallen it can still be attacked, for the loot: on a full bar.
    boss = raid_boss_fighter(animal, left or raid.max_hp, raid.max_hp)
    result = simulate([team_fighter(r, a, r.team, items) for r, a, items in team], boss, rng)
    damage = result.damage
    await session.execute(
        update(RaidAttack).where(RaidAttack.raid_id == raid.id, RaidAttack.user_id == user_id)
        .values(damage=RaidAttack.damage + damage)
    )
    killed = False
    if left:
        await session.execute(
            update(RaidBoss).where(RaidBoss.id == raid.id).values(damage=RaidBoss.damage + damage)
        )
        killed = (
            await session.execute(
                update(RaidBoss)
                .where(RaidBoss.id == raid.id, RaidBoss.killed_at.is_(None), RaidBoss.damage >= RaidBoss.max_hp)
                .values(killed_at=datetime.utcnow())
            )
        ).rowcount == 1
    outcome = AttackOutcome(result, animal, raid.max_hp, left, max(0, left - damage) if left else 0, killed)
    outcome.items.append(await give_item(session, scope, user_id, drop_rarity(animal.rarity, False)))
    fallen = await session.scalar(select(RaidBoss.killed_at).where(RaidBoss.id == raid.id))
    if fallen:
        # The kill bonus, to every participant who hasn't had it (all of them
        # for the killing blow, the attacker alone afterwards).
        winners = (
            await session.execute(
                update(RaidAttack).where(RaidAttack.raid_id == raid.id, ~RaidAttack.bonus)
                .values(bonus=True).returning(RaidAttack.user_id)
            )
        ).scalars().all()
        for winner in winners:
            item = await give_item(session, scope, winner, drop_rarity(animal.rarity, True))
            if winner == user_id:
                outcome.items.append(item)
            else:
                outcome.bonus_users.append(winner)
    await session.commit()
    return outcome
