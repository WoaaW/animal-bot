"""Ranks, in the worlds with combat stats: a copy goes up to rank 5 by
absorbing others of the same creature, so that rolling one again is worth
something. The rules (copies needed, bonuses) are in bot/stats.py, the growth
of the abilities in bot/abilities.py; !rank and !camp show it.

Totems, team members, copies on an adventure and those carrying an item are
never absorbed, nor one with a better aura than the copy going up. What a copy absorbed goes with it,
to a new owner (trade) or into the copy that absorbs it."""

import time
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import delete, select

from . import teams
from .config import PREFIX
from .economy import animal_score
from .models import Animal, Item, Rescue
from .stats import MAX_RANK, rank_costs, rank_progress


@dataclass
class RankPlan:
    """A copy's next rank, as the player's reserve stands."""
    animal: Animal
    target: Rescue
    rank: int
    best: int = 1  # the highest rank among the player's copies of it, for the mastery (bot/adventures.py)
    have: int = 0  # copies at hand for the next rank, the ranks of ranked ones included
    need: int = 0  # 0 at the top
    spent: list[Rescue] = field(default_factory=list)  # what it would absorb, once there are enough
    kept: list[Rescue] = field(default_factory=list)  # protected: totems, team, carrying an item
    better: list[Rescue] = field(default_factory=list)  # with a better aura than the target

    @property
    def ready(self) -> bool:
        return bool(self.spent)

    @property
    def count(self) -> str:
        """"3/4", never past what's needed."""
        return f"{min(self.have, self.need)}/{self.need}"

    @property
    def seen(self) -> frozenset[int]:
        """What the player agrees to by confirming (see raise_rank)."""
        return frozenset(r.id for r in self.spent)


def plan_rank(animal: Animal, copies: Iterable[Rescue], equipped: set[int], target_id: int | None = None) -> RankPlan | None:
    """The plan for one copy, or by default the one worth it: the best aura
    first, since ranks move from copy to copy but the aura doesn't. None
    without ranks (the zodiac) or without that copy."""
    copies, costs = list(copies), rank_costs(animal)
    if target_id is None:
        target = max(copies, default=None, key=lambda r: (
            r.appeal, r.absorbed, r.team > 0, r.id in equipped, r.in_reserve, -r.id))
    else:
        target = next((r for r in copies if r.id == target_id), None)
    if not costs or target is None:
        return None
    rank, left = rank_progress(target, animal)
    plan = RankPlan(animal, target, rank, max(rank_progress(r, animal)[0] for r in copies))
    others = [r for r in copies if r is not target]
    plan.better = [r for r in others if r.appeal > target.appeal]
    others = [r for r in others if r.appeal <= target.appeal]
    now = time.time()
    plan.kept = [r for r in others if r.in_reserve or r.team or r.id in equipped or (r.away_until or 0) > now]
    if rank == MAX_RANK:
        return plan
    free = [r for r in others if r not in plan.kept]
    plan.need = costs[rank - 1]
    plan.have = left + sum(1 + r.absorbed for r in free)
    if plan.have < plan.need:
        return plan
    # Ranked copies first, to hand their ranks over, then the weakest; a
    # ranked one that holds more than the target can still take, last.
    room = sum(costs) - target.absorbed
    free.sort(key=lambda r: (
        0 if 0 < r.absorbed < room else 2 if r.absorbed else 1, -r.absorbed, r.appeal, r.id))
    for copy in free:
        if left >= plan.need:
            break
        plan.spent.append(copy)
        left += 1 + copy.absorbed
    return plan


async def rank_plans(session, scope: int, user_id: int, animal_id: int | None = None,
                     target_id: int | None = None) -> list[RankPlan]:
    """The plan of each creature the player owns (or of one), those ready
    first, then the closest to it."""
    where = [Rescue.guild_id == scope, Rescue.user_id == user_id]
    if animal_id is not None:
        where.append(Rescue.animal_id == animal_id)
    rows = await session.execute(
        select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id).where(*where).order_by(Rescue.id)
        # Not what this session may have loaded before a lock.
        .execution_options(populate_existing=True)
    )
    copies: dict[int, tuple[Animal, list[Rescue]]] = {}
    for rescue, animal in rows:
        copies.setdefault(animal.id, (animal, []))[1].append(rescue)
    equipped = set(await session.scalars(
        select(Item.rescue_id).where(Item.guild_id == scope, Item.user_id == user_id, Item.rescue_id.is_not(None))
    ))
    plans = [plan_rank(animal, rescues, equipped, target_id) for animal, rescues in copies.values()]
    return sorted(filter(None, plans), key=lambda p: (not p.ready, not p.need, -p.have / (p.need or 1), p.animal.name))


async def raise_rank(session, scope: int, user_id: int, animal_id: int, target_id: int,
                     seen: frozenset[int]) -> RankPlan | None:
    """Take a copy to its next rank by absorbing exactly the copies the player
    agreed to (`RankPlan.seen`); None if that isn't the plan anymore (a double
    click, a trade, a copy put in the team). Returns the plan done. Doesn't
    commit; roll back a failure, to release the lock."""
    await teams.lock(session, scope, user_id)
    plan = next(iter(await rank_plans(session, scope, user_id, animal_id, target_id)), None)
    if plan is None or not plan.ready or plan.seen != seen:
        return None
    target, animal = plan.target, plan.animal
    gained = sum(1 + r.absorbed for r in plan.spent)
    target.absorbed = min(sum(rank_costs(animal)), target.absorbed + gained)
    # The player's score doesn't drop for it.
    target.absorbed_score += sum(animal_score(animal.rarity, r.appeal) + r.absorbed_score for r in plan.spent)
    await session.flush()
    await session.execute(
        delete(Rescue).where(Rescue.id.in_(seen)).execution_options(synchronize_session=False)
    )
    return plan


def progress_text(plan: RankPlan, command: bool = True) -> str:
    """"🎖️ Rang 2 · 3/4 exemplaires pour le rang 3"."""
    if not plan.need:
        return f"🎖️ Rang {plan.rank}, le maximum"
    text = f"🎖️ Rang {plan.rank} · {plan.count} exemplaire{'s' * (plan.need > 1)} pour le rang {plan.rank + 1}"
    return text + (" : **prêt !**" + (f" `{PREFIX}rank {plan.animal.name}`" if command else "") if plan.ready else "")
