from sqlalchemy import UniqueConstraint, func, inspect, or_, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .config import DATABASE_URL
from .dinosaurs import FOSSIL_PRICE
from .economy import MAX_APPEAL_LEVEL, UPGRADES, roll_appeal, upgrade_price
from .models import Animal, Base, PlayerState, Rescue
from .stats import STATS_WORLD, roll_stats

# What the multi-roll cost when it was a shop unlock (refunded, it's free now).
MULTI_ROLL_REFUND = 50000

engine = create_async_engine(DATABASE_URL)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


def _add_missing_columns(conn) -> None:
    # create_all only creates missing tables, so columns added to an existing
    # model would never reach an existing bot.db. Add them here; a new
    # NOT NULL column needs a server_default for this to work.
    inspector = inspect(conn)
    for table in Base.metadata.sorted_tables:
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing:
                continue
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {column.name} {column.type.compile(conn.dialect)}"
            if column.server_default is not None:
                ddl += f" NOT NULL DEFAULT '{column.server_default.arg}'"
            conn.exec_driver_sql(ddl)


def _update_indexes(conn) -> None:
    # Like columns, create_all doesn't add a new index to an existing table.
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            index.create(conn, checkfirst=True)
    # Replaced by ix_rolls_player, which starts with the same column.
    conn.exec_driver_sql("DROP INDEX IF EXISTS ix_rolls_guild_id")


def _drop_removed_unique_constraints(conn) -> None:
    # SQLite can't ALTER a constraint away, so a table still carrying a unique
    # constraint the model dropped (e.g. rescues' old one-rescuer-per-animal
    # rule) is rebuilt: renamed, recreated from the model, rows copied over.
    inspector = inspect(conn)
    for table in Base.metadata.sorted_tables:
        wanted = {
            frozenset(c.name for c in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        existing = inspector.get_unique_constraints(table.name)
        if all(frozenset(uc["column_names"]) in wanted for uc in existing):
            continue
        columns = ", ".join(
            c["name"] for c in inspector.get_columns(table.name) if c["name"] in table.columns
        )
        conn.exec_driver_sql(f"ALTER TABLE {table.name} RENAME TO {table.name}_old")
        table.create(conn)
        conn.exec_driver_sql(f"INSERT INTO {table.name} ({columns}) SELECT {columns} FROM {table.name}_old")
        conn.exec_driver_sql(f"DROP TABLE {table.name}_old")


def _roll_missing_appeal(conn) -> None:
    # Rescues made before the reserve existed have no appeal (0): roll one
    # now, with the same odds as a fresh roll.
    for rescue_id in conn.execute(select(Rescue.id).where(Rescue.appeal == 0)).scalars().all():
        conn.execute(update(Rescue).where(Rescue.id == rescue_id).values(appeal=roll_appeal()))


def _roll_missing_stats(conn) -> None:
    # Copies of worlds with combat stats (bot/stats.py) made before them, or
    # before their appeal was rolled, have none (hp 0); dodge 0 means stats
    # from before dodge replaced speed. Draw them all now. After
    # _roll_missing_appeal, since they depend on the appeal.
    rows = conn.execute(
        select(Rescue.id, Rescue.appeal, Animal.rarity, Animal.scientific_name, Animal.taxa, Animal.world)
        .join(Animal, Animal.id == Rescue.animal_id)
        .where(or_(Rescue.hp == 0, Rescue.dodge == 0), Animal.world >= STATS_WORLD)
    ).all()
    for row in rows:
        conn.execute(update(Rescue).where(Rescue.id == row.id).values(**roll_stats(row, row.appeal)))
    # Crit and speed came later: draw just those, the others stay.
    rows = conn.execute(
        select(Rescue.id, Rescue.appeal, Animal.rarity, Animal.scientific_name, Animal.taxa, Animal.world)
        .join(Animal, Animal.id == Rescue.animal_id)
        .where(Rescue.attack_speed == 0, Animal.world >= STATS_WORLD)
    ).all()
    for row in rows:
        conn.execute(
            update(Rescue).where(Rescue.id == row.id).values(**roll_stats(row, row.appeal, ("crit", "attack_speed")))
        )


def _refund_multi_roll(conn) -> None:
    # The multi-roll was bought in the shop before it became free: give the
    # berries back. Resetting the flag in the same UPDATE makes it run once.
    conn.execute(
        update(PlayerState)
        .where(PlayerState.multi_roll > 0)
        .values(points=PlayerState.points + MULTI_ROLL_REFUND * PlayerState.multi_roll, multi_roll=0)
    )


def _refund_appeal_over_cap(conn) -> None:
    # The appeal upgrade got capped at MAX_APPEAL_LEVEL: levels bought past it
    # are paid back and taken away. Nothing left above the cap afterwards, so
    # it only acts once. Before _backfill_total_earned, which counts spending.
    rows = conn.execute(
        select(PlayerState.guild_id, PlayerState.user_id, PlayerState.appeal_level).where(
            PlayerState.appeal_level > MAX_APPEAL_LEVEL
        )
    ).all()
    for guild_id, user_id, level in rows:
        refund = sum(upgrade_price("appeal", n) for n in range(MAX_APPEAL_LEVEL, level))
        conn.execute(
            update(PlayerState)
            .where(PlayerState.guild_id == guild_id, PlayerState.user_id == user_id)
            .values(
                appeal_level=MAX_APPEAL_LEVEL,
                points=PlayerState.points + refund,
                peak_points=func.max(PlayerState.peak_points, PlayerState.points + refund),
            )
        )


def _backfill_total_earned(conn) -> None:
    # total_earned came late: estimate it, for rows still at 0, as the
    # balance plus everything spent (every shop level bought and the fossil
    # fragments held). A player who truly earned nothing stays at 0.
    columns = {key: column for key, (column, *_rest) in UPGRADES.items()}
    rows = conn.execute(
        select(PlayerState.guild_id, PlayerState.user_id, PlayerState.points, PlayerState.fossils,
               *columns.values()).where(PlayerState.total_earned == 0)
    ).all()
    for row in rows:
        spent = sum(
            upgrade_price(key, level)
            for key, column in columns.items()
            for level in range(getattr(row, column.key) or 0)
        )
        total = row.points + spent + (row.fossils or 0) * FOSSIL_PRICE
        if total:
            conn.execute(
                update(PlayerState)
                .where(PlayerState.guild_id == row.guild_id, PlayerState.user_id == row.user_id)
                .values(total_earned=total)
            )


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_drop_removed_unique_constraints)
        await conn.run_sync(_add_missing_columns)
        await conn.run_sync(_update_indexes)
        await conn.run_sync(_roll_missing_appeal)
        await conn.run_sync(_roll_missing_stats)
        await conn.run_sync(_refund_multi_roll)
        await conn.run_sync(_refund_appeal_over_cap)
        await conn.run_sync(_backfill_total_earned)
