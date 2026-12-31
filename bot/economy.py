import math
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, time as clock_time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from .species_collections import Collection, completed, rescued_species, total_bonus
from . import emojis, milestones, worlds
from .milestones import Milestone
from .dinosaurs import (
    DINO_GROUPS, DINO_TIER, FOSSIL_PRICE, FOSSILS_PER_DINO, HUNT_WEIGHT, NO_DINOS, DinoBonus, active_dinos,
    owned_dino_bonus, perk_changes, world_dinos,
)
from .models import Adventure, Animal, PlayerState, Rescue, Wish
from .settings import get_settings
from .items import unequip_rescue

# Display name of the currency, the only place to change when one gets renamed:
# each world has its own, berries in the first and runes past it. The words are
# feminine plurals, so the sentences agree with either: keep it so.
# CURRENCY_WORD and CURRENCY_NAME are world 1's, for texts that aren't about a
# world in particular (slash command descriptions, tutorial).
CURRENCY_WORD = "baies"
CURRENCY_NAME = f"{CURRENCY_WORD} 🫐"
RUNES_WORD = "runes"


def currency_word(world: int) -> str:
    """The bare word, where an emoji doesn't belong."""
    return CURRENCY_WORD if world == 1 else RUNES_WORD


def currency(world: int) -> str:
    """The word and its emoji: the runes' is a custom one when there is an image
    (bot/emojis.py), so use emojis.plain where those aren't drawn."""
    return CURRENCY_NAME if world == 1 else f"{RUNES_WORD} {emojis.get('monnaie_rune', '💠')}"


def currency_in(scope: int) -> str:
    """The currency of a scope (bot/worlds.py), the guild's id in world 1 and negative past it."""
    return currency(1 if scope > 0 else 2)

# Points earned by the roller on every roll, by the rolled animal's rarity. Keys must match RARITY_ODDS.
RARITY_POINTS = {"common": 10, "uncommon": 25, "rare": 50, "epic": 100, "legendary": 250, "mythic": 500, "dinosaur": 2000}

# Rolls per reset window, before shop upgrades (PlayerState.extra_rolls).
BASE_ROLLS = 10
# Rolls refill at fixed clock times (every hour on the hour), the same moment
# for everyone, rather than one hour after each player's first roll.
ROLL_RESET_SECONDS = 3600

# Rescuing costs a claim. Claims come back one per CLAIM_REGEN_SECONDS, at
# fixed clock times (every hour on the hour) like rolls, and pile up to
# BASE_CLAIMS + PlayerState.claim_slots per player.
BASE_CLAIMS = 1
CLAIM_REGEN_SECONDS = 3600

# A player's score, shown on their profile: each animal they own, copies included,
# is worth its rarity's score plus its appeal's. Keys must match RARITY_ODDS and APPEAL.
RARITY_SCORE = {"common": 1, "uncommon": 2, "rare": 5, "epic": 10, "legendary": 25, "mythic": 50, "dinosaur": 150}
APPEAL_SCORE = {1: 1, 2: 2, 3: 3, 4: 5, 5: 8, 6: 13}

# Each completed milestone adds this % to the points a player earns, from rolls
# and from the reserve. It multiplies the collection bonus rather than adding to it.
MILESTONE_POINTS_BONUS = 25
# Prestige is shelved (its cog isn't loaded): kept for bot/cogs/prestige.py.
PRESTIGE_POINTS_BONUS = 25

# Accepted trades per player per day, gifts included. Days are fixed clock slots
# (midnight UTC), the same for everyone, like roll windows.
MAX_TRADES_PER_DAY = 3
# Animals each side can hand over in one trade (a trade counts once, whatever
# the number of animals).
MAX_TRADE_ANIMALS = 3
TRADE_RESET_SECONDS = 24 * 3600
# The dinosaurs' daily perks (/refresh, fossils) come back on the same
# midnight UTC as trades.
DAY_RESET_SECONDS = TRADE_RESET_SECONDS
# The special roll (a shop unlock) comes back twice a day, at noon and
# midnight on the players' clock (Belgium), whatever the season.
SPECIAL_ROLL_TZ = ZoneInfo("Europe/Brussels")
SPECIAL_ROLL_RESET_HOURS = (0, 12)

# The reserve: rescued animals put on show earn points per hour while the
# player is away: a base by rarity (keys must match RARITY_ODDS) times a
# multiplier for their appeal, a 1-5 star stat rolled with each roll.
RESERVE_BASE_INCOME = {"common": 3, "uncommon": 6, "rare": 9, "epic": 15, "legendary": 24, "mythic": 60, "dinosaur": 150}
# Appeal stars → (chance in %, income multiplier). ★★★★★★ has no base
# chance: it only comes at the last appeal level (see appeal_odds).
APPEAL = {1: (45, 1), 2: (30, 1.5), 3: (15, 2), 4: (8, 3), 5: (2, 5), 6: (0, 8)}
# Stars a roll gets without the shop's top level, and how embeds draw it (☆).
BASE_MAX_APPEAL = 5
# Each shop appeal level adds APPEAL_STEP × (stars - 1) to a star count's
# weight multiplier, like LUCK_STEP does for rarities: at level 10, ★★★★★ is
# ×5 and ★ never moves. The roller's level applies, whoever rescues.
APPEAL_STEP = 0.1
# The shop's appeal upgrade stops at MAX_APPEAL_LEVEL. ★★★★★★ comes from
# SIX_STAR_LEVEL, its chance growing evenly up to SIX_STAR_MAX_CHANCE % at
# the cap (see six_star_chance), the other stars sharing the rest.
MAX_APPEAL_LEVEL = 20
SIX_STAR_LEVEL = 10
SIX_STAR_MAX_CHANCE = 4
# Animals that fit in the reserve, before shop upgrades (PlayerState.reserve_slots).
BASE_RESERVE_SLOTS = 1
# Income piles up for at most this long between two collections.
RESERVE_CAP_SECONDS = 12 * 3600

# Shop upgrades: (PlayerState column holding the level, price of level 0 → 1,
# price exponent, max level or None). Price grows as a power of the level
# (see upgrade_price), not exponentially: income grows roughly linearly, so
# each level costs more than the last but the step between levels shrinks.
# Caps are written as totals minus the default, so the total stays the same
# if a default changes.
UPGRADES = {
    "luck": (PlayerState.luck_level, 150, 2.5, 10),                  # see rarity_odds in cogs/rolls.py
    "rolls": (PlayerState.extra_rolls, 1000, 1.3, 25 - BASE_ROLLS),  # +1 roll per window, up to 25
    "reserve": (PlayerState.reserve_slots, 1500, 2, 5 - BASE_RESERVE_SLOTS),  # +1 animal, up to 5
    "claims": (PlayerState.claim_slots, 2000, 1.5, 6 - BASE_CLAIMS),  # +1 claim that can be stored, up to 6
    "appeal": (PlayerState.appeal_level, 4000, 1.2, MAX_APPEAL_LEVEL),  # see appeal_odds; ★★★★★★ at the cap
    "special": (PlayerState.special_roll, (10000, 50000, 150000), None, 3),  # special rolls per day (/rescue <groupe>); explicit prices
    "reroll": (PlayerState.reroll_level, (500_000, 1_000_000, 2_500_000), None, 3),  # see REROLL_CHANCE
    "wish": (PlayerState.wish_boost_level, (200_000, 500_000, 1_000_000), None, 3),  # see WISH_BOOST_CHANCE
    "fossil": (PlayerState.fossil_roll_level, (300_000, 800_000, 2_000_000), None, 3),  # see FOSSIL_ROLL_CHANCE
}
# Re-roll (shop): % chance, by level, that a rolled animal the roller already
# owns is swapped for another one of the same tier (and milestone, for a
# special roll). It can chain while the new one is owned too.
REROLL_CHANCE = (0, 20, 30, 35)
# Wishlist boost (shop): % chance, by level, that a roll lands on one of the
# roller's wished animals of the tier it drew, when there's one (animal
# wishes only, not the collection one).
WISH_BOOST_CHANCE = (0, 10, 20, 30)
# Fragments in rolls (shop): % chance, by level, that a roll from luck 10
# (dinosaurs rollable) also digs up a fossil fragment, the same ones as the
# Cuirassés' fossil shop (FOSSILS_PER_DINO make a dinosaur).
FOSSIL_ROLL_CHANCE = (0, 0.2, 0.4, 0.6)


def six_star_chance(level: int) -> float:
    """% chance of ★★★★★★ at an appeal level: 0 below SIX_STAR_LEVEL, then
    even steps up to SIX_STAR_MAX_CHANCE at MAX_APPEAL_LEVEL (≈0,36 % at 10)."""
    if level < SIX_STAR_LEVEL:
        return 0
    steps = MAX_APPEAL_LEVEL - SIX_STAR_LEVEL + 1
    return SIX_STAR_MAX_CHANCE * min(level - SIX_STAR_LEVEL + 1, steps) / steps


def appeal_odds(level: int) -> dict[int, float]:
    """A player's chance (in %) of rolling each appeal: ★ to ★★★★★ by their
    weights, plus ★★★★★★ from SIX_STAR_LEVEL (six_star_chance)."""
    weights = {
        stars: chance * (1 + APPEAL_STEP * (stars - 1) * level)
        for stars, (chance, _) in APPEAL.items()
        if stars <= BASE_MAX_APPEAL
    }
    six = six_star_chance(level)
    total = sum(weights.values())
    odds = {stars: w / total * (100 - six) for stars, w in weights.items()}
    if six:
        odds[BASE_MAX_APPEAL + 1] = six
    return odds


def roll_appeal(level: int = 0) -> int:
    odds = appeal_odds(level)
    return random.choices(list(odds), weights=list(odds.values()), k=1)[0]


def reserve_income(rarity: str, appeal: int) -> int:
    """Points per hour an animal earns in the reserve; halves round up."""
    return math.floor(RESERVE_BASE_INCOME[rarity] * APPEAL[appeal][1] + 0.5)


def animal_score(rarity: str, appeal: int) -> int:
    return RARITY_SCORE[rarity] + APPEAL_SCORE[appeal]


def prestige_bonus(level: int) -> int:
    """Extra points in % at a prestige level."""
    return PRESTIGE_POINTS_BONUS * level


def milestone_bonus(count: int) -> int:
    """Extra points in % for `count` completed milestones."""
    return MILESTONE_POINTS_BONUS * count


def milestone_points(amount: int, count: int) -> int:
    """`amount` points with the bonus of `count` milestones; halves round up."""
    return math.floor(amount * (100 + milestone_bonus(count)) / 100 + 0.5)


async def completed_milestones(session: AsyncSession, guild_id: int, user_id: int) -> list[Milestone]:
    """The milestones a player currently has, computed from their species."""
    species = await rescued_species(session, guild_id, user_id)
    # Plain rows, not Animal entities: completed() only reads id, world, rarity, boss and taxa.
    pool = (
        await session.execute(
            select(Animal.id, Animal.world, Animal.rarity, Animal.boss, Animal.taxa).where(worlds.animals_of(await worlds.world_of(session, guild_id)))
        )
    ).all()
    return milestones.completed(species, pool)


def upgrade_price(upgrade: str, level: int) -> int:
    """Price of going from `level` to `level + 1`. `base` may instead be the
    list of every level's price."""
    _, base, exponent, _ = UPGRADES[upgrade]
    if isinstance(base, tuple):
        return base[level]
    return round(base * (level + 1) ** exponent)


def upgrade_max_level(upgrade: str) -> int | None:
    return UPGRADES[upgrade][3]


def upgrade_maxed(upgrade: str, level: int) -> bool:
    max_level = UPGRADES[upgrade][3]
    return max_level is not None and level >= max_level


@dataclass
class PlayerStatus:
    points: int
    peak_points: int
    rolls_left: int
    max_rolls: int
    claims: int
    max_claims: int
    bonus_rolls: int
    bonus_claims: int
    luck_level: int
    appeal_level: int
    claim_slots: int
    reserve_slots: int
    max_reserve: int
    # Seconds until the next claim comes back; 0 when the stock is full.
    next_claim_in: int
    trades_left: int
    prestige_level: int
    special_roll: int  # special rolls per day (shop level)
    special_rolls_left: int  # today
    # What the player's dinosaurs give (already counted in max_rolls and
    # max_reserve), and the state of their dinosaur perks.
    dinos: DinoBonus = NO_DINOS
    hunt_animal_id: int | None = None
    refresh_ready: bool = False  # /refresh unlocked and not used today
    fossils: int = 0  # fragments held
    fossil_ready: bool = False  # the fossil shop is unlocked and today's fragment not bought
    reroll_level: int = 0  # shop level, see REROLL_CHANCE
    wish_boost_level: int = 0  # shop level, see WISH_BOOST_CHANCE
    fossil_roll_level: int = 0  # shop level, see FOSSIL_ROLL_CHANCE
    # World 1 (bot/worlds.py), whose dinosaurs come in groups; later worlds' scopes are negative.
    first_world: bool = True

    @property
    def shop_extra_rolls(self) -> int:
        """Rolls bought in the shop, without the dinosaurs' ones."""
        return self.max_rolls - BASE_ROLLS - self.dinos.extra_rolls


def _current_period() -> int:
    return int(time.time() // ROLL_RESET_SECONDS)


def seconds_until_reset() -> int:
    return int(ROLL_RESET_SECONDS - time.time() % ROLL_RESET_SECONDS)


def _claim_tick(now: int) -> int:
    """Start of the current claim slot: claims are counted from it rather than
    from now, so they all come back on the clock tick."""
    return now - now % CLAIM_REGEN_SECONDS


def _current_trade_period() -> int:
    return int(time.time() // TRADE_RESET_SECONDS)


def seconds_until_trade_reset() -> int:
    return int(TRADE_RESET_SECONDS - time.time() % TRADE_RESET_SECONDS)


def _current_day() -> int:
    return int(time.time() // DAY_RESET_SECONDS)


def seconds_until_day_reset() -> int:
    return int(DAY_RESET_SECONDS - time.time() % DAY_RESET_SECONDS)


def _current_special_period(now: datetime | None = None) -> int:
    """Index of the current half-day in Belgium (one per SPECIAL_ROLL_RESET_HOURS
    slot), the special roll's counting period."""
    now = now or datetime.now(SPECIAL_ROLL_TZ)
    slot = sum(now.hour >= h for h in SPECIAL_ROLL_RESET_HOURS) - 1
    return now.date().toordinal() * len(SPECIAL_ROLL_RESET_HOURS) + slot


def seconds_until_special_reset(now: datetime | None = None) -> int:
    """Seconds until the next noon or midnight in Belgium. Through
    timestamps: subtracting two aware datetimes in one zone ignores a DST
    change between them."""
    now = now or datetime.now(SPECIAL_ROLL_TZ)
    later = [h for h in SPECIAL_ROLL_RESET_HOURS if h > now.hour]
    day = now.date() if later else now.date() + timedelta(days=1)
    hour = later[0] if later else SPECIAL_ROLL_RESET_HOURS[0]
    reset = datetime.combine(day, clock_time(hour), tzinfo=SPECIAL_ROLL_TZ)
    return max(1, int(reset.timestamp() - now.timestamp()))


def _status(state: PlayerState, dinos: DinoBonus = NO_DINOS) -> PlayerStatus:
    now = int(time.time())
    today = _current_day()
    max_rolls = BASE_ROLLS + state.extra_rolls + dinos.extra_rolls
    used = state.rolls_used if state.rolls_period == _current_period() else 0
    max_claims = BASE_CLAIMS + state.claim_slots
    claims = min(max_claims, (_claim_tick(now) - state.claims_anchor) // CLAIM_REGEN_SECONDS)
    next_claim_in = 0 if claims >= max_claims else CLAIM_REGEN_SECONDS - now % CLAIM_REGEN_SECONDS
    return PlayerStatus(
        points=state.points,
        # Rows from before peak_points existed start at 0: their balance counts.
        peak_points=max(state.peak_points, state.points),
        rolls_left=max_rolls - used,
        max_rolls=max_rolls,
        claims=claims,
        max_claims=max_claims,
        bonus_rolls=state.bonus_rolls,
        bonus_claims=state.bonus_claims,
        luck_level=state.luck_level,
        appeal_level=state.appeal_level,
        claim_slots=state.claim_slots,
        reserve_slots=state.reserve_slots,
        max_reserve=BASE_RESERVE_SLOTS + state.reserve_slots + dinos.extra_slots,
        next_claim_in=next_claim_in,
        trades_left=MAX_TRADES_PER_DAY - (state.trades_used if state.trades_period == _current_trade_period() else 0),
        prestige_level=state.prestige_level,
        special_roll=state.special_roll,
        reroll_level=state.reroll_level,
        wish_boost_level=state.wish_boost_level,
        fossil_roll_level=state.fossil_roll_level,
        special_rolls_left=state.special_roll
        - (state.special_rolls_used if state.special_roll_period == _current_special_period() else 0),
        dinos=dinos,
        hunt_animal_id=state.hunt_animal_id,
        refresh_ready=dinos.refresh and state.refresh_period != today,
        fossils=state.fossils,
        fossil_ready=dinos.fossils and state.fossil_period != today,
        first_world=state.guild_id > 0,
    )


async def _ensure_player(session: AsyncSession, guild_id: int, user_id: int) -> None:
    await session.execute(
        insert(PlayerState).values(guild_id=guild_id, user_id=user_id).on_conflict_do_nothing()
    )


def _player(guild_id: int, user_id: int):
    return (PlayerState.guild_id == guild_id, PlayerState.user_id == user_id)


async def _update_player(session: AsyncSession, guild_id: int, user_id: int, *where, **values) -> PlayerStatus | None:
    """Apply `values` if `where` holds, in one statement; None if it didn't.

    Every spend (roll, claim, purchase) goes through a single conditional
    UPDATE, so concurrent clicks can't overspend. Doesn't commit.
    """
    stmt = (
        update(PlayerState)
        .where(*_player(guild_id, user_id), *where)
        .values(**values)
        .returning(PlayerState)
        .execution_options(synchronize_session=False)
    )
    state = (await session.execute(stmt)).scalar_one_or_none()
    if state is None:
        return None
    return _status(state, await owned_dino_bonus(session, guild_id, user_id))


async def add_points(session: AsyncSession, guild_id: int, user_id: int, amount: int, *, earned: bool = True) -> None:
    # Upsert with an in-SQL increment, so two concurrent rolls by the same
    # player can't race on creating the row or lose an update. Doesn't commit.
    # earned=False (/admin give) leaves total_earned alone.
    gained = amount if earned else 0
    stmt = insert(PlayerState).values(
        guild_id=guild_id, user_id=user_id, points=amount, peak_points=amount, total_earned=gained
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[PlayerState.guild_id, PlayerState.user_id],
        set_={
            "points": PlayerState.points + stmt.excluded.points,
            "peak_points": func.max(PlayerState.peak_points, PlayerState.points + stmt.excluded.points),
            "total_earned": PlayerState.total_earned + stmt.excluded.total_earned,
        },
    )
    await session.execute(stmt)


async def consume_roll(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus | None:
    """Use one roll, regular ones first, then bonus ones; None if none left.
    Doesn't commit."""
    period = _current_period()
    await _ensure_player(session, guild_id, user_id)
    dinos = await owned_dino_bonus(session, guild_id, user_id)
    # The WHERE refuses the roll when the window is used up, and the CASE
    # starts the count over when a new window began.
    status = await _update_player(
        session, guild_id, user_id,
        or_(
            PlayerState.rolls_period != period,
            PlayerState.rolls_used < BASE_ROLLS + PlayerState.extra_rolls + dinos.extra_rolls,
        ),
        rolls_used=case((PlayerState.rolls_period == period, PlayerState.rolls_used + 1), else_=1),
        rolls_period=period,
    )
    return status or await _update_player(
        session, guild_id, user_id,
        PlayerState.bonus_rolls > 0,
        bonus_rolls=PlayerState.bonus_rolls - 1,
    )


async def consume_special_roll(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus | None:
    """Use one of this half-day's special rolls; None if none is unlocked or
    they're all used. Counted like consume_roll. Doesn't commit."""
    period = _current_special_period()
    await _ensure_player(session, guild_id, user_id)
    return await _update_player(
        session, guild_id, user_id,
        or_(
            and_(PlayerState.special_roll_period != period, PlayerState.special_roll >= 1),
            PlayerState.special_rolls_used < PlayerState.special_roll,
        ),
        special_rolls_used=case(
            (PlayerState.special_roll_period == period, PlayerState.special_rolls_used + 1), else_=1
        ),
        special_roll_period=period,
    )


async def consume_claim(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus | None:
    """Use one claim, regenerated ones first, then bonus ones; None if none
    is ready. Doesn't commit."""
    now = _claim_tick(int(time.time()))
    await _ensure_player(session, guild_id, user_id)
    # A claim is ready once the anchor is a full regen period behind the last
    # clock tick. Using one first clamps the anchor to the cap (claims beyond
    # it are lost, not banked), then moves it one period forward.
    full_anchor = now - (BASE_CLAIMS + PlayerState.claim_slots) * CLAIM_REGEN_SECONDS
    status = await _update_player(
        session, guild_id, user_id,
        now - PlayerState.claims_anchor >= CLAIM_REGEN_SECONDS,
        claims_anchor=func.max(PlayerState.claims_anchor, full_anchor) + CLAIM_REGEN_SECONDS,
    )
    return status or await _update_player(
        session, guild_id, user_id,
        PlayerState.bonus_claims > 0,
        bonus_claims=PlayerState.bonus_claims - 1,
    )


async def give_bonus(session: AsyncSession, guild_id: int, user_id: int, *, rolls: int = 0, claims: int = 0) -> PlayerStatus:
    """Add bonus rolls/claims. Doesn't commit."""
    await _ensure_player(session, guild_id, user_id)
    return await _update_player(
        session, guild_id, user_id,
        bonus_rolls=PlayerState.bonus_rolls + rolls,
        bonus_claims=PlayerState.bonus_claims + claims,
    )


async def give_special_rolls(session: AsyncSession, guild_id: int, user_id: int, amount: int) -> PlayerStatus:
    """Extra special rolls for this half-day (/admin give special), even
    without the shop upgrade: this period's used count goes down, below zero
    if need be, which consume_special_roll's `used < level` check lets
    through. They expire at the next reset. Doesn't commit."""
    period = _current_special_period()
    await _ensure_player(session, guild_id, user_id)
    return await _update_player(
        session, guild_id, user_id,
        special_rolls_used=case(
            (PlayerState.special_roll_period == period, PlayerState.special_rolls_used - amount), else_=-amount
        ),
        special_roll_period=period,
    )


async def reset_player(session: AsyncSession, guild_id: int, user_id: int) -> None:
    """Wipe a player's points, counters, upgrades and prestige (not their rescues).
    Their reserve is emptied too, since its extra slots are gone, and their
    adventure called off (bot/adventures.py). Doesn't commit."""
    await session.execute(delete(PlayerState).where(*_player(guild_id, user_id)))
    await session.execute(delete(Adventure).where(Adventure.guild_id == guild_id, Adventure.user_id == user_id))
    await session.execute(
        update(Rescue)
        .where(Rescue.guild_id == guild_id, Rescue.user_id == user_id)
        .values(in_reserve=False, away_until=0)
        .execution_options(synchronize_session=False)
    )


async def buy_upgrade(session: AsyncSession, guild_id: int, user_id: int, upgrade: str, from_level: int) -> PlayerStatus | None:
    """Buy one level of `upgrade`. None if the player can't afford it, the
    upgrade is maxed, or they aren't at `from_level` anymore (e.g. a double
    click), so nobody pays the price of a level other than the one they saw.
    Doesn't commit."""
    if upgrade_maxed(upgrade, from_level):
        return None
    column, _, _, _ = UPGRADES[upgrade]
    price = upgrade_price(upgrade, from_level)
    await _ensure_player(session, guild_id, user_id)
    return await _update_player(
        session, guild_id, user_id,
        PlayerState.points >= price,
        column == from_level,
        points=PlayerState.points - price,
        **{column.key: from_level + 1},
    )


async def get_status(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus:
    state = (
        await session.execute(select(PlayerState).where(*_player(guild_id, user_id)))
    ).scalar_one_or_none()
    # Unsaved defaults, so a new player sees full rolls/claims without a write.
    return _status(state or PlayerState(
        guild_id=guild_id, user_id=user_id, points=0, peak_points=0, rolls_used=0, rolls_period=0,
        claims_anchor=0, bonus_rolls=0, bonus_claims=0, extra_rolls=0, luck_level=0, claim_slots=0,
        reserve_slots=0, appeal_level=0, trades_used=0, trades_period=0, prestige_level=0,
        special_roll=0, special_roll_period=0, special_rolls_used=0,
        hunt_animal_id=None, refresh_period=0, fossils=0, fossil_period=0,
        reroll_level=0, wish_boost_level=0, total_earned=0, fossil_roll_level=0,
    ), await owned_dino_bonus(session, guild_id, user_id))


@dataclass
class ReserveStatus:
    rate: float      # points per hour, all animals in the reserve together, bonuses included
    bonus: int       # % added by completed collections
    milestones: int  # % added by completed milestones
    pending: int     # points waiting to be collected
    used: int
    max_slots: int


def _reserve_segment(
    base: int, bonus: int, milestone_pct: int, anchor: int, elapsed: int, now: int, herd: int = 0
) -> tuple[int, int]:
    """(point-seconds earned, seconds of production counted) between anchor
    and now. `herd` is the Sauropodes' herd income, in hundredths of a point
    per hour (see _reserve_rate). The reserve produces for RESERVE_CAP_SECONDS
    at most between two payouts (`elapsed` already counted). An empty reserve
    produces nothing, so it doesn't use up that time either. Counting in
    point-seconds keeps the fraction of a point, and applying the bonus %
    there (not to the hourly rate) keeps a small bonus on a small reserve from
    rounding away."""
    total = base * 100 + herd
    if total == 0:
        return 0, 0
    seconds = max(0, min(now - anchor, RESERVE_CAP_SECONDS - elapsed))
    return total * (100 + bonus) * (100 + milestone_pct) * seconds // 1_000_000, seconds


def _in_reserve(guild_id: int, user_id: int, rescue=Rescue):
    return (rescue.guild_id == guild_id, rescue.user_id == user_id, rescue.in_reserve)


async def _reserve_rate(
    session: AsyncSession, guild_id: int, user_id: int, anchor: int | None = None
) -> tuple[int, int, int, int]:
    """(points per hour before bonus, collection bonus in %, number of
    animals, herd income) of a player's reserve. The collection bonus includes
    the Sauropodes' one; the herd income is what the copies that aren't totems
    earn with the Sauropodes' herd, in hundredths of a point per hour (an
    integer, so it stays exact in point-seconds). The dinosaur perks are
    those active at `anchor` (when the time being counted starts, now if
    None): a dinosaur received by trade that wakes up in between only counts
    from the next banking, so it never earns for time before it was active."""
    income = case(
        *[
            (and_(Animal.rarity == rarity, Rescue.appeal == appeal), reserve_income(rarity, appeal))
            for rarity in RESERVE_BASE_INCOME
            for appeal in APPEAL
        ],
        else_=0,
    )
    stmt = (
        select(func.coalesce(func.sum(income), 0), func.count())
        .select_from(Rescue)
        .join(Animal, Animal.id == Rescue.animal_id)
        .where(*_in_reserve(guild_id, user_id))
    )
    base, used = (await session.execute(stmt)).one()
    at = datetime.utcfromtimestamp(anchor) if anchor else None
    dinos = await owned_dino_bonus(session, guild_id, user_id, at)
    bonus = total_bonus(await rescued_species(session, guild_id, user_id)) + dinos.income_pct
    herd = 0
    if dinos.herd_pct:
        others = (
            await session.execute(
                select(func.coalesce(func.sum(income), 0))
                .select_from(Rescue)
                .join(Animal, Animal.id == Rescue.animal_id)
                .where(Rescue.guild_id == guild_id, Rescue.user_id == user_id, ~Rescue.in_reserve)
            )
        ).scalar_one()
        herd = others * dinos.herd_pct
    return base, bonus, used, herd


async def _reserve_state(session: AsyncSession, guild_id: int, user_id: int) -> tuple[int, int, int, int, int, int, int, int, int]:
    """(base rate, collection bonus %, animals placed, milestone bonus %,
    anchor, banked point-seconds, elapsed seconds, extra slots, herd income)
    of a player's reserve. Read-only: a player without a row gets zeros."""
    row = (
        await session.execute(
            select(
                PlayerState.reserve_anchor, PlayerState.reserve_remainder,
                PlayerState.reserve_elapsed, PlayerState.reserve_slots,
            ).where(*_player(guild_id, user_id))
        )
    ).one_or_none()
    anchor, banked, elapsed, slots = row or (0, 0, 0, 0)
    base, bonus, used, herd = await _reserve_rate(session, guild_id, user_id, anchor)
    milestone_pct = milestone_bonus(len(await completed_milestones(session, guild_id, user_id)))
    slots += (await owned_dino_bonus(session, guild_id, user_id)).extra_slots
    return base, bonus, used, milestone_pct, anchor, banked, elapsed, slots, herd


def reserve_rate(base: int, bonus: int, milestone_pct: int, herd: int = 0) -> float:
    """Points per hour of a reserve: its base rate (plus the herd income, in
    hundredths of a point) with the collection and milestone bonuses (in %),
    as _reserve_segment applies them."""
    return (base * 100 + herd) * (100 + bonus) * (100 + milestone_pct) / 1_000_000


async def get_reserve_status(session: AsyncSession, guild_id: int, user_id: int) -> ReserveStatus:
    base, bonus, used, milestone_pct, anchor, banked, elapsed, slots, herd = await _reserve_state(session, guild_id, user_id)
    earned, _ = _reserve_segment(base, bonus, milestone_pct, anchor, elapsed, int(time.time()), herd)
    return ReserveStatus(
        rate=reserve_rate(base, bonus, milestone_pct, herd),
        bonus=bonus,
        milestones=milestone_pct,
        pending=(banked + earned) // 3600,
        used=used,
        max_slots=BASE_RESERVE_SLOTS + slots,
    )


async def bank_reserve(session: AsyncSession, guild_id: int, user_id: int) -> None:
    """Count what the reserve earned since the anchor, at the current rate,
    and bank it without paying it out. Runs before every change to the reserve
    and before every rescue or trade (which can complete or break a
    collection), so neither an animal nor a bonus ever earns for time it
    wasn't there. Only /totem view and /shop pay (collect_reserve), so
    players see everything they earned there. Doesn't commit."""
    now = int(time.time())
    await _ensure_player(session, guild_id, user_id)
    base, bonus, _, milestone_pct, anchor, banked, elapsed, _, herd = await _reserve_state(session, guild_id, user_id)
    earned, seconds = _reserve_segment(base, bonus, milestone_pct, anchor, elapsed, now, herd)
    # Only applies if nobody banked in between (same idea as buy_upgrade's
    # from_level): a concurrent call already counted this time.
    await _update_player(
        session, guild_id, user_id,
        PlayerState.reserve_anchor == anchor,
        PlayerState.reserve_remainder == banked,
        reserve_anchor=now,
        reserve_remainder=banked + earned,
        reserve_elapsed=elapsed + seconds,
    )


async def collect_reserve(session: AsyncSession, guild_id: int, user_id: int) -> int:
    """Pay out everything the reserve banked and earned since the last payout
    (whole points; the fraction stays banked) and start a new
    RESERVE_CAP_SECONDS window. Returns the points paid. Doesn't commit."""
    now = int(time.time())
    await _ensure_player(session, guild_id, user_id)
    base, bonus, _, milestone_pct, anchor, banked, elapsed, _, herd = await _reserve_state(session, guild_id, user_id)
    earned, _ = _reserve_segment(base, bonus, milestone_pct, anchor, elapsed, now, herd)
    paid, left = divmod(banked + earned, 3600)
    status = await _update_player(
        session, guild_id, user_id,
        PlayerState.reserve_anchor == anchor,
        PlayerState.reserve_remainder == banked,
        points=PlayerState.points + paid,
        peak_points=func.max(PlayerState.peak_points, PlayerState.points + paid),
        total_earned=PlayerState.total_earned + paid,
        reserve_anchor=now,
        reserve_remainder=left,
        reserve_elapsed=0,
    )
    return paid if status else 0


async def place_in_reserve(session: AsyncSession, guild_id: int, user_id: int, rescue_id: int) -> bool:
    """Put one of the player's rescues in their reserve. False if it isn't
    theirs, is already there, or the reserve is full. Doesn't commit."""
    await bank_reserve(session, guild_id, user_id)
    # Aliased: a plain Rescue in the subquery would be correlated to the
    # UPDATE's own table and stop counting.
    placed = aliased(Rescue)
    used = select(func.count()).select_from(placed).where(*_in_reserve(guild_id, user_id, placed))
    extra = (await owned_dino_bonus(session, guild_id, user_id)).extra_slots
    slots = select(BASE_RESERVE_SLOTS + extra + PlayerState.reserve_slots).where(*_player(guild_id, user_id))
    result = await session.execute(
        update(Rescue)
        .where(
            Rescue.id == rescue_id,
            Rescue.guild_id == guild_id,
            Rescue.user_id == user_id,
            ~Rescue.in_reserve,
            used.scalar_subquery() < slots.scalar_subquery(),
        )
        .values(in_reserve=True)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def remove_from_reserve(session: AsyncSession, guild_id: int, user_id: int, rescue_id: int) -> bool:
    """Take one of the player's rescues out of their reserve. False if it
    wasn't there. Doesn't commit."""
    await bank_reserve(session, guild_id, user_id)
    result = await session.execute(
        update(Rescue)
        .where(Rescue.id == rescue_id, *_in_reserve(guild_id, user_id))
        .values(in_reserve=False)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def trim_totems(session: AsyncSession, guild_id: int, user_id: int) -> list[str]:
    """Take totems out of the reserve, the least income first, while there are
    more than the player's slots (a Sauropode traded away can take its slot
    with it). Returns the names taken out. Bank the reserve first. Doesn't
    commit."""
    extra = (await owned_dino_bonus(session, guild_id, user_id)).extra_slots
    bought = await session.scalar(select(PlayerState.reserve_slots).where(*_player(guild_id, user_id))) or 0
    slots = BASE_RESERVE_SLOTS + bought + extra
    totems = (
        await session.execute(
            select(Rescue.id, Animal.name, Animal.rarity, Rescue.appeal)
            .join(Animal, Animal.id == Rescue.animal_id)
            .where(*_in_reserve(guild_id, user_id))
        )
    ).all()
    if len(totems) <= slots:
        return []
    weakest = sorted(totems, key=lambda t: reserve_income(t.rarity, t.appeal))[: len(totems) - slots]
    await session.execute(
        update(Rescue)
        .where(Rescue.id.in_([t.id for t in weakest]))
        .values(in_reserve=False)
        .execution_options(synchronize_session=False)
    )
    return [t.name for t in weakest]


async def refresh_rolls(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus | None:
    """The Cuirassés' daily refresh: this window's regular rolls, the claim
    stock and this half-day's special rolls all come back. None if it isn't
    unlocked, was used today, or everything is already full (a refresh then
    would waste the day's one). Doesn't commit."""
    if not (await owned_dino_bonus(session, guild_id, user_id)).refresh:
        return None
    today = _current_day()
    special_period = _current_special_period()
    await _ensure_player(session, guild_id, user_id)
    full_anchor = _claim_tick(int(time.time())) - (BASE_CLAIMS + PlayerState.claim_slots) * CLAIM_REGEN_SECONDS
    special_used = and_(PlayerState.special_roll_period == special_period, PlayerState.special_rolls_used > 0)
    return await _update_player(
        session, guild_id, user_id,
        PlayerState.refresh_period != today,
        or_(
            and_(PlayerState.rolls_period == _current_period(), PlayerState.rolls_used > 0),
            PlayerState.claims_anchor > full_anchor,
            and_(special_used, PlayerState.special_roll > 0),
        ),
        rolls_used=0,
        rolls_period=_current_period(),
        claims_anchor=func.min(PlayerState.claims_anchor, full_anchor),
        # Back to 0, keeping extra special rolls from /admin give (below 0).
        special_rolls_used=case((special_used, 0), else_=PlayerState.special_rolls_used),
        refresh_period=today,
    )


async def set_hunt(session: AsyncSession, guild_id: int, user_id: int, animal_id: int | None) -> None:
    """The animal a player hunts (/hunt), kept until changed. Doesn't commit."""
    await _ensure_player(session, guild_id, user_id)
    await _update_player(session, guild_id, user_id, hunt_animal_id=animal_id)


async def buy_fossil(session: AsyncSession, guild_id: int, user_id: int) -> PlayerStatus | None:
    """Buy today's fossil fragment (Cuirassés 3/3). None if it isn't unlocked,
    was bought today, the player can't afford it or already holds enough for a
    dinosaur. Doesn't commit."""
    if not (await owned_dino_bonus(session, guild_id, user_id)).fossils:
        return None
    today = _current_day()
    await _ensure_player(session, guild_id, user_id)
    return await _update_player(
        session, guild_id, user_id,
        PlayerState.fossil_period != today,
        PlayerState.points >= FOSSIL_PRICE,
        PlayerState.fossils < FOSSILS_PER_DINO,
        points=PlayerState.points - FOSSIL_PRICE,
        fossils=PlayerState.fossils + 1,
        fossil_period=today,
    )


async def add_fossils(session: AsyncSession, guild_id: int, user_id: int, count: int) -> None:
    """Fragments found in rolls (shop's FOSSIL_ROLL_CHANCE). Unlike the daily
    one bought, they can pile past FOSSILS_PER_DINO. Doesn't commit."""
    await _ensure_player(session, guild_id, user_id)
    await _update_player(session, guild_id, user_id, fossils=PlayerState.fossils + count)


@dataclass
class Hatch:
    """A dinosaur woken up from fragments, and how the shop changed the draw."""
    rescue: Rescue
    rerolled: list[Animal]  # the re-roll chain before the final animal
    wish_boosted: bool
    unwished: bool  # taken off the player's wishlist (wish_autoremove setting)
    # For its card, drawn like a roll's: the player's species and their
    # copies' appeal of this dinosaur (best first), both from before it.
    species: list[Animal] = field(default_factory=list)
    owned: list[int] = field(default_factory=list)


async def hatch_fossils(
    session: AsyncSession, guild_id: int, user_id: int, group_key: str | None, settings_guild_id: int | None = None
) -> Hatch | None:
    """Turn FOSSILS_PER_DINO fragments into a dinosaur of the chosen group
    (Cuirassés 3/3), or of any group (`group_key` None, for everyone else;
    always in a world past the first, whose dinosaurs have no group),
    drawn uniformly except the hunted one (/hunt, Théropodes 2/3), which weighs
    HUNT_WEIGHT, with an appeal rolled at the player's level. Never the
    Tyrannosaure. The shop's wishlist boost and re-roll apply as in a roll,
    among those dinosaurs only: no boost when none of them is wished. None if
    the player doesn't have the fragments. `settings_guild_id`: the real guild,
    where /settings live, when `guild_id` is another world's scope. Doesn't commit."""
    # The scope's world's dinosaurs: world 1's groups, or another world's own.
    world = await worlds.world_of(session, guild_id)
    if world == 1:
        names = [s for g in DINO_GROUPS if group_key is None or g.key == group_key for s in g.species]
    else:
        names = list(world_dinos(world))
    dinos = (
        await session.execute(
            select(Animal).where(
                worlds.animals_of(world), Animal.scientific_name.in_(names),
                Animal.rarity == DINO_TIER, ~Animal.boss,
            )
        )
    ).scalars().all()
    if not dinos:
        return None
    status = await _update_player(
        session, guild_id, user_id,
        PlayerState.fossils >= FOSSILS_PER_DINO,
        fossils=PlayerState.fossils - FOSSILS_PER_DINO,
    )
    if status is None:
        return None
    species = await rescued_species(session, guild_id, user_id)
    owned = {a.id for a in species}
    wished_ids = set(
        (await session.execute(select(Wish.animal_id).where(Wish.guild_id == guild_id, Wish.user_id == user_id))).scalars()
    )
    hunted_id = status.hunt_animal_id if status.dinos.hunt else None

    def pick(candidates: list[Animal]) -> Animal:
        weights = [HUNT_WEIGHT if a.id == hunted_id else 1 for a in candidates]
        return random.choices(candidates, weights=weights, k=1)[0]

    animal = pick(dinos)
    # Wishlist boost: a chance to take one of the player's wishes among the
    # dinosaurs that can come (only the chosen group's with Cuirassés 3/3).
    wished = [a for a in dinos if a.id in wished_ids]
    boosted = bool(wished) and random.random() * 100 < WISH_BOOST_CHANCE[status.wish_boost_level]
    if boosted:
        animal = random.choice(wished)
    # Re-roll: a dinosaur already owned may be swapped for another of the
    # same choice, again while it lands on owned ones, never one already seen
    # in the chain nor away from a wished one (wished for a better aura).
    rerolled: list[Animal] = []
    chance = REROLL_CHANCE[status.reroll_level]
    while chance and animal.id in owned and animal.id not in wished_ids and random.random() * 100 < chance:
        seen = {animal.id, *(a.id for a in rerolled)}
        others = [a for a in dinos if a.id not in seen]
        if not others:
            break
        rerolled.append(animal)
        animal = pick(others)
    copies = list(
        (
            await session.execute(
                select(Rescue.appeal).where(
                    Rescue.guild_id == guild_id, Rescue.user_id == user_id, Rescue.animal_id == animal.id
                ).order_by(Rescue.appeal.desc())
            )
        ).scalars()
    )
    # A new species can complete a collection or a dinosaur bonus.
    await bank_reserve(session, guild_id, user_id)
    rescue = Rescue(guild_id=guild_id, user_id=user_id, animal=animal, appeal=roll_appeal(status.appeal_level))
    session.add(rescue)
    # Like a rescue, it leaves the wishlist unless the player's settings keep it.
    unwished = False
    prefs = await get_settings(session, settings_guild_id or guild_id, user_id)
    if animal.id in wished_ids and prefs["wish_autoremove"] == "on":
        await session.execute(
            delete(Wish).where(Wish.guild_id == guild_id, Wish.user_id == user_id, Wish.animal_id == animal.id)
        )
        unwished = True
    return Hatch(rescue, rerolled, boosted, unwished, species, copies)


@dataclass(frozen=True)
class TradeSide:
    """What one player hands over in a trade: up to MAX_TRADE_ANIMALS rescues,
    or none (a gift from the other side)."""
    user_id: int
    rescue_ids: tuple[int, ...] = ()


@dataclass
class TradeResult:
    # None on success, else why it failed ("reserve": the animal is in its
    # owner's reserve, "away": on an adventure, "moved": it isn't theirs
    # anymore, "limit": no trade left today) and whose side failed. The caller must not commit a failed trade.
    failure: str | None = None
    failed_user_id: int | None = None
    # user id → collections gained or lost by this trade.
    unlocked: dict[int, list[Collection]] = field(default_factory=dict)
    lost: dict[int, list[Collection]] = field(default_factory=dict)
    milestones_unlocked: dict[int, list[Milestone]] = field(default_factory=dict)
    milestones_lost: dict[int, list[Milestone]] = field(default_factory=dict)
    # Dinosaur perks coming (from the dinosaurs received, active after
    # DINO_TRADE_DELAY) or lost at once (lines from perk_changes), and the totems
    # taken out because a Sauropode traded away took a totem slot with it.
    dino_gained: dict[int, list[str]] = field(default_factory=dict)
    dino_lost: dict[int, list[str]] = field(default_factory=dict)
    totems_removed: dict[int, list[str]] = field(default_factory=dict)
    worlds_unlocked: dict[int, int] = field(default_factory=dict)


async def _give_rescue(session: AsyncSession, guild_id: int, rescue_id: int, from_id: int, to_id: int,
                       *, worlds_unlocked: dict[int, int] | None = None) -> str | None:
    """Hand a rescue over; returns the failure reason, if any. The date becomes
    the transfer's, as /reserve shows when the owner got the animal."""
    result = await session.execute(
        update(Rescue)
        .where(Rescue.id == rescue_id, Rescue.guild_id == guild_id, Rescue.user_id == from_id, ~Rescue.in_reserve,
               Rescue.away_until <= int(time.time()))
        # Out of the giver's fight team (bot/combat.py), it doesn't join the receiver's.
        .values(user_id=to_id, rescued_at=datetime.utcnow(), traded_at=datetime.utcnow(), team=0)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 1:
        # Its items stay with the giver, back in their bag (bot/items.py).
        await session.execute(unequip_rescue(rescue_id))
        name = await session.scalar(
            select(Animal.scientific_name).join(Rescue, Rescue.animal_id == Animal.id)
            .where(Rescue.id == rescue_id)
        )
        # Also preserve a legacy owner's unlock if they never ran !world.
        for user_id in (from_id, to_id):
            gained = await worlds.record_key_acquisition(session, guild_id, user_id, name)
            if gained is not None and worlds_unlocked is not None:
                worlds_unlocked[user_id] = gained
        return None
    kept = (await session.execute(
        select(Rescue.in_reserve, Rescue.away_until)
        .where(Rescue.id == rescue_id, Rescue.guild_id == guild_id, Rescue.user_id == from_id)
    )).one_or_none()
    return "moved" if kept is None else "reserve" if kept.in_reserve else "away"


async def _consume_trade(session: AsyncSession, guild_id: int, user_id: int) -> bool:
    """Use one of today's trades; False if none left. Doesn't commit."""
    period = _current_trade_period()
    return await _update_player(
        session, guild_id, user_id,
        or_(PlayerState.trades_period != period, PlayerState.trades_used < MAX_TRADES_PER_DAY),
        trades_used=case((PlayerState.trades_period == period, PlayerState.trades_used + 1), else_=1),
        trades_period=period,
    ) is not None


async def execute_trade(session: AsyncSession, guild_id: int, a: TradeSide, b: TradeSide) -> TradeResult:
    """Swap what each side hands over, all or nothing. Doesn't commit: commit
    only if `failure` is None, closing the session otherwise rolls it all back."""
    # A trade can complete or break collections, which changes reserve income:
    # pay what was earned at the old rate first. These writes also take SQLite's
    # write lock, so nothing can change between here and the commit.
    species_before = {}
    dinos_before = {}
    for side in (a, b):
        await bank_reserve(session, guild_id, side.user_id)
        species_before[side.user_id] = await rescued_species(session, guild_id, side.user_id)
        dinos_before[side.user_id] = await active_dinos(session, guild_id, side.user_id)

    for side in (a, b):
        if not await _consume_trade(session, guild_id, side.user_id):
            return TradeResult(failure="limit", failed_user_id=side.user_id)
    result = TradeResult()
    for side, other in ((a, b), (b, a)):
        for rescue_id in side.rescue_ids:
            reason = await _give_rescue(session, guild_id, rescue_id, side.user_id, other.user_id,
                                        worlds_unlocked=result.worlds_unlocked)
            if reason:
                return TradeResult(failure=reason, failed_user_id=side.user_id)

    pool = await worlds.pool(session, guild_id)
    for side in (a, b):
        species_after = await rescued_species(session, guild_id, side.user_id)
        done_before = completed(species_before[side.user_id])
        done_after = completed(species_after)
        result.unlocked[side.user_id] = [x for x in done_after if x not in done_before]
        result.lost[side.user_id] = [x for x in done_before if x not in done_after]
        reached_before = milestones.completed(species_before[side.user_id], pool)
        reached_after = milestones.completed(species_after, pool)
        result.milestones_unlocked[side.user_id] = [x for x in reached_after if x not in reached_before]
        result.milestones_lost[side.user_id] = [x for x in reached_before if x not in reached_after]
        # Dinosaurs received wake up DINO_TRADE_DELAY later: nothing is
        # gained now, what they'll give is announced as coming.
        dinos_after = await active_dinos(session, guild_id, side.user_id)
        _, lost = perk_changes(dinos_before[side.user_id], dinos_after)
        coming, _ = perk_changes(dinos_after, [*dinos_after, *(x for x in species_after if x.rarity == DINO_TIER)])
        result.dino_gained[side.user_id] = coming
        result.dino_lost[side.user_id] = lost
        # Already banked above, at this same moment: no income is lost or doubled.
        result.totems_removed[side.user_id] = await trim_totems(session, guild_id, side.user_id)
    return result


async def prestige(session: AsyncSession, guild_id: int, user_id: int, from_level: int) -> PlayerStatus | None:
    """Shelved: /prestige isn't loaded anymore, kept in case it comes back.
    Move up one prestige level: wipes points, upgrades (except reserve places)
    and every animal outside the reserve. Keeps the reserve, bonus rolls/claims,
    wishes and the roll, claim and trade counters. Income not collected yet is
    lost, and the kept animals start earning from now. None if the required milestone isn't complete or the player isn't
    at `from_level` anymore (e.g. a double click). Doesn't commit."""
    milestone = milestones.required_milestone(from_level)
    if milestone is None:
        return None
    await _ensure_player(session, guild_id, user_id)
    species = await rescued_species(session, guild_id, user_id)
    pool = await worlds.pool(session, guild_id)
    if milestone not in milestones.completed(species, pool):
        return None
    status = await _update_player(
        session, guild_id, user_id,
        PlayerState.prestige_level == from_level,
        prestige_level=from_level + 1,
        points=0,
        peak_points=0,
        extra_rolls=0,
        luck_level=0,
        claim_slots=0,
        appeal_level=0,
        reserve_anchor=int(time.time()),
        reserve_remainder=0,
        reserve_elapsed=0,
    )
    if status is None:
        return None
    await session.execute(
        delete(Rescue).where(Rescue.guild_id == guild_id, Rescue.user_id == user_id, ~Rescue.in_reserve)
    )
    return status
