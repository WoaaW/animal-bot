"""Worlds: a secret beyond the Tyrannosaure. Owning a world's key species
(the T-rex in world 1) unlocks the next one, with its own animals, and a
player moves between the worlds they've unlocked with the prefix-only
`!world` command (left out of /help, /tutorial and the patch notes).

Each world of a guild is a separate game: berries, rolls, claims, shop,
reserve, totems, wishes, trades and rankings. Rather than adding a world to
every per-guild table, the code keys them by a *scope* standing in for the
guild id: the guild id itself for world 1, and -WorldScope.id for the others
(real guild ids are positive, so they never collide). Commands take the
invoker's scope (`scope`) where they used ctx.guild.id, so players in two
different worlds never see or touch each other's data. Per-player settings
stay on the real guild: they're about the player, not a world.
"""

from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert

from .models import Animal, PlayerWorld, Rescue, WorldScope


@dataclass(frozen=True)
class World:
    number: int
    name: str
    emoji: str
    # Scientific name of the species whose owner, in this world, unlocks the
    # next one; None for the last world.
    key: str | None


WORLDS = (
    World(1, "Le monde d'aujourd'hui", "🌍", "Tyrannosaurus rex"),
    World(2, "Les Sept Contrées", "🗺️", None),
)
WORLD = {w.number: w for w in WORLDS}


@dataclass(frozen=True)
class Kind:
    """What the players call a world's animals, in the forms the texts shared
    by the worlds need. `e` makes an adjective or participle agree."""
    one: str
    the: str
    this: str
    none: str
    many: str
    it: str
    e: str


KINDS = {
    1: Kind("un animal", "l'animal", "cet animal", "aucun animal", "animaux", "le", ""),
    2: Kind("une créature", "la créature", "cette créature", "aucune créature", "créatures", "la", "e"),
}


def kind_in(scope: int) -> Kind:
    """The words of a scope, the guild's id in world 1 and negative past it."""
    return KINDS[1 if scope > 0 else 2]


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


# Caches: a scope never changes, and only !world moves a player (it updates
# _current), so both can live in memory for the bot's lifetime.
_scopes: dict[tuple[int, int], int] = {}  # (guild id, world) → scope
_worlds: dict[int, int] = {}  # scope → world
_current: dict[tuple[int, int], int] = {}  # (guild id, user id) → world


async def scope_for_world(session, guild_id: int, world: int) -> int:
    """The scope of a guild's world, created the first time. Commits it."""
    if world == 1:
        return guild_id
    key = (guild_id, world)
    if key not in _scopes:
        stmt = select(WorldScope.id).where(WorldScope.guild_id == guild_id, WorldScope.world == world)
        row_id = await session.scalar(stmt)
        if row_id is None:
            await session.execute(insert(WorldScope).values(guild_id=guild_id, world=world).on_conflict_do_nothing())
            await session.commit()
            row_id = await session.scalar(stmt)
        _scopes[key] = -row_id
        _worlds[-row_id] = world
    return _scopes[key]


async def world_of(session, scope: int) -> int:
    """The world a scope belongs to."""
    if scope > 0:
        return 1
    if scope not in _worlds:
        _worlds[scope] = await session.scalar(select(WorldScope.world).where(WorldScope.id == -scope))
    return _worlds[scope]


async def current_world(session, guild_id: int, user_id: int) -> int:
    key = (guild_id, user_id)
    if key not in _current:
        world = await session.scalar(
            select(PlayerWorld.current).where(PlayerWorld.guild_id == guild_id, PlayerWorld.user_id == user_id)
        )
        _current[key] = world or 1
    return _current[key]


async def player_scope(session, guild_id: int, user_id: int) -> int:
    """The scope of the world a player is in: what their commands use in
    place of the guild id."""
    return await scope_for_world(session, guild_id, await current_world(session, guild_id, user_id))


async def scope(guild_id: int, user_id: int) -> int:
    """player_scope with its own session, for commands and callbacks."""
    from .db import SessionLocal

    async with SessionLocal() as session:
        return await player_scope(session, guild_id, user_id)


async def player_world(guild_id: int, user_id: int) -> int:
    """current_world with its own session, for commands and autocompletes."""
    from .db import SessionLocal

    async with SessionLocal() as session:
        return await current_world(session, guild_id, user_id)


def animals_of(world: int):
    """The condition keeping a query of animals to one world."""
    return Animal.world == world


async def record_key_acquisition(session, scope: int, user_id: int, scientific_name: str) -> int | None:
    """Persist a key unlock without committing; return the newly unlocked world only once."""
    world = WORLD.get(await world_of(session, scope))
    if world is None or world.key != scientific_name or world.number >= len(WORLDS):
        return
    guild_id = scope if scope > 0 else await session.scalar(
        select(WorldScope.guild_id).where(WorldScope.id == -scope)
    )
    if guild_id is None:
        return
    unlocked = world.number + 1
    return await session.scalar(
        insert(PlayerWorld).values(guild_id=guild_id, user_id=user_id, current=1, unlocked=unlocked)
        .on_conflict_do_update(
            index_elements=["guild_id", "user_id"],
            set_={"unlocked": unlocked},
            where=PlayerWorld.unlocked < unlocked,
        ).returning(PlayerWorld.unlocked)
    )


async def unlocked_worlds(session, guild_id: int, user_id: int, *, newly_unlocked: list[int] | None = None) -> int:
    """The last world a player has unlocked, checking the keys: owning a
    world's key species unlocks the next one for good (stored, so trading
    the key away later doesn't lock it again). Commits a new unlock."""
    row = await session.scalar(
        select(PlayerWorld).where(PlayerWorld.guild_id == guild_id, PlayerWorld.user_id == user_id)
    )
    unlocked = row.unlocked if row else 1
    while unlocked < len(WORLDS) and WORLD[unlocked].key:
        key_scope = await scope_for_world(session, guild_id, unlocked)
        owns_key = await session.scalar(
            select(Rescue.id)
            .join(Animal, Animal.id == Rescue.animal_id)
            .where(
                Rescue.guild_id == key_scope, Rescue.user_id == user_id,
                Animal.scientific_name == WORLD[unlocked].key,
            )
            .limit(1)
        )
        if owns_key is None:
            break
        unlocked += 1
    if unlocked != (row.unlocked if row else 1):
        gained = await session.scalar(
            insert(PlayerWorld)
            .values(guild_id=guild_id, user_id=user_id, current=row.current if row else 1, unlocked=unlocked)
            .on_conflict_do_update(index_elements=["guild_id", "user_id"], set_={"unlocked": unlocked},
                                   where=PlayerWorld.unlocked < unlocked)
            .returning(PlayerWorld.unlocked)
        )
        await session.commit()
        if gained is not None and newly_unlocked is not None:
            newly_unlocked.append(gained)
    return unlocked


async def move_to(session, guild_id: int, user_id: int, world: int) -> bool:
    """Put a player in a world (already checked as unlocked); True the first
    time they enter it. Commits."""
    await session.execute(
        insert(PlayerWorld)
        .values(guild_id=guild_id, user_id=user_id, current=world)
        .on_conflict_do_update(index_elements=["guild_id", "user_id"], set_={"current": world})
    )
    first = await session.execute(
        update(PlayerWorld)
        .where(PlayerWorld.guild_id == guild_id, PlayerWorld.user_id == user_id, PlayerWorld.visited < world)
        .values(visited=world)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    _current[(guild_id, user_id)] = world
    return first.rowcount == 1


async def pool(session, scope: int | None) -> list[Animal]:
    """Every animal of a scope's world (world 1 without a scope)."""
    world = await world_of(session, scope) if scope is not None else 1
    return list((await session.execute(select(Animal).where(animals_of(world)))).scalars())
