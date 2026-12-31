"""A player's fight team (`Rescue.team`: 0, FRONT or BACK), for !team and the
fights (bot/cogs/fights.py).

Whether an animal fits depends on the whole team, so every change goes
through `lock` first: it takes SQLite's write lock before anything is read,
and what was read then stays true until the commit, whatever other commands
or trades run meanwhile. Commit or roll back before sending anything to
Discord: every other write of the bot waits for that lock."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select, update

from .combat import BACK, FRONT, MAX_BACK, team_slots
from .economy import _ensure_player, get_status
from .items import ITEMS_PER_ANIMAL, equipped_on
from .models import Animal, Item, Rescue
from .stats import power, profile_of, stat_of

TANKS = {"armored", "colossus"}  # profiles placed in front by default

Team = list[tuple[Rescue, Animal]]


async def lock(session, scope: int, user_id: int) -> None:
    """Take the write lock until the session commits or rolls back. An insert
    takes it even when the player's row already exists."""
    await _ensure_player(session, scope, user_id)


async def _copies(session, scope: int, user_id: int, *where) -> Team:
    rows = await session.execute(
        select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
        .where(Rescue.guild_id == scope, Rescue.user_id == user_id, *where)
        # Not what this session may have loaded before the lock.
        .execution_options(populate_existing=True)
    )
    return [(r, a) for r, a in rows]


async def team_of(session, scope: int, user_id: int) -> Team:
    """The team in fight order: front row first, the strongest first."""
    team = await _copies(session, scope, user_id, Rescue.team > 0)
    return sorted(team, key=lambda ra: (ra[0].team, -power(*ra)))


async def team_size(session, scope: int, user_id: int) -> int:
    """The places a team has: as many as the player's totem places."""
    return (await get_status(session, scope, user_id)).max_reserve


def fitting(team: Team, held: dict[int, list[Item]], size: int) -> Team:
    """The members that fit in `size` places, in order (a giant takes two)."""
    kept, used, back = [], 0, 0
    for r, a in team:
        if r.team == BACK and back >= MAX_BACK:
            continue
        need = team_slots([tuple(i.kind for i in held.get(r.id, []))])
        if used + need <= size:
            kept.append((r, a))
            used += need
            back += r.team == BACK
    return kept


def repeated(team: Team) -> list[str]:
    """The creatures there in several copies: only the first one's ability
    works (combat.working_abilities)."""
    counts = Counter(a.name for _, a in team)
    return [name for name, count in counts.items() if count > 1]


def repeated_warning(team: Team) -> str | None:
    names = repeated(team)
    return f"Un seul exemplaire de chaque créature utilise sa capacité : {', '.join(names)}." if names else None


@dataclass
class TeamChange:
    # None on success, else why it failed: "unknown" (no such copy), "full"
    # (no place left), "back_full", or "already" (in that row).
    failure: str | None
    size: int = 0
    rescue: Rescue | None = None
    animal: Animal | None = None
    row: int = 0
    moved: bool = False  # it was already in the team, in the other row


async def add_to_team(
    session, scope: int, user_id: int, named: Callable[[Animal], bool], row: int | None = None,
    *, copy_id: int | None = None,
) -> TeamChange:
    """Put the player's strongest free copy of the animal `named` picks out in
    their team, or move one already there; in `row`, or the one that suits its
    profile. Doesn't commit; roll back a failure, to release the lock."""
    await lock(session, scope, user_id)
    size = await team_size(session, scope, user_id)
    copies = [(r, a) for r, a in await _copies(session, scope, user_id)
              if named(a) and (copy_id is None or r.id == copy_id)]
    if not copies:
        return TeamChange("unknown", size)
    team = await team_of(session, scope, user_id)
    free = [(r, a) for r, a in copies if r.team == 0]
    rescue, animal = max(free or copies, key=lambda ra: power(*ra))
    if free:
        held = await equipped_on(session, [r.id for r, _ in team] + [rescue.id])
        if team_slots([tuple(i.kind for i in held.get(r.id, [])) for r, _ in (*team, (rescue, animal))]) > size:
            return TeamChange("full", size)
    elif row is None or rescue.team == row:
        return TeamChange("already", size, rescue, animal, rescue.team)
    back = sum(1 for r, _ in team if r.team == BACK and r.id != rescue.id)
    if row is None:
        row = FRONT if profile_of(animal).key in TANKS or back >= MAX_BACK else BACK
    if row == BACK and back >= MAX_BACK:
        return TeamChange("back_full", size)
    moved = rescue.team != 0
    rescue.team = row
    return TeamChange(None, size, rescue, animal, row, moved)


async def remove_from_team(session, scope: int, user_id: int, named: Callable[[Animal], bool],
                           *, copy_id: int | None = None) -> Animal | None:
    """Take the weakest copy of that animal out of the team; None if there is
    none. Doesn't commit; roll back a failure, to release the lock."""
    await lock(session, scope, user_id)
    matches = [(r, a) for r, a in await team_of(session, scope, user_id)
               if named(a) and (copy_id is None or r.id == copy_id)]
    if not matches:
        return None
    rescue, animal = min(matches, key=lambda ra: power(*ra))
    rescue.team = 0
    return animal


async def set_team(session, scope: int, user_id: int, ids: list[int]) -> str | None:
    """Make the team exactly these copies: those already in it keep their row,
    the others get the one that suits their profile, the sturdiest in front
    once the back is full. None on success, else "unknown" (a copy isn't the
    player's anymore) or "full"; taking members out always works. Doesn't
    commit; roll back a failure, to release the lock."""
    await lock(session, scope, user_id)
    wanted = set(ids)
    chosen = await _copies(session, scope, user_id, Rescue.id.in_(wanted))
    if len(chosen) != len(wanted):
        return "unknown"
    held = await equipped_on(session, list(wanted))
    joining = [(r, a) for r, a in chosen if not r.team]
    if joining and team_slots([tuple(i.kind for i in held.get(r.id, [])) for r, _ in chosen]) > await team_size(session, scope, user_id):
        return "full"
    for rescue, _ in await team_of(session, scope, user_id):
        if rescue.id not in wanted:
            rescue.team = 0
    back = sum(r.team == BACK for r, _ in chosen)
    for rescue, animal in sorted(joining, key=lambda ra: stat_of(*ra, "hp")):
        rescue.team = FRONT if profile_of(animal).key in TANKS or back >= MAX_BACK else BACK
        back += rescue.team == BACK
    await session.flush()
    return None


async def set_items(session, scope: int, user_id: int, rescue_id: int, ids: list[int]) -> str | None:
    """Make a copy hold exactly these items, taken from the bag or from whoever
    holds them; what it held besides goes back in the bag. None on success,
    else "unknown" (the copy or an item isn't the player's anymore), "full"
    or "twice" (two of a kind). Doesn't commit; roll back a failure."""
    await lock(session, scope, user_id)
    wanted = set(ids)
    if len(wanted) > ITEMS_PER_ANIMAL:
        return "full"
    if not await _copies(session, scope, user_id, Rescue.id == rescue_id):
        return "unknown"
    items = list(await session.scalars(
        select(Item).where(Item.guild_id == scope, Item.user_id == user_id, (Item.rescue_id == rescue_id) | Item.id.in_(wanted))
        .execution_options(populate_existing=True)
    ))
    chosen = [i for i in items if i.id in wanted]
    if len(chosen) != len(wanted):
        return "unknown"
    if len({i.kind for i in chosen}) != len(chosen):
        return "twice"
    for item in items:
        item.rescue_id = rescue_id if item.id in wanted else None
    await session.flush()
    return None


async def clear_team(session, scope: int, user_id: int) -> None:
    """Doesn't commit."""
    await session.execute(
        update(Rescue).where(Rescue.guild_id == scope, Rescue.user_id == user_id, Rescue.team > 0)
        .values(team=0)
        .execution_options(synchronize_session=False)
    )


async def fighting_team(session, scope: int, user_id: int) -> list[tuple[Rescue, Animal, list[Item]]]:
    """The members that will fight, with their items, as zones.fight takes
    them. Keeps the lock, so the team attacking is the player's at that very
    moment: attack (which commits) or roll back right after."""
    await lock(session, scope, user_id)
    team = await team_of(session, scope, user_id)
    held = await equipped_on(session, [r.id for r, _ in team])
    kept = fitting(team, held, await team_size(session, scope, user_id))
    return [(r, a, held.get(r.id, [])) for r, a in kept]
