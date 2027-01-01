from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Animal(Base):
    __tablename__ = "animals"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    scientific_name: Mapped[str] = mapped_column(String(100))
    rarity: Mapped[str] = mapped_column(String(20))
    # Lead section of the French Wikipedia article (up to a few thousand chars).
    description: Mapped[str] = mapped_column(Text, default="")
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    wiki_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # IUCN Red List category code (LC, NT, VU, EN, CR, EW, EX, DD), from Wikidata.
    iucn_status: Mapped[str | None] = mapped_column(String(2), nullable=True)
    # Scientific names of the animal's families, orders and classes (several
    # when Wikidata lists competing classifications), as "|Felidae|Carnivora|
    # Mammalia|". Collections (species_collections.py) match groups against it.
    taxa: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The world it belongs to (bot/worlds.py): it's only rolled, listed or
    # counted there.
    world: Mapped[int] = mapped_column(default=1, server_default="1")
    # In worlds past the first, whether it's a zone's boss (bot/zones.py), which
    # can't be rolled or obtained. (An old unused `trait` column may linger.)
    boss: Mapped[bool] = mapped_column(default=False, server_default="0")


class Rescue(Base):
    """One row per rescue. The same animal can be rescued any number of
    times, by different players or the same one, so there's no unique key."""

    __tablename__ = "rescues"

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    animal_id: Mapped[int] = mapped_column(ForeignKey("animals.id"))
    rescued_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Appeal (1-5 stars), rolled with each roll, so two rescues of the same
    # animal can differ. With the rarity, it sets what the animal earns in the
    # reserve (see economy.py). 0 means not rolled yet: init_db rolls one for
    # rescues made before the reserve existed.
    appeal: Mapped[int] = mapped_column(server_default="0")
    in_reserve: Mapped[bool] = mapped_column(default=False, server_default="0")
    # When it last changed owner by trade (naive UTC), None if never. A
    # dinosaur received by trade gives its perks DINO_TRADE_DELAY later.
    traded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # (Combat stats are computed, bot/stats.py: the old unused columns hp, attack, defense,
    # dodge, crit, speed and attack_speed may linger in existing DBs.)
    # Fight team (bot/combat.py): 0 not in it, 1 front row, 2 back row.
    team: Mapped[int] = mapped_column(default=0, server_default="0")
    # Copies of the same creature it has absorbed (bot/ranks.py), which give
    # its rank (stats.rank_of), and the score they were worth.
    absorbed: Mapped[int] = mapped_column(default=0, server_default="0")
    absorbed_score: Mapped[int] = mapped_column(default=0, server_default="0")
    # Away on an adventure (bot/adventures.py) until then (a timestamp).
    away_until: Mapped[int] = mapped_column(default=0, server_default="0")

    animal: Mapped[Animal] = relationship()


class Roll(Base):
    """One row per roll, rescued or not, kept for statistics (how lucky a
    player really is). The odds settings are copied at roll time, since the
    player's upgrades and the pool's rarities change afterwards."""

    __tablename__ = "rolls"
    # The dinosaur pity reads one player's rolls on every roll command, and
    # this table only ever grows.
    __table_args__ = (Index("ix_rolls_player", "guild_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    animal_id: Mapped[int] = mapped_column(ForeignKey("animals.id"))
    rarity: Mapped[str] = mapped_column(String(20))
    appeal: Mapped[int] = mapped_column()
    luck_level: Mapped[int] = mapped_column()
    appeal_level: Mapped[int] = mapped_column()
    # The special roll (/rescue <groupe>): the milestone's label, else None.
    special: Mapped[str | None] = mapped_column(String(100), nullable=True)
    rolled_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Wish(Base):
    """An animal a player wants: they're pinged when someone else rolls it.
    Kept after a rescue, since a copy with a better appeal is still worth it."""

    __tablename__ = "wishes"
    __table_args__ = (UniqueConstraint("guild_id", "user_id", "animal_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    animal_id: Mapped[int] = mapped_column(ForeignKey("animals.id"))

    animal: Mapped[Animal] = relationship()


class CollectionWish(Base):
    """A collection a player wants to fill: they're pinged when someone else
    rolls one of its species that they don't own yet."""

    __tablename__ = "collection_wishes"
    __table_args__ = (UniqueConstraint("guild_id", "user_id", "collection"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    # Collection.label: collections live in code, not in a table, so renaming
    # one among the world's collections orphans its wishes (they're then just ignored).
    collection: Mapped[str] = mapped_column(String(100))


class PlayerState(Base):
    """Per-player, per-guild state: currency, roll/claim counters, shop upgrades."""

    __tablename__ = "player_states"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    points: Mapped[int] = mapped_column(default=0)
    # Highest balance ever reached: shop upgrades unlock (become visible) once
    # it covers their first level, and stay unlocked after spending.
    peak_points: Mapped[int] = mapped_column(default=0, server_default="0")
    # Rolls used during rolls_period (a reset-window index, see economy.py).
    # When the period moves on, the count is treated as 0.
    rolls_used: Mapped[int] = mapped_column(default=0, server_default="0")
    rolls_period: Mapped[int] = mapped_column(default=0, server_default="0")
    # Claims regenerate one per CLAIM_REGEN_SECONDS, on the clock tick, up to a
    # cap. Stored as a single anchor time:
    # available = (last tick - claims_anchor) // regen, capped.
    # 0 (the default) means a full stock. See consume_claim in economy.py.
    claims_anchor: Mapped[int] = mapped_column(default=0, server_default="0")
    # Extra rolls/claims handed out (e.g. /admin give): spent only once the
    # regular ones run out, never expire, no cap.
    bonus_rolls: Mapped[int] = mapped_column(default=0, server_default="0")
    bonus_claims: Mapped[int] = mapped_column(default=0, server_default="0")
    # Shop upgrades, stored as levels/bonuses over the defaults, so changing a
    # default (BASE_ROLLS, RARITY_ODDS...) still applies to every player.
    extra_rolls: Mapped[int] = mapped_column(default=0, server_default="0")
    luck_level: Mapped[int] = mapped_column(default=0, server_default="0")
    claim_slots: Mapped[int] = mapped_column(default=0, server_default="0")
    reserve_slots: Mapped[int] = mapped_column(default=0, server_default="0")
    appeal_level: Mapped[int] = mapped_column(default=0, server_default="0")
    # Reserve income is counted up to reserve_anchor (a timestamp) and banked
    # in reserve_remainder, in point-seconds (/3600), until /totem view or
    # /shop pays it out (the fraction of a point stays banked).
    # reserve_elapsed: seconds of production counted since that last payout,
    # capped at RESERVE_CAP_SECONDS.
    reserve_anchor: Mapped[int] = mapped_column(default=0, server_default="0")
    reserve_remainder: Mapped[int] = mapped_column(default=0, server_default="0")
    reserve_elapsed: Mapped[int] = mapped_column(default=0, server_default="0")
    # Trades used during trades_period (a day index, see economy.py), counted
    # like rolls_used.
    trades_used: Mapped[int] = mapped_column(default=0, server_default="0")
    trades_period: Mapped[int] = mapped_column(default=0, server_default="0")
    # How many times the player prestiged; also picks the next required milestone.
    prestige_level: Mapped[int] = mapped_column(default=0, server_default="0")
    # Special rolls (/rescue <groupe>): special_roll is the shop level, the
    # number of them per day. special_rolls_used counts today's, like
    # rolls_used: special_roll_period is the day index (see economy.py) of the
    # last use, 0 for never.
    special_roll: Mapped[int] = mapped_column(default=0, server_default="0")
    special_roll_period: Mapped[int] = mapped_column(default=0, server_default="0")
    # server_default 1: rows from when there was one special roll a day and
    # no counter already used it if special_roll_period is today. Elsewhere the
    # count is ignored, since the period isn't today.
    special_rolls_used: Mapped[int] = mapped_column(default=0, server_default="1")
    # Multi-roll (/rescue <n>) was a 50 000 shop unlock; it's free now. Only
    # read by init_db to refund it, then set back to 0 (see bot/db.py).
    multi_roll: Mapped[int] = mapped_column(default=0, server_default="0")
    # Dinosaur perks (bot/dinosaurs.py). The animal hunted with /hunt
    # (Théropodes 2/3), kept until changed; no foreign key, an id that's gone
    # from the pool just matches nothing.
    hunt_animal_id: Mapped[int | None] = mapped_column(nullable=True)
    # Day index (like special_roll_period) of the last /refresh (Cuirassés 2/3).
    refresh_period: Mapped[int] = mapped_column(default=0, server_default="0")
    # Fossil fragments held, and the day the last one was bought (Cuirassés 3/3).
    fossils: Mapped[int] = mapped_column(default=0, server_default="0")
    fossil_period: Mapped[int] = mapped_column(default=0, server_default="0")
    # Shop level of the re-roll (REROLL_CHANCE in economy.py): an animal
    # already owned may be swapped for another of its tier.
    reroll_level: Mapped[int] = mapped_column(default=0, server_default="0")
    # Shop level of the wishlist boost (WISH_BOOST_CHANCE in economy.py).
    wish_boost_level: Mapped[int] = mapped_column(default=0, server_default="0")
    # Every berry ever earned (rolls, totems, perks), for /top; not what
    # /admin give hands out. Rows from before it existed are backfilled by
    # init_db from the balance plus everything spent (_backfill_total_earned).
    total_earned: Mapped[int] = mapped_column(default=0, server_default="0")
    # The fights of world 2 (bot/zones.py): the last level won, and the
    # rewarded wins on levels already won, on replay_day (date ordinal, in Belgium).
    zone_level: Mapped[int] = mapped_column(default=0, server_default="0")
    replay_wins: Mapped[int] = mapped_column(default=0, server_default="0")
    replay_day: Mapped[int] = mapped_column(default=0, server_default="0")
    # Defeats on the next level on zone_loss_day (same days), back to 0 once it's won.
    zone_losses: Mapped[int] = mapped_column(default=0, server_default="0")
    zone_loss_day: Mapped[int] = mapped_column(default=0, server_default="0")
    # Shop level of the fragments found in rolls (FOSSIL_ROLL_CHANCE).
    fossil_roll_level: Mapped[int] = mapped_column(default=0, server_default="0")


class Adventure(Base):
    """A player's last adventure (bot/adventures.py), one row each. What the
    return holds is settled at the departure."""

    __tablename__ = "adventures"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # Goes up with each departure: a click from an older screen is told apart.
    number: Mapped[int] = mapped_column(default=0)
    land: Mapped[str] = mapped_column(String(20))  # a key of bestiary.HABITATS
    hours: Mapped[int] = mapped_column()
    started_at: Mapped[int] = mapped_column()
    ends_at: Mapped[int] = mapped_column()
    group: Mapped[str] = mapped_column(String(200))  # rescue ids, "12,15"
    hero: Mapped[str] = mapped_column(String(100))  # the creature the event talks about
    power: Mapped[int] = mapped_column()
    pay: Mapped[int] = mapped_column()  # the loot before the event
    tale: Mapped[int] = mapped_column()  # its place in adventures.TALES[land]
    difficulty: Mapped[int] = mapped_column()  # points added to the chances
    # The creature met, if any, and whether it was rescued.
    encounter_id: Mapped[int | None] = mapped_column(nullable=True)
    encounter_appeal: Mapped[int] = mapped_column(default=0)
    encounter_saved: Mapped[bool] = mapped_column(default=False)
    # "" until the event is answered, then "safe", "won", "lost", or "recalled".
    choice: Mapped[str] = mapped_column(String(10), default="")
    paid: Mapped[int] = mapped_column(default=0)


class PlayerSettings(Base):
    """A player's /settings (bot/settings.py), per guild. Its own table rather
    than PlayerState columns: /admin reset deletes the PlayerState row, and
    shouldn't take the player's preferences with it. Rows are created on the
    first change; no row means every default."""

    __tablename__ = "player_settings"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # How a wished animal / a wished collection's species rolled by someone
    # else is notified: "ping", "dm" or "off".
    wish_notify: Mapped[str] = mapped_column(String(10), default="ping", server_default="ping")
    collection_notify: Mapped[str] = mapped_column(String(10), default="ping", server_default="ping")
    # Rolls done by /rescue (/rc) without a number.
    default_rolls: Mapped[int] = mapped_column(default=1, server_default="1")
    # How a multi-roll is shown: "compact" cards, "full" cards, or a "table".
    multi_display: Mapped[str] = mapped_column(String(10), default="compact", server_default="compact")
    # Gifts received (a trade where the player gives nothing): "ask", "accept"
    # (done at once) or "refuse".
    gifts: Mapped[str] = mapped_column(String(10), default="ask", server_default="ask")
    # A wished animal the player rescues: "on" takes it off their wishlist,
    # "off" keeps it (to hunt a better aura).
    wish_autoremove: Mapped[str] = mapped_column(String(10), default="on", server_default="on")


class PlayerWorld(Base):
    """Which world a player is in (bot/worlds.py), per guild, and the last one
    they've unlocked. No row means world 1, nothing else unlocked."""

    __tablename__ = "player_worlds"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    current: Mapped[int] = mapped_column(default=1, server_default="1")
    unlocked: Mapped[int] = mapped_column(default=1, server_default="1")
    # The last world whose guide they were shown, on their first visit.
    visited: Mapped[int] = mapped_column(default=1, server_default="1")


class WorldScope(Base):
    """The id standing in for a guild in every per-guild table, for one world
    of it past the first (bot/worlds.py): the scope is -id, so it never meets
    a real (positive) guild id. World 1 uses the guild id itself."""

    __tablename__ = "world_scopes"
    __table_args__ = (UniqueConstraint("guild_id", "world"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    world: Mapped[int] = mapped_column()


class Item(Base):
    """An item a player owns (bot/items.py), per scope, won in fights (bot/zones.py).
    `rescue_id` is the copy it's equipped on (ITEMS_PER_ANIMAL at most),
    None while it's in the bag; a trade of the copy puts it back in the bag."""

    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)  # scope
    user_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(20))  # a key of items.ITEMS
    rarity: Mapped[str] = mapped_column(String(20))  # the kind's (items.ITEMS)
    # The Coffret de Mimic's ability (a creature's name, a key of abilities.POWERS),
    # drawn when it drops. (An old unused `trait` column may linger.)
    ability: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rescue_id: Mapped[int | None] = mapped_column(ForeignKey("rescues.id"), nullable=True, index=True)
    obtained_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
